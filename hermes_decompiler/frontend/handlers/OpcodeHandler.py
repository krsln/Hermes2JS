from __future__ import annotations

import dataclasses
import re
from abc import ABC, abstractmethod

from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.frontend.analysis import AnalysisState
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.expressions import (
    Expression, Identifier, RawExpression, ObjectExpression,
    ArrayExpression, Literal, CallExpression, MemberExpression, ThisPlaceholder, BinaryExpression, NewExpression,
    UndefinedLiteral, NullLiteral, StringLiteral, BooleanLiteral, NumericLiteral,
)
from .OpcodeTypes import OpcodeContext, ArgsPattern, OperandMode

logger = get_logger(__name__)

_PARAMETER_NAME = re.compile(r"param\d+")


class OpcodeHandler(ABC):
    """
    Abstract base class for handling Hermes bytecode opcodes.

    Subclasses implement `handle()` to turn one disassembled opcode
    (`OpcodeContext`) into an `OpcodeResult`. Every concrete subclass is
    auto-registered under its own class name via `__init_subclass__`
    (opt out with `_abstract = True`), so `OpcodeDispatcher` can look
    handlers up by opcode name through `get_handler()` without a
    separate manual registry.

    Subclasses declare their expected operand syntax via the
    `ARGUMENTS` class attribute (one `ArgsPattern`, or a tuple of
    alternatives) and use `match_arguments()` to parse `ctx.entry.args`
    against it, falling back to `build_invalid_args_result()` on a
    mismatch. The `resolve_*` `classmethods` below are the shared,
    single-source-of-truth logic for turning a register operand into
    an IR `Expression` (inlining vs. symbolic reference, loop-safety
    guards, etc.) - handlers should use these rather than reading
    register state directly.
    """

    ARGUMENTS: ArgsPattern | tuple[ArgsPattern, ...] = ()

    registry: dict[str, "OpcodeHandler"] = {}

    # Set to True on a class (not inherited implicitly - see
    # `__init_subclass__` below) to opt it out of registration. Only
    # meant for genuine non-opcode helper/mixin classes.
    _abstract: bool = False

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)

        if cls.__name__ == "OpcodeHandler":
            return

        # Only a class's OWN `_abstract = True` opts it out - it must not
        # be inherited, or a real opcode subclassing an abstract base
        # would silently stay unregistered too.
        if cls.__dict__.get("_abstract", False):
            return

        # The registry is keyed by class name: a second class with the same name would silently replace the
        # first handler. A reload of the same module (same qualified name) is not a clash.
        previous = OpcodeHandler.registry.get(cls.__name__)

        if previous is not None and (type(previous).__module__, type(previous).__qualname__) != (
                cls.__module__, cls.__qualname__):
            raise TypeError(
                f"Two opcode handlers are named {cls.__name__!r}: {type(previous).__module__} and {cls.__module__}"
            )

        OpcodeHandler.registry[cls.__name__] = cls()

    @abstractmethod
    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        """
        Process a Hermes bytecode opcode and produce the corresponding
        `OpcodeResult`.
        """
        ...

    @classmethod
    def get_handler(cls, opcode: str) -> "OpcodeHandler | None":
        return cls.registry.get(opcode)

    def match_arguments(self, ctx: OpcodeContext) -> re.Match[str] | OpcodeResult:
        patterns = self.ARGUMENTS
        if not isinstance(patterns, tuple):
            patterns = (patterns,)

        args = ctx.entry.args.strip()

        for item in patterns:
            match = item.regex.fullmatch(args)
            if match:
                return match

        return self.build_invalid_args_result(ctx.analysis, ctx.entry, self.expected_arguments_message(patterns))

    @classmethod
    def expected_arguments_message(cls, patterns: tuple[ArgsPattern, ...]) -> str:
        descriptions = [p.desc for p in patterns]
        if len(descriptions) == 1:
            return f"Expected arguments: {descriptions[0]}"

        return "Expected one of: " + "; ".join(descriptions)

    @classmethod
    def build_invalid_args_result(cls, analysis, entry, error_detail="Invalid arguments") -> OpcodeResult:
        logger.warning(
            "Invalid arguments for opcode '%s' at address %d: %s (args=%r)",
            entry.opcode, entry.address, error_detail, entry.args,
        )

        error_msg = f"// Error: {cls.__name__} at address {entry.address}: {error_detail}: {entry.args}"
        result = OpcodeResult(entry, value=RawExpression(source=error_msg))
        analysis.add_result(result)

        return result

    @classmethod
    def build_exception_result(cls, analysis, entry, error: str) -> OpcodeResult:
        logger.error("%s failed while processing opcode '%s' at address %d: %s",
                     cls.__name__, entry.opcode, entry.address, error)

        result = OpcodeResult(entry, value=RawExpression(source=error))
        analysis.add_result(result)

        return result

    @classmethod
    def resolve_operand(cls, analysis: AnalysisState, reg: int, mode: "OperandMode") -> Expression:
        """
        Resolve a register operand according to `mode`. Single dispatch
        point shared by `BaseUnaryOperator` and `BaseBinaryOperator` (and
        any future handler), so the EXPRESSION-vs.-REFERENCE choice lives
        in one place instead of being reimplemented per subclass.
        """

        if mode is OperandMode.REFERENCE:
            return cls.get_register_reference(analysis, reg)

        return cls.get_register_expression(analysis, reg)

    @staticmethod
    def _restore_folded_constants(analysis: AnalysisState, state) -> None:
        """A join read names the register, so every write that can reach it must print. A
        constant an earlier test consumed (`r4 = undefined` folded into `undefined === r8`) is
        in no fold's way any more and nothing else prints it (98/9611 `dt`: `r3.size = r4` on
        the path where `r4` is `undefined`). The write ran in the bytecode, so printing it is
        faithful; `DeadUndefinedStorePass` removes an `undefined` store nothing reads."""
        for earlier in analysis.history.get(state.definition.name, ())[:state.version]:
            if isinstance(earlier.value, UndefinedLiteral) and earlier.definition.definition_used:
                earlier.materialize()

    @staticmethod
    def _restore_skipped_member_read(analysis: AnalysisState, state) -> None:
        """A branch test names a register two paths merged into: the write the skipping path carries (the one just
        before the arm's) has to print too. A member read a test already consumed (`r1 = r4._nativeTag` folded
        into `undefined === r4._nativeTag`) prints nothing else (96/2706 `getNodeFromInstance`: `if (r1)` named a
        register whose first write was never printed)."""
        earlier = analysis.history.get(state.definition.name, ())[state.version - 1]

        if isinstance(earlier.value, MemberExpression) and earlier.definition.definition_used:
            earlier.materialize()

    @classmethod
    def get_register_reference(cls, analysis: AnalysisState, reg: int, materialize: bool = True) -> Identifier:
        """Always symbolic - never inlines the defining expression.

        Exception: a register whose only definition so far is a
        function parameter (LoadParam/LoadParamLong) keeps that
        parameter's name instead of a synthetic r{reg}. A parameter
        name is the register's stable identity for the entire
        function - not a computed expression being substituted in -
        so returning it here doesn't inline anything; it just avoids
        two different call sites (e.g., a MemberExpression's receiver
        built via resolve_get_by_argument, and this `this`-register
        reference used to structurally compare against it) disagreeing
        about what to call the exact same untouched parameter register.
        """

        state = analysis.get_register_state(reg)

        if state is None:
            return Identifier(name=f"r{reg}_undefined")

        state.mark_read()

        value = state.value
        if (
                state.handler in ("LoadParam", "LoadParamLong")
                and isinstance(value, Identifier)
                and not analysis.is_rewritten_in_loop(reg)
        ):
            return value

        # `materialize=False` is for callers that only *compare* against the
        # reference, or whose own pass decides how the register is folded
        # (Call's `this` check, Ret) - pinning there would resurrect
        # definitions that were folded on purpose.
        if materialize:
            state.materialize()

        return Identifier(name=f"r{reg}")

    @classmethod
    def _is_copy_met_by_a_copy(cls, analysis, state, value) -> bool:
        """Two copies of different registers meet at the read (`r3 = r2; if (!r2) { ...; r3 = r1 }; r1 = r3`, 96/1801
        `getComponentNameFromType`): inlining the arm's value is wrong on the path that skips the arm."""
        if state.handler != "Mov" or not isinstance(value, (Identifier, BinaryExpression)):
            return False

        if isinstance(value, Identifier) and not cls._is_register_alias(value):
            return False

        if not analysis.is_join_value(state):
            return False

        earlier = analysis.history.get(state.definition.name, ())[state.version - 1]

        return earlier.handler == "Mov" and earlier.value != value

    @staticmethod
    def _string_is_a_merge(analysis: AnalysisState, state) -> bool:
        """A string constant the `else` arm of a join wrote, read after the join: the read sees both arms."""
        return bool(
            isinstance(state.value, StringLiteral) and state.handler == "LoadConstString"
            and (analysis.is_else_arm_value_passed(state) or analysis.is_overwrite_passed(state))
        )

    @staticmethod
    def _null_is_a_merge(analysis: AnalysisState, state) -> bool:
        """The `null` a read sees is only one path's value: a join of paths that carry other values (F-349, F-350,
        F-351); the read names the register. Branch tests too (98/2671 `null !== null`)."""
        return (
            analysis.is_null_met_by_jumps(state) or analysis.is_nested_join_value(state)
            or analysis.is_join_passed(state)
        )

    @classmethod
    def get_member_base_expression(cls, analysis: AnalysisState, reg: int) -> Expression:
        """The object of a member read or store. A member of a bare `null`/`undefined` always throws, so a
        literal written on only some paths into a join cannot be what the read holds (`switch (typeof x) {
        case "undefined": r14 = null; ... } r14.status = "pending"`, 98/2044): the base is the register."""
        state = analysis.get_register_state(reg)

        if state is not None and isinstance(state.value, (NullLiteral, UndefinedLiteral)) and analysis.is_join_value(state):
            state.mark_read()
            cls._restore_folded_constants(analysis, state)
            state.materialize()
            return Identifier(name=f"r{reg}")

        return cls.get_register_expression(analysis, reg)

    @classmethod
    def _copy_outlives_its_loop(cls, analysis, state, value) -> bool:
        """A copy made inside a loop of a temporary the loop rewrites every iteration, read after the loop."""
        return bool(
                state.handler == "Mov" and isinstance(value, Identifier) and cls._is_register_alias(value)
                and analysis.current_address is not None
                and any(
                    start <= state.definition.address <= end < analysis.current_address
                    and any(start <= write <= end for write in analysis.loop_carried_writes.get(value.name, ()))
                    for start, end in analysis.loop_ranges
                )
                # ...and the loop resets that temporary to a constant (`LoadConstUndefined r11` at the top of each
                # iteration), so it cannot hold the copied value once the loop is over
                and any(
                    earlier.handler in ("LoadConstUndefined", "LoadConstNull", "LoadConstZero")
                    and earlier.definition is not None
                    and any(start <= earlier.definition.address <= end
                            for start, end in analysis.loop_ranges if start <= state.definition.address <= end)
                    for earlier in analysis.history.get(value.name, ())
                )
        )

    @classmethod
    def _is_stale_in_its_loop(cls, analysis, state, value, reg: int) -> bool:
        """The value is a loop-carried shape the single linear scan may have taken from another iteration."""
        return bool(
            (
                (
                        not isinstance(value, MemberExpression)
                        and (
                                not (isinstance(value, Identifier) and not cls._is_register_alias(value))
                                # A copy of a parameter (`Mov r20, r15`) is the parameter's name too, and as stale
                                # once the loop rewrites the copy (98/9777: `r20 = r21.sibling` ends the body)
                                or (state.handler in ("LoadParam", "LoadParamLong")
                                    and analysis.is_rewritten_in_loop(reg))
                                or (state.handler == "Mov"
                                    and analysis.is_rewritten_in_loop(reg, state.definition.address))
                        )
                )
                # A member read defined before the loop and rewritten inside it
                or (isinstance(value, MemberExpression)
                    and analysis.is_rewritten_in_loop(reg, state.definition.address))
        )
            and analysis.is_unsafe_loop_register(reg, state.definition.address)
        )

    @classmethod
    def get_register_expression(
            cls, analysis: AnalysisState, reg: int, *, keep_placeholder: bool = False
    ) -> Expression:
        """
        Return the current expression assigned to a register.

        Identity-sensitive expressions are kept symbolic to preserve
        aliasing semantics.

        Loop-safety: if the register's definition and this read both fall
        inside the same detected loop body (`analysis.loop_ranges`), the
        stored expression is NOT inlined - it's returned as a bare `rN`
        reference instead, same as `get_register_reference()`. Without
        this, a register redefined every iteration (directly, or via a
        `Mov` aliasing one that is) would have a single iteration's
        snapshot baked into every use inside the loop body - see
        `Binary.AddN`/`Binary.SubN`'s `LHS_MODE = REFERENCE` for the
        original, manually-special-cased instance of this same hazard.
        This check generalizes that fix to every opcode automatically,
        instead of requiring each new affected opcode to opt in by hand.
        """

        state = analysis.get_register_state(reg)

        if state is None:
            return Identifier(name=f"r{reg}_undefined")

        analysis.note_carried_read(reg, state)

        if analysis.current_address is not None and analysis.is_join_value(state):
            state.definition.join_read_address = max(state.definition.join_read_address, analysis.current_address)

        value = state.value
        if value is None:
            logger.error("Register r%d has no value (handler=%s)", reg, state.handler)
            return Identifier(name=f"r{reg}")

        if isinstance(value, (ObjectExpression, ArrayExpression, CallExpression)):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        # A `new` evaluated by a read inside a loop its definition is outside of would build a
        # fresh object on every iteration (96/1163 `new Array(r5)[r0] = arguments[r0]`): the
        # register keeps the one object, like the `ObjectExpression`/`CallExpression` above.
        # An earlier read of the same object has to keep the register too, or the loop's read
        # would print a second `new` (96/15130 `tag`): the scratch pass knows the definition prints.
        if isinstance(value, NewExpression) and (
                analysis.read_enters_loop(state)
                or (state.definition.name, state.definition.address) in analysis.printed_definitions
        ):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        # The `this` object a `new`/`super` allocates is ONE object with an
        # identity, not an expression: inlined into every reader it printed as
        # `CreateThisForNew(r8)._cursor = 0; CreateThisForNew(r8)._size = 0`,
        # which reads as several objects. Only the opcodes that consume it
        # (the `new`/`super` call, `Mov` carrying it to its window slot) take
        # the placeholder itself; everything else reads the register.
        if isinstance(value, ThisPlaceholder) and not keep_placeholder:
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        # Join guard: the register's latest definition ran on one path of a join of three
        # or more (`r1 = p; if (c) { r1 = q; if (d) r1 = p }; r6 = r1`): the read sees a
        # merge no single value stands for. Inlined `p` was wrong whenever `c && !d`
        # (96/4775 `interpolate`: `r6 = param1` for `r6 = r1`). A binary expression is no
        # different (96/1801 `getComponentNameFromType`: the `ForwardRef(...)` string built
        # on one arm was inlined into `r1 = r3` on every other arm). Other shapes keep
        # inlining: a member read is left to the ternary fold, which names the register
        # itself afterwards (`tests/test_default_parameter_merge.py`), and a constant or
        # an environment value would leave a read of a register that prints nowhere
        # (`reject.call(r0, ...)`, 96/2999).
        if isinstance(value, (Identifier, BinaryExpression)) and (
                analysis.is_nested_join_value(state) or cls._is_copy_met_by_a_copy(analysis, state, value)
        ):
            # Like the branch test (`JmpTrue`): the arm's own write is left for a fold or
            # for `UnfoldedMergeRepairPass`, which prints it when no fold took it.
            state.mark_read()
            cls._restore_folded_constants(analysis, state)
            return Identifier(name=f"r{reg}")

        # The tail of a `a || ""` chain read inside the arm that builds on it (`r6 = r4.displayName || r4.name || ""`, then
        # `if ("" !== r6) r4 = "ForwardRef(" + r6 + ")"`, 98/2477): the read sees the merged value, not the `""` one path wrote.
        if (
                isinstance(value, StringLiteral) and state.handler == "LoadConstString"
                and analysis.current_entry is not None and analysis.current_entry.opcode in ("Add", "AddS", "AddN")
                and state.definition.address in analysis.chain_tail_writes
        ):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        # A `null` that two jumps meet on and a third skips (`switch (typeof p) { case "undefined": case "boolean":
        # r14 = null }` after `Mov r14, p`: 98/2044 `mapIntoArray`): the read sees `null` on those paths and the
        # copy on the other, so it names the register. A plain `a || null` is skipped by one jump only.
        if isinstance(value, NullLiteral) and cls._null_is_a_merge(analysis, state):
            state.mark_read()
            state.materialize()

            for earlier in analysis.history.get(state.definition.name, ())[:state.version]:
                earlier.materialize()

            return Identifier(name=f"r{reg}")

        # `r2 = false; if (c) { ...; r2 = true }` then `if (r2)` (96/2069 `updateSuspenseComponent`): a `true`/`false` that only
        # one path wrote is not what the read holds.
        if (
                isinstance(value, BooleanLiteral) and state.handler in ("LoadConstTrue", "LoadConstFalse")
                and analysis.is_join_value(state) and state.version > 0
                and (
                    state.definition.address not in analysis.default_boolean_writes
                    or analysis.history.get(state.definition.name, ())[state.version - 1].handler == "LoadParam"
                    or (analysis.current_entry is not None and analysis.current_entry.opcode.startswith("Jmp"))
                )
        ):
            state.mark_read()
            state.materialize()
            analysis.history.get(state.definition.name, ())[state.version - 1].materialize()
            return Identifier(name=f"r{reg}")

        # `r71 = param4 || 0` (`Mov r71, p; JmpTrue p; LoadConstZero r71`) tested by a jump far from the join (98/3523
        # `parseURL`: `if (r71) goto ...` printed as `if (0)`): the `0` is what only one path wrote.
        if (
                isinstance(value, NumericLiteral) and state.handler in ("LoadConstZero", "LoadConstUInt8")
                and analysis.is_join_value(state) and state.version > 0
                and analysis.current_entry is not None and analysis.current_entry.opcode.startswith("Jmp")
        ):
            state.mark_read()
            state.materialize()
            analysis.history.get(state.definition.name, ())[state.version - 1].materialize()
            return Identifier(name=f"r{reg}")

        # `if (c) { r12 = m[2] } else { r12 = "" }` (the `else` arm laid out after the `then` arm's jump) read after the
        # join: the `""` is what only one path wrote (98/11875 `filterTs6`: `"" === "deg"`).
        if cls._string_is_a_merge(analysis, state):
            state.mark_read()
            state.materialize()
            analysis.history.get(state.definition.name, ())[state.version - 1].materialize()
            return Identifier(name=f"r{reg}")

        # Try-boundary guard: a read that can throw stays where the `try` put it, so the
        # reader outside the range reads the register (98/13768 `typeof p.aborted`).
        # A register that held another value before the `try` and is written inside it: the reader after the `try` sees
        # either (the catch path keeps the old one), so it names the register (96/12451 `parse`: `r1 = null; try { r1 = r11 || null }`
        # then `if (r1)`).
        if analysis.crosses_try_boundary(state) and (
                state.version > 0 or any(isinstance(node, MemberExpression) for node in value.walk())
        ):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        # Stale-value guard: the value refers to a register that was
        # redefined after it was built (or to its own destination, as in
        # `r3 = r3.a`), so inlining it here would silently rebind that
        # `rN` to the NEW definition. Keep this read symbolic instead.
        if not analysis.may_inline(state):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        # A copy made inside a loop of a temporary that the loop rewrites each iteration (`Mov r4, r11` where the body
        # starts with `r11 = undefined`), read AFTER the loop: `r11` no longer holds the copied value there, the copy
        # is the only holder (98/5415 `r7 = r11` after `for (const [r8, r4] of ...)`).
        if cls._copy_outlives_its_loop(analysis, state, value):
            state.mark_read()
            state.materialize()

            return Identifier(name=f"r{reg}")

        # Loop-safety guard excludes MemberExpression (property-lookup
        # chains, e.g. `console.log`): re-fetched fresh every iteration
        # in typical Hermes output, but landing on the exact same value
        # each time - not itself an accumulator. Guarding it caused real
        # regressions (`console.log(...)` rendering as a nonsensical
        # `r6.call(r7, ...)`) without preventing any known bug.
        #
        # It also excludes non-register-alias Identifiers (fixed
        # protocol/magic symbols, e.g. `__resumeIsReturn` -
        # see `_is_register_alias`): guarding those broke
        # `GeneratorStateMachineRegionPass`'s exact-name pattern match,
        # regressing a clean `yield expr;` back into raw suspend/resume
        # boilerplate.
        #
        # Every other value shape stays guarded: Literal (e.g., a loop
        # counter's pre-loop `r5 = 0`), a register-alias Identifier
        # (e.g. `r6 = Mov(r4)`), and BinaryExpression (e.g. `r8 =
        # r2-2`) are exactly the shapes a loop-carried accumulator's
        # value can take depending on which iteration of the single
        # linear scan last defined it. This is still an approximation
        # (a MemberExpression with a loop-dependent computed key could
        # in principle be unsafe too), but matches the confirmed bug
        # shapes while leaving the known-safe patterns alone.
        # A parameter's own name is exempt above only while nothing rewrites its register inside the loop
        # that holds the read (96/4846 `binarySubdivide`: `Mov r11, r15` ends the body, `Sub r0, r10, r11` starts it).
        if cls._is_stale_in_its_loop(analysis, state, value, reg):
            state.mark_read()
            state.materialize()
            # The loop rewrites this register further down: that write is what the next iteration reads here, so it
            # has to print (98/8694 `saveSnapshot`: `r2 = r6.parentElement` folded into `while (r6.parentElement)`).
            if (
                    analysis.current_address is not None
                    and isinstance(value, Identifier) and not cls._is_register_alias(value)
            ):
                analysis.loop_top_reads.append((f"r{reg}", analysis.current_address))

            return Identifier(name=f"r{reg}")

        # if it has been read at least once before
        if state.reads > 0:
            state.mark_read()

            # The defining statement is printed (an earlier read used the
            # bare `rN`), so `rN` already holds the value: re-inlining the
            # expression here would evaluate it a SECOND time - a second
            # `new Set(...)` (a different object), a second property fetch
            # (different if it is a getter or the object changed in
            # between: `if (r3 !== undefined) { r5 = r2.timeout }` for
            # `Mov r5, r3`). Only literals / plain identifiers stay
            # duplicated: free and safe.
            if state.definition.definition_pinned and not isinstance(value, (Literal, Identifier)):
                return Identifier(name=f"r{reg}")

            # A second read of a `new` object: it is pinned now, and the scratch pass tells the
            # first read of the real pass to keep the register too (96/4138 `createSearchParams`:
            # three reads of one `URLSearchParams` printed as three `new`s).
            if isinstance(value, NewExpression):
                state.materialize()
                return Identifier(name=f"r{reg}")

            duplicate = dataclasses.replace(value)

            # A read after the join of an arm (`r = a; if (!r) r = 7; [r, b, r]`): the fold that turns the arm
            # into `a || 7` finds its readers by identity, the only key a literal or a name has, so the arm's
            # write records this copy of it (F-412). Not for a `Mov`: its value travels on to reads of another
            # register, which a later merge of that register may not share.
            if (
                    isinstance(value, (Literal, Identifier, UndefinedLiteral)) and analysis.is_join_value(state)
                    and analysis.current_entry is not None and not analysis.current_entry.opcode.startswith("Mov")
            ):
                state.definition.reread_copies += (duplicate,)

            return duplicate

        # `var n = "d"; if (a) n = o; var u = n + "?"; push(n)` with `Mov rN, rO` for `n = o`: the second read
        # prints the arm's write (the scratch pass saw that), so this first one reads `rN` too (F-440).
        if (
                isinstance(value, Identifier) and _PARAMETER_NAME.fullmatch(value.name)
                and state.handler in ("Mov", "MovLong") and state.version > 0 and analysis.is_join_value(state)
                and analysis.current_entry is not None and not analysis.current_entry.opcode.startswith(("Mov", "Jmp"))
                and (state.definition.name, state.definition.address) in analysis.printed_definitions
        ):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        state.mark_read()
        state.mark_used()
        return value

    @staticmethod
    def _parameter_is_rewritten(analysis, state, reg: int) -> bool:
        """A register that still holds a parameter's value on entry to a loop that rewrites it (`r10 = param2`,
        `r10 = r1.return` ends the body) holds something else on the next iteration: its reads in the loop are
        the register, not the parameter's name (F-175 for plain reads; 96/2158 `captureCommitPhaseError`:
        `r11 = param2.tag` for `r10.tag`)."""
        return state.handler in ("LoadParam", "LoadParamLong") and analysis.is_rewritten_in_loop(reg)

    @classmethod
    def resolve_get_by_argument(cls, analysis, reg: int) -> Expression:
        state = analysis.get_register_state(reg)

        if state is None:
            return Identifier(name=f"r{reg}_undefined")

        # A class name a `LoadFromEnvironment` resolved is as stable as a global: `r0.prototype` reads `Counter.prototype`
        # and the load does not have to print for it (96/10441 `createInstance`: `r0 = SharedTransition;`).
        if (
                state.handler == "LoadFromEnvironment"
                and isinstance(state.value, Identifier)
                and not (state.value.name.startswith("r") and state.value.name[1:].isdigit())
                and analysis.may_inline(state)
        ):
            state.mark_read()
            state.mark_used()

            return dataclasses.replace(state.value)

        # _GET_BY_ARGUMENT_INLINE_OPCODES
        if analysis.may_inline(state) and not cls._parameter_is_rewritten(analysis, state,
                                                                          reg) and state.handler in frozenset({
            "GetGlobalObject",
            "TryGetById",
            "LoadParam",
            "LoadParamLong",
            "Catch",
        }):
            if isinstance(state.value, MemberExpression):
                state.mark_read()
                state.mark_used()

                return state.value
            elif isinstance(state.value, Identifier):
                state.mark_read()
                state.mark_used()

                # A node of its own: the register's printed write holds `state.value` and a pass that repoints the
                # readers of that node would turn this member's base into the register (98/11768 `r4.Object.entries`
                # for `globalThis.Object.entries` after `r4` is overwritten).
                return dataclasses.replace(state.value)

            logger.warning(
                "resolve_get_by_argument | Cannot inline get-by-argument value: handler=%s value=%r",
                state.handler, state.value
            )

        state.mark_read()
        state.materialize()
        return Identifier(name=f"r{reg}")

    @classmethod
    def resolve_call_argument(cls, analysis: AnalysisState, reg: int) -> Expression:
        state = analysis.get_register_state(reg)

        if state is None:
            return Identifier(name=f"r{reg}_undefined")

        value = state.value
        # _CALL_ARGUMENT_INLINE_OPCODES
        # A zero a loop counts up from (`r5 = 0; while (...) { f(r5); r5 = r5 + 1 }`) is not the constant on the next iteration.
        if state.handler == "LoadConstZero" and analysis.is_unsafe_loop_register(reg, state.definition.address):
            state.mark_read()
            state.materialize()
            return Identifier(name=f"r{reg}")

        if analysis.may_inline(state) and not cls._parameter_is_rewritten(analysis, state,
                                                                          reg) and state.handler in frozenset({
            "CreateClosure",
            "GetById",
            "GetByIdShort",
            "LoadConstUInt8",
            "LoadConstZero",
            "LoadConstString",
            "LoadParam",
            "Catch",
        }):
            if isinstance(value, Literal):
                state.mark_read()
                state.mark_used()

                return value
            elif isinstance(value, Identifier):
                state.mark_read()
                state.mark_used()

                return value
            elif isinstance(value, MemberExpression):
                state.mark_read()
                state.mark_used()

                return value

            logger.warning(
                "resolve_call_argument | Cannot inline get-by-argument value: handler=%s value=%r",
                state.handler, state.value
            )

        # Not one of the safely-inlineable shapes above (e.g., the
        # value came from a Call/CallBuiltin/Construct result, a
        # binary op, etc.) - this is returned as a bare symbolic
        # register reference, NOT an inlined substitution of the
        # actual expression. Marking it "used" here (as the
        # inlineable branches above correctly do) would tell the
        # printer the defining statement was folded into this call
        # site and can be skipped - but it wasn't folded in, so that
        # previously suppressed the defining assignment entirely,
        # leaving this bare reference dangling with no definition
        # printed at all (see e.g. `console.log(scores.get("bob"))`,
        # which silently dropped the `.get()` call and printed a
        # stale/undefined `r0` instead). Only mark_read() here, so
        # the defining statement still gets printed - matching how
        # get_register_expression() already treats CallExpression/
        # ObjectExpression/ArrayExpression values (kept symbolic,
        # never marked used).
        state.mark_read()
        state.materialize()
        return Identifier(name=f"r{reg}")

    @classmethod
    def resolve_condition_argument(cls, analysis: AnalysisState, reg: int) -> Expression:
        state = analysis.get_register_state(reg)

        if state is None:
            return Identifier(name=f"r{reg}_undefined")

        analysis.note_carried_read(reg, state)

        # Const-load literals: always safe to inline, regardless of
        # mode - a genuine LoadConstX opcode produces one immutable
        # value that can never be redefined by a loop iteration between
        # its own occurrences (each const-load is itself the
        # definition being read).
        value = state.value
        # _CONDITION_ARGUMENT_INLINE_OPCODES
        if analysis.may_inline(state) and not (isinstance(value, NullLiteral) and cls._null_is_a_merge(analysis, state)) and not cls._string_is_a_merge(analysis, state) and not cls._parameter_is_rewritten(analysis, state,
                                                                          reg) and state.handler in frozenset({
            "LoadParam",
            "LoadConstZero",
            "LoadConstUInt8",
            "LoadConstInt",
            "LoadConstDouble",
            "LoadConstString",
            "LoadConstNull",
            "LoadConstUndefined",
            "LoadConstTrue",
            "LoadConstFalse",
            "LoadConstBigInt",
            "Catch",
        }):
            if isinstance(value, Literal):
                state.mark_read()
                state.mark_used()

                return value
            elif isinstance(value, Identifier):
                state.mark_read()
                state.mark_used()

                return value

            logger.warning(
                "resolve_condition_argument | Cannot inline get-by-argument value: handler=%s value=%r",
                state.handler, state.value
            )

        state.mark_read()
        state.materialize()
        return Identifier(name=f"r{reg}")

    @classmethod
    def _is_register_alias(cls, value: Expression) -> bool:
        """
        True only for an Identifier that names a *register* (`r0`, `r12`,
        ...) - i.e., a value produced by aliasing/copying another register
        (typically a `Mov`), which is exactly the shape the loop-safety
        guard in `get_register_expression` needs to catch.

        Deliberately excludes Identifiers that name a fixed protocol/magic
        symbol instead of a register - e.g., ResumeGenerator's
        `Identifier(name="__resumeIsReturn")`. Such a symbol never varies
        across loop iterations (it isn't loop-carried state at all - it's
        a constant marker), and later passes (e.g.
        `GeneratorStateMachineRegionPass._is_resume_guard`) pattern-match
        on the EXACT string `"__resumeIsReturn"` to recognize the
        suspend/resume machinery. Guarding it here would replace that name
        with a symbolic `rN` and silently break that later fold - it did,
        in practice (see the regression this comment is guarding against:
        a loop-body yield rendering as raw goto/ResumeGenerator boilerplate
        instead of a clean `yield expr;`).
        """
        _REGISTER_ALIAS_RE = re.compile(r"r\d+$")

        return isinstance(value, Identifier) and bool(_REGISTER_ALIAS_RE.fullmatch(value.name))
