import dataclasses
import logging
import re
from typing import Any

from hermes_decompiler.backend.analysis.cfg import CFG
from hermes_decompiler.backend.emit import JSEmitter
from hermes_decompiler.backend.transforms import StructuralAnalyzer
from hermes_decompiler.backend.transforms.shared import may_alias, read_members, stored_member
from hermes_decompiler.backend.transforms.cfg_passes import (
    ArrayDestructuringCfgPass, EnvArrayDestructuringCfgPass, GeneratorStateDispatchCfgPass,
    ConstantEdgeThreadingCfgPass, DecidedTestThreadingCfgPass, SharedReturnDuplicationCfgPass,
    TerminalTailRegionCopyCfgPass, SharedTailDuplicationCfgPass,
    TestConstantSinkCfgPass, FallThroughLayoutCfgPass,
    generator_dispatch,
)
from hermes_decompiler.backend.transforms.structurers import SequenceStructurer
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.frontend.batch_pipeline.tables import CreatorFacts
from hermes_decompiler.ir.expressions import (
    AwaitExpression, CallExpression, Identifier, Literal, MemberExpression, NewExpression, UndefinedLiteral,
    YieldExpression,
)
from .RegisterState import RegisterState

logger = get_logger(__name__)


class _RecordBuffer(logging.Handler):
    """Collects log records so a discarded attempt can be silenced."""

    def __init__(self):
        super().__init__(logging.NOTSET)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@dataclasses.dataclass(frozen=True)
class _Rung:
    """The passes and limits one retry level of `HermesAnalysis._generate_js` switches on (all off: the first try)."""

    copies: bool = False  # duplicate shared returns/tails for their jumpers at all
    widen: bool = False
    regions: bool = False
    statements: bool = False
    own_values: bool = False
    per_predecessor: bool = False
    large: bool = False
    decided_threading: bool = False  # DecidedTestThreadingCfgPass
    constant_sink: bool = False  # TestConstantSinkCfgPass
    relocate_terminal_tails: bool = False
    bridge_everywhere: bool = False
    sibling_loop_exits: bool = False  # LoopBreakStructurer: one exit a `break`, others to the same block
    fold_guards: bool = False  # GuardIntoConditionRegionPass
    edge_threading: bool = False  # ConstantEdgeThreadingCfgPass
    tail_copy: bool = False  # TerminalTailRegionCopyCfgPass
    loop_stubs: bool = False  # FallThroughLayoutCfgPass.relocate_terminal_tails(loop_stubs=True)


_MEMBER_OR_PARAMETER_LOADS = frozenset({"LoadParam", "LoadParamLong", "GetById", "GetByIdShort", "GetByIdLong", "GetByVal"})


class HermesAnalysis:
    metadata_list: list[dict[str, Any]]
    metadata: dict[str, Any]
    is_generator_body: bool  # set by `OpcodeDispatcher.dispatch_all` before it reads it

    def __init__(self, metadata: dict[str, Any] | None = None) -> None:
        """
        Initialize the Hermes analysis context.

        This object is created fresh per `Decompiler.build_context()` call and is
        the sole owner of state for one conversion pass (registers, results,
        string/function tables). It should never be reused or shared across
        conversions. There is no cross-section state here: each section's
        function name is resolved independently from that section's own
        metadata (see `SignatureStage`), not shared or looked up across
        sections.
        """
        self.registers: dict[str, RegisterState] = {}
        self.metadata_list = []
        self.metadata = metadata if metadata is not None else {}

        self.global_objects: int | None = None
        self.goto_list: list[int] = []

        self.results: list[OpcodeResult] = []

        # Loop intervals containing instruction addresses.
        self.loop_ranges: list[tuple[int, int]] = []
        # Address of the instruction currently being handled.
        self.current_address: int | None = None
        # Instruction currently being handled (see `current_instruction_overwrites`).
        self.current_entry: Any = None
        # Addresses where each register is written inside a loop.
        self.loop_carried_writes: dict[str, list[int]] = {}
        # Forward-jump spans `(jump address, target address)`: an instruction
        # strictly inside one is skipped on the path that takes the jump, so
        # a write there is conditional (see `_is_phi_write`).
        self.skip_ranges: list[tuple[int, int]] = []
        # `LoadConstNull R` addresses that default `R` after a jump testing it (`if (R == null) R = null`).
        self.default_null_writes: set[int] = set()
        self.chain_tail_writes: set[int] = set()
        self.default_boolean_writes: set[int] = set()
        # `(register name, address)` of every definition that the scratch pass
        # (see `OpcodeDispatcher.dispatch_all`) left PRINTED as a statement of
        # its own (pinned by a bare read, or never folded away). Whether a
        # later definition prints is only known after the code that reads it,
        # which comes after the read of an older value that mentions the same
        # register; this is what lets that earlier read know (`F-01`).
        self.printed_definitions: frozenset[tuple[str, int]] = frozenset()
        # Bare reads in a loop of a register the loop rewrites below the read (`(name, address)`): a write of that
        # register further down the same loop is what the read sees on the next iteration, so it prints.
        self.loop_top_reads: list[tuple[str, int]] = []
        # Every definition of each register, in order. `RegisterState.version`
        # is the index into this list, so `history[name][v + 1:]` is exactly
        # what redefined version `v` (see `stale_kind`).
        self.history: dict[str, list[RegisterState]] = {}
        # Memory stores (`Put*`, `Store*`, `Del*` of a property, not a literal
        # being built), as the assigned member (None when unknown), in order. A
        # value that READS memory is stale once a store that may alias it
        # follows its load (see `stale_kind`).
        self.store_log: list[MemberExpression | None] = []
        # Calls so far: one may write anything a still-folded member read
        # loaded (`x = o.count; f(); use(x)`), see `_changed_by_a_call`.
        self.call_count = 0
        # The function is a generator/async body (set by `DispatchStage`): its `try` ranges
        # belong to the state machine, not to the source.
        self.generator_body = False

    _MEMORY_STORE_RE = re.compile(r"(Put|Store|Del)")
    # A call runs arbitrary code, which may write any property.
    _CALL_RE = re.compile(r"(Call|Construct)")

    def add_result(self, result: OpcodeResult) -> None:
        self.results.append(result)

        if self._MEMORY_STORE_RE.match(result.entry.opcode):
            self._log_store(result)
        elif self._CALL_RE.match(result.entry.opcode):
            self.call_count += 1

        if not result.name:
            return

        prev = self.registers.get(result.name)
        version = prev.version + 1 if prev else 0

        # Snapshot BEFORE the register table is updated: a self-referencing
        # value (`r3 = r3.a`) must record the OLD version of r3 so that it
        # reads as stale as soon as this very definition replaces it.
        operand_versions = self._capture_operand_versions(result)

        reads_memory = (
                result.value is not None
                and not result.entry.opcode.startswith("Put")
                and any(isinstance(node, MemberExpression) for node in result.value.walk())
        )

        state = RegisterState(
            definition=result, version=version, operand_versions=operand_versions,
            memory_epoch=len(self.store_log) if reads_memory else None,
            call_epoch=self.call_count,
            memory_reads=read_members(result.value) if reads_memory else (),
        )
        self.registers[result.name] = state
        self.history.setdefault(result.name, []).append(state)

        if any(
                name == result.name and read < result.address
                and any(start <= read and result.address <= end for start, end in self.loop_ranges)
                for name, read in self.loop_top_reads
        ):
            state.materialize()

    def _log_store(self, result: OpcodeResult) -> None:
        member = stored_member(result.value)
        if member is not False:
            self.store_log.append(member)

    _REGISTER_NAME_RE = re.compile(r"r\d+")

    def _capture_operand_versions(self, result: OpcodeResult) -> tuple[tuple[str, int], ...]:
        value = result.value
        if value is None:
            return ()

        captured: dict[str, int] = {}
        for node in value.walk():
            if isinstance(node, Identifier) and self._REGISTER_NAME_RE.fullmatch(node.name):
                state = self.registers.get(node.name)
                if state is not None:
                    captured[node.name] = state.version

        return tuple(captured.items())

    # Opcodes whose first register operand is a READ (or that have no
    # destination), so they never overwrite it.
    _NON_WRITING_OPCODE_RE = re.compile(
        r"(J|Put|Store|Switch|Throw$|Ret$|SaveGenerator|ResumeGenerator|CompleteGenerator"
        r"|StartGenerator|SelectObject|Debugger)"
    )
    _FIRST_REGISTER_RE = re.compile(r"\s*Reg(?:8|32):\s*(\d+)")

    def current_instruction_overwrites(self, register_name: str) -> bool:
        """True if the instruction being handled writes `register_name`
        (first register operand of a value-producing opcode)."""
        entry = self.current_entry
        if entry is None or self._NON_WRITING_OPCODE_RE.match(entry.opcode):
            return False

        match = self._FIRST_REGISTER_RE.match(entry.args)
        return match is not None and f"r{match.group(1)}" == register_name

    def stale_kind(self, state: RegisterState) -> str | None:
        """How `state.value` has gone stale, if at all.

        - "self": its only stale operand is its own destination
          (`r3 = r3.a`). The `rN` inside then means the value BEFORE this
          definition, which stays true only while the definition's
          statement is folded away and the consumer overwrites `rN` itself
          (`r1 = r1.f; r1 = r1(x)` -> `r1 = r1.f(x)`).
        - "other": the value is a bare register alias (`Mov r5, r4` ->
          `r4`) and r4 was redefined since. Inlining would read the NEW r4.
        - None: still valid.

        A computed expression that mentions some OTHER redefined register
        is deliberately NOT reported: the redefinition is usually a
        constant/argument load that is itself folded away (so the register
        never changes in the output), and blocking those inlines turned
        `r1.ifTest.call(r2, 7)` into `r5 = r1.ifTest; r1 = r5(7)` without
        catching a confirmed bug. See the residual list in the notes.
        """
        # Put*: pseudo-definition - `obj[k] = v` re-published as a definition
        # of `obj` so the printer can chain `(o[0] = a)[1] = b`. Its value
        # mentions `obj` by design; it does not compute a new `obj`.
        if state.handler.startswith("Put"):
            return None

        if state.memory_epoch is not None and (self._stored_since(state) or self._changed_by_a_call(state)):
            # `r0 = r3[25]; r3[25] = null; throw r0`: the load ran before the
            # store, so its value is not what `r3[25]` reads now.
            return "memory"

        kind = None
        own = state.definition.name

        for name, version in state.operand_versions:
            current = self.registers.get(name)
            if current is not None and current.version == version:
                continue

            if name == own and current is state:
                kind = "self"
            elif (
                    current is not None
                    and name != own
                    and not isinstance(state.value, Identifier)
                    and self._redefined_by_kept_write(name, version)
            ):
                # A computed expression over a register that was since
                # reassigned by a statement that STAYS in the output (a call
                # result: `r6 = r7.index` ... `r7 = r9.getItemCount(...)`),
                # or by a write on only one path into the join being read
                # (`r6 = r3[0]` ... `r3 = r2 && r2[k]`). Inlined, it would
                # read the new value.
                return "other"
            elif isinstance(state.value, Identifier) and self._REGISTER_NAME_RE.fullmatch(state.value.name):
                # A bare register alias (`Mov r5, r4` -> value `r4`): the
                # alias only means anything while r4 still holds what it
                # held at the Mov. Any later write to r4 makes inlining the
                # alias wrong (it would read the NEW r4), and unlike a
                # computed expression there is no folded-away consumer
                # that could still make it right.
                return "other"

        return kind

    _CALLEE_OPERANDS_RE = re.compile(r"\s*Reg(?:8|32):\s*\d+,\s*Reg(?:8|32):\s*(\d+)(?:,\s*Reg(?:8|32):\s*(\d+))?")

    def _changed_by_a_call(self, state: RegisterState) -> bool:
        """A call ran since a member read was loaded and the read is DATA
        (`n = o.count; f(); use(n)`). A load consumed as the callee/`this` of
        the call being handled (`console.log` fetched before the argument's
        own call) is evaluated in that order by the source too."""
        if self.call_count == state.call_epoch:
            return False

        # `arguments.length` / `arguments[i]` are the call's own, which no
        # callee can change.
        if all(
                isinstance(read.obj, Identifier) and read.obj.name == "arguments"
                for read in state.memory_reads
        ):
            return False

        entry = self.current_entry
        if entry is not None and self._CALL_RE.match(entry.opcode):
            operands = self._CALLEE_OPERANDS_RE.match(entry.args)
            if operands is not None and state.definition.name in {
                f"r{group}" for group in operands.groups() if group is not None
            }:
                return False

        return True

    def _stored_since(self, state: RegisterState) -> bool:
        """A store since `state`'s load may have written a location it read."""
        for store in self.store_log[state.memory_epoch:]:
            if any(may_alias(read, store) for read in state.memory_reads):
                return True
        return False

    def _redefined_by_kept_write(self, name: str, version: int) -> bool:
        """Some definition of `name` after `version` is certain to leave the
        register changed in the printed output - not just the latest one: an
        earlier call result stays printed even if a folded load overwrote it
        afterwards."""
        branch_read = self._reading_for_a_branch()

        for later in self.history.get(name, ())[version + 1:]:
            if (
                    self._redefinition_prints(later)
                    or self._is_phi_write(later)
                    or (later.definition.name, later.definition.address) in self.printed_definitions
            ):
                return True

            # A constant written between a test's operands and its jump
            # (`r4 = r5.params == null; r5 = undefined; if (r4)`) is the
            # default of a join that prints later: whether it does is not known
            # yet, and a condition re-evaluated after it would read it.
            if branch_read and isinstance(later.value, (Literal, UndefinedLiteral)):
                return True

        return False

    def _reading_for_a_branch(self) -> bool:
        entry = self.current_entry
        return entry is not None and entry.opcode.startswith("J")

    def _is_phi_write(self, state: RegisterState) -> bool:
        """The definition ran on only one path into the join the current
        instruction reads after: it sits inside a forward jump's skipped span
        whose target is already behind us. The register then holds different
        values per path, so no single folded expression can stand for it -
        it is printed (as an `if` arm write or a folded `&&`/`||`/`?:`
        assignment), and a value computed from the older one is stale."""
        current = self.current_address
        if current is None:
            return False

        address = state.definition.address
        return any(start < address < end <= current for start, end in self.skip_ranges)

    def is_join_value(self, state: RegisterState) -> bool:
        """The register's current definition is a one-path write into the join
        being read AND an earlier definition reaches the same join on the
        skipping path (`r0 = a; if (!r0) { r0 = b }; <read r0>`): the read sees
        a merge of the two, so the arm's value alone is not what it holds."""
        return state.version > 0 and self._is_phi_write(state)

    def is_null_met_by_jumps(self, state: RegisterState) -> bool:
        """The definition is the landing point of a forward jump AND sits inside the span another forward jump
        skips, and the definition before it is a copy (`Mov`): a read AFTER the span (not the join a `?:` folds) merges the landed paths (`null`) with the
        skipping one (the earlier copy)."""
        current = self.current_address

        if current is None or state.version == 0:
            return False

        address = state.definition.address

        if -address in self.default_null_writes:
            return True

        earlier = self.history.get(state.definition.name, ())[state.version - 1]

        return (
            earlier.handler == "Mov"
            and any(start < earlier.definition.address < end == address for start, end in self.skip_ranges)
            and any(start < address < end < current for start, end in self.skip_ranges)
        )

    def is_join_passed(self, state: RegisterState) -> bool:
        """The definition is a one-path write whose skipped span ended BEFORE the current read, and the
        definition before it is the parameter: the join is behind us, so the register holds a merge of the two and the arm's value alone
        is not what it holds (`LoadParam r18; if (undefined === r18) r18 = null; ...; read r18`, 98/12637)."""
        current = self.current_address

        if current is None or state.version == 0:
            return False

        address = state.definition.address
        earlier = self.history.get(state.definition.name, ())[state.version - 1]

        return (address in self.default_null_writes or earlier.handler in _MEMBER_OR_PARAMETER_LOADS) and any(
            start < address < end < current for start, end in self.skip_ranges
        )

    def is_nested_join_value(self, state: RegisterState) -> bool:
        """The definition sits inside two or more forward jumps that all end at or
        before the current read, and an earlier definition exists: three or more
        paths meet here (`r1 = a; if (c) { r1 = b; if (d) r1 = a }; <read r1>`). No
        single `?:` stands for that merge, unlike the two-path join a `?:` folds."""
        current = self.current_address

        if current is None or state.version == 0:
            return False

        address = state.definition.address

        return sum(1 for start, end in self.skip_ranges if start < address < end <= current) >= 2

    def crosses_try_boundary(self, state: RegisterState) -> bool:
        """The definition ran inside a `try` range and the instruction being handled is
        outside it. A value that can throw (a member read: `p.aborted` on a getter or on
        `undefined`) inlined into such a reader would run OUTSIDE the `try`, where its
        `catch` no longer sees the throw (98/13768: `try { x = p.aborted } catch { return
        false } return typeof x === "boolean"`)."""
        current = self.current_address

        if current is None or self.generator_body:
            return False

        address = state.definition.address

        return any(
            handler["start"] <= address < handler["end"] and not handler["start"] <= current < handler["end"]
            for handler in self.metadata.get("exception_handlers", ())
        )

    @staticmethod
    def _redefinition_prints(state: RegisterState) -> bool:
        """The definition is kept as a statement of its own: a call/construct
        result is never folded into a reader, and a pinned one prints too."""
        return state.definition.definition_pinned or isinstance(
            state.value, (CallExpression, NewExpression, AwaitExpression, YieldExpression),
        )

    def may_inline(self, state: RegisterState) -> bool:
        """Whether `state.value` can be substituted at the read being handled."""
        kind = self.stale_kind(state)

        if kind is None:
            return True

        return (
                kind == "self"
                and not state.definition.definition_pinned
                and self.current_instruction_overwrites(state.definition.name)
        )

    def get_register_state(self, reg: int) -> RegisterState | None:
        return self.registers.get(f"r{reg}")

    def read_enters_loop(self, state) -> bool:
        """True if the instruction being handled sits in a loop range that the register's
        definition is outside of: inlining the value there runs it once per iteration."""
        current = self.current_address

        if current is None:
            return False

        address = state.definition.address

        return any(start <= current <= end and not start <= address <= end for start, end in self.loop_ranges)

    def is_rewritten_in_loop(self, reg: int, definition_address: int | None = None) -> bool:
        """True if `reg` is written again inside a loop range that holds the read being handled, even by a
        write LATER in address order (`Mov r11, r15` at the bottom of the body, read at its top). A register
        that still holds a parameter's value on entry then holds something else on the next iteration, so its
        reads must not be printed as the parameter (F-175)."""
        if self.current_address is None:
            return False

        return any(
            start <= self.current_address <= end
            and (definition_address is None or not start <= definition_address <= end)
            and any(start <= write <= end for write in self.loop_carried_writes.get(f"r{reg}", ()))
            for start, end in self.loop_ranges
        )

    def is_unsafe_loop_register(self, reg: int, definition_address: int) -> bool:
        """
        True if a read of `reg` at the instruction currently being
        handled (`self.current_address`) is unsafe to inline, because
        `reg` is redefined per-iteration within some loop range that
        also contains this read. Two ways that can happen:

        1. `reg`'s CURRENT definition (`definition_address`) is itself
           inside the same loop range as the read (e.g., a `Mov` aliasing
           a loop-body value, read again later in that same body).

        2. `reg` has ANY OTHER `write` (from `self.loop_carried_writes`,
           harvested in a first dispatch pass - see
           `OpcodeDispatcher.dispatch_all`) inside a loop range that also
           contains the read - even if that `write` comes LATER in address
           order than this read. This catches the self-referencing
           accumulator shape: a loop-carried register read near the top
           of the body but rewritten near the bottom (via the back-edge),
           where the "current definition" at read-time is still the
           pre-loop initial value.
        """
        if self.current_address is None:
            return False

        for start, end in self.loop_ranges:
            if not (start <= self.current_address <= end):
                continue

            if start <= definition_address <= end:
                return True

            for write_address in self.loop_carried_writes.get(f"r{reg}", ()):
                if start <= write_address <= end:
                    return True

        return False

    # Last rung: the plain level-1 copies and `GuardIntoConditionRegionPass`. Earlier rungs may structure the shape
    # better (98/2211: a `switch` with `case "left": case "right":`), and the copies of rungs 5+ change the layout
    # the guard fold matches (96/1351), so it gets a rung of its own.
    _FOLD_GUARDS_RUNG = 11

    # Beyond the last: rung 10's copies plus `ConstantEdgeThreadingCfgPass` (96/155). It only runs for a function every
    # earlier rung left with a `goto`, so nothing already goto-free is restyled; the guard fold of rung 11 is not
    # wanted with it (the fold needs the layout the threading gives).
    _THREADING_RUNG = 12

    # And one more: rung 10's copies plus a copy of a shared tail that only returns, throws or continues, for the jumpers
    # that reach it (98/2330, 96/7888). Last for the same reason: it only touches what nothing else structured.
    _TAIL_COPY_RUNG = 13

    # The same pass on rung 1's layout: rung 10's copies leave a `goto` into a block the copies then split (98/9589).
    _TAIL_COPY_PLAIN_RUNG = 14

    # Rung 1's layout with the `continue` stubs of an arm moved behind their tests, inside a `for ... of`'s `try` too
    # (98/8045: the shared tail the tests fall through to sits between the arm and its stubs).
    _LOOP_STUBS_RUNG = 15

    @classmethod
    def _rung(cls, level) -> "_Rung":
        """What retry `level` (False for the first attempt, then 1..15) switches on; see `_Rung`."""
        if not level:
            return _Rung()

        # The guard fold, threading and tail-copy rungs rebuild a layout of their own on top of rung 1 or 10.
        base = 1 if level in (cls._FOLD_GUARDS_RUNG, cls._TAIL_COPY_PLAIN_RUNG, cls._LOOP_STUBS_RUNG) else min(level, 10)

        return _Rung(
            copies=True, widen=base >= 2, regions=base >= 3, statements=base >= 4, own_values=base >= 5,
            per_predecessor=base >= 5, large=base >= 6, decided_threading=base >= 6, constant_sink=base >= 7,
            bridge_everywhere=base >= 8, sibling_loop_exits=base >= 9, relocate_terminal_tails=base >= 10,
            fold_guards=level == cls._FOLD_GUARDS_RUNG, edge_threading=level == cls._THREADING_RUNG,
            tail_copy=level in (cls._TAIL_COPY_RUNG, cls._TAIL_COPY_PLAIN_RUNG),
            loop_stubs=level == cls._LOOP_STUBS_RUNG,
        )

    def generate_js(
            self,
            verbose: bool = False,
            raw: bool = False,
            creator_facts: CreatorFacts | None = None,
    ) -> list[str]:
        first = self._attempt(verbose, raw, creator_facts, duplicate_returns=False)
        first_lost = self._lost_edges
        chosen = first
        levels: dict[int, Any] = {id(first): False}

        if not raw and (self._has_goto(first[0]) or first_lost):
            # A `return` block shared between early exits in different `if`
            # arms can leave a test without its exit (a raw `goto`). Only
            # then are the shared returns copied per jumper - doing it
            # always would restyle every function that merely has one.
            # Level 1 copies lone returns; level 2 (only if level 1 still
            # leaves a goto) also copies `throw`s and the closing return; level 3
            # also copies a tail of several blocks (98/1871) - kept
            # apart because widening it alone changed the shapes level 1
            # already fixed (96/652).
            #
            # A tree without a `goto` that LOST a path (`flow_audit`: the shared
            # `throw` the fall-through arm should run into, 98/12551) gets the same
            # retries; there a retry only wins when it is `goto`-free and loses fewer paths.
            whole = []

            for level in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, self._FOLD_GUARDS_RUNG, self._THREADING_RUNG,
                          self._TAIL_COPY_RUNG, self._TAIL_COPY_PLAIN_RUNG, self._LOOP_STUBS_RUNG):
                if level == self._LOOP_STUBS_RUNG and not self._has_goto(first[0]):
                    # It only removes a `goto`: a tree that merely loses a path by the audit keeps its shape
                    # (98/7633 `resolveTransition`).
                    continue

                retry = self._attempt(verbose, raw, creator_facts, duplicate_returns=level)
                if not retry[3]:
                    continue
                levels[id(retry)] = level
                if self._has_goto(retry[0]):
                    if not self._lost_edges:
                        whole.append(retry)
                    continue
                if self._has_goto(first[0]) or self._lost_edges < first_lost:
                    chosen = retry
                    break

            if chosen is first and first_lost and not self._has_goto(first[0]) and whole:
                # The first attempt silently loses a path (98/10128: a clamped `x` never reaches the range
                # test) and no retry fixes it without a `goto`. A `goto` says the structure is missing;
                # a wrong tree says nothing: keep the retry that loses no path.
                chosen = min(whole, key=lambda r: sum("goto label_" in line for line in r[0]))

            if chosen is first and not first_lost and self._has_goto(first[0]) and whole:
                # No retry is `goto`-free: the one with the fewest `goto`s still beats the first attempt when it
                # has fewer (98/2474: the copies of the shared `return ""` of levels 1+ remove `label_899`).
                def gotos(result) -> int:
                    return sum("goto label_" in line for line in result[0])

                best = min(whole, key=gotos)

                if gotos(best) < gotos(first):
                    chosen = best

        if not raw and self._has_goto(chosen[0]):
            # What no rung structures prints as a labeled block with `break label_N;` (`_labeled_exits`): the same
            # tree, the same rung, only the jumps that stay are written in a form JavaScript has.
            labeled = self._attempt(verbose, raw, creator_facts, duplicate_returns=levels[id(chosen)],
                                    labeled_exits=True)

            if labeled[3] and not self._has_goto(labeled[0]):
                chosen = labeled

        lines, reason, _, _, records = chosen  # (lines, reason, failed, ok, records)
        # Only the attempt that is used speaks: the other one's warnings
        # (unstructured blocks, ...) describe output nobody sees.
        for record in records:
            logging.getLogger(record.name).handle(record)

        if raw:
            return lines

        return self._warn_if_invalid_js(lines, reason)

    def _attempt(self, verbose, raw, creator_facts, duplicate_returns, labeled_exits=False):
        """One `_generate_js` run with its log records held back.

        Returns `(lines, reason, failed, ok, records)`; an exception inside
        the retry is treated as "no better output" instead of failing the
        function the first attempt already produced."""
        handler = _RecordBuffer()
        package_logger = logging.getLogger("hermes_decompiler")
        # The CLI's console handler sits on this very logger: take it off for
        # the attempt, or the records print once per attempt AND once again
        # when the chosen attempt's are replayed.
        saved_handlers = package_logger.handlers[:]
        saved_propagate = package_logger.propagate
        package_logger.handlers = [handler]
        package_logger.propagate = False

        failure = None

        try:
            lines, reason = self._generate_js(verbose, raw, creator_facts, duplicate_returns, labeled_exits)
            return lines, reason, False, True, handler.records
        except Exception as error:
            if not duplicate_returns:
                raise
            failure = error
            return [], None, True, False, []
        finally:
            package_logger.handlers = saved_handlers
            package_logger.propagate = saved_propagate

            if failure is not None:
                # Not shown by default, but a retry that raises is otherwise invisible
                # (96/7556: level 2 died in `compute_dominators` and nothing said so).
                logging.getLogger(__name__).debug(
                    "retry level %s failed: %r", duplicate_returns, failure, exc_info=failure
                )

    @staticmethod
    def _has_goto(lines: list[str]) -> bool:
        return any("goto label_" in line for line in lines)

    @staticmethod
    def _resolve_generator_dispatch(cfg: CFG, creator_facts: CreatorFacts | None) -> tuple[str, bool] | None:
        """Rewrites a generator/async body's suspend/resume dispatch in `cfg`; returns why it may still be left raw.

        The reason is `(text, confirmed)`: `confirmed=False` is only a plausible explanation (no batch tables
        also means nobody knows whether this body is a generator at all), so the warning words the two cases
        differently."""
        unresolved_dispatch_reason: tuple[str, bool] | None = None

        if creator_facts is None:
            unresolved_dispatch_reason = (
                "no batch_tables were provided (see FileOperations.build_batch_tables), "
                "so if this body is a generator/async function its suspend-resume dispatch "
                "could not be detected or resolved",
                False,
            )
        elif creator_facts.is_generator:
            # Must run before verify()/compute_dominators()/compute_loops()
            # below: it can replace cfg.entry and cfg.blocks outright, and
            # every one of those would otherwise be computed against a CFG
            # shape this rewrite is about to discard. See
            # GeneratorStateDispatchCfgPass's module docstring for why this
            # has to happen at the CFG level at all, rather than as an
            # ordinary StructuralAnalyzer pass - the short version is that
            # unlike every other pass there, this one is gated on a fact
            # (`creator_facts`) no single CFG can determine about itself on
            # hbc97+ (see CreatorTable).
            dispatch = generator_dispatch.detect(cfg)

            if dispatch is not None:
                applied = GeneratorStateDispatchCfgPass(
                    cfg, dispatch, is_async=creator_facts.is_async,
                ).run()

                if applied:
                    logger.debug(
                        "Generator dispatch on env[%d] rewritten: %d suspend site(s).",
                        dispatch.resume_slot, len(dispatch.suspend_sites),
                    )
                else:
                    unresolved_dispatch_reason = (
                        "a generator/async dispatch chain was recognized but this "
                        "pass declined to fold it (see GeneratorStateDispatchCfgPass.run's "
                        "own all-or-nothing contract - logged above at DEBUG)",
                        True,
                    )
            else:
                # A resolved generator/async body with no recognized
                # dispatch - most likely a shape `generator_dispatch`
                # doesn't cover yet (`yield*`, an async generator, or
                # something else entirely). Left as the raw goto form;
                # worth knowing about rather than silently accepting.
                logger.debug(
                    "Function is a resolved generator/async body but no state-dispatch "
                    "machine was recognized in it; rendering the raw goto form.",
                )
                unresolved_dispatch_reason = (
                    "this is a resolved generator/async body whose suspend-resume dispatch "
                    "shape isn't one generator_dispatch.detect recognizes yet "
                    "(e.g. `yield*`, an async generator)",
                    True,
                )

        return unresolved_dispatch_reason

    @staticmethod
    def _run_layout_passes(cfg: CFG, rung: _Rung) -> None:
        """The CFG passes of one retry rung: the copies of shared returns/tails, then the layout fix-ups."""
        if rung.copies:
            SharedReturnDuplicationCfgPass(
                cfg, widen=rung.widen, statements=rung.statements, own_values=rung.own_values
            ).run()
            if rung.edge_threading:
                ConstantEdgeThreadingCfgPass(cfg).run()

            if rung.tail_copy:
                TerminalTailRegionCopyCfgPass(cfg).run()

            SharedTailDuplicationCfgPass(
                cfg, regions=rung.regions, per_predecessor=rung.per_predecessor, large=rung.large,
            ).run()

            if rung.decided_threading:
                DecidedTestThreadingCfgPass(cfg).run()

            if rung.constant_sink:
                TestConstantSinkCfgPass(cfg).run()

            FallThroughLayoutCfgPass(cfg).run()

        if rung.relocate_terminal_tails or rung.loop_stubs:
            FallThroughLayoutCfgPass(cfg).relocate_terminal_tails(loop_stubs=rung.loop_stubs)
        FallThroughLayoutCfgPass(cfg).bridge_remaining(everywhere=rung.bridge_everywhere)

    def _generate_js(
            self,
            verbose: bool,
            raw: bool,
            creator_facts: CreatorFacts | None,
            duplicate_returns: int,
            labeled_exits: bool = False,
    ) -> tuple[list[str], tuple[str, bool] | None]:
        # Clone every result before handing it to the CFG/structuring
        # passes below: those passes routinely reassign an OpcodeResult's
        # `.value`/`.statement`/`.terminator`/`.definition_used` in place
        # (see `OpcodeResult.clone`'s docstring for why that's otherwise
        # unsafe). Building the CFG from clones means those reassignments
        # land on throwaway wrappers instead of `self.results`, so this
        # method stays safe to call more than once against the same
        # `HermesAnalysis` - e.g. `Decompiler.render()` called for both
        # `raw=True` and `raw=False` output from one `build_context()`.
        rung = self._rung(duplicate_returns)

        results = [result.clone() for result in self.results]

        cfg = CFG.from_results(results, self.metadata.get("exception_handlers", []))

        # Why this function's own suspend/resume dispatch might still be
        # left in its raw, unstructured `goto`/`if (...) goto` form by the
        # time `JSEmitter` runs below - tracked here (reason, confirmed)
        # so the invalid-JS check after `JSEmitter.emit` can explain
        # *why*, not just *that*. `confirmed=False` means this is only a
        # plausible explanation (batch_tables being absent also means we
        # don't even know whether this body is a generator/async at
        # all), not a definite diagnosis - the warning below has to word
        # those two cases differently rather than asserting a cause this
        # function was never actually able to verify.
        unresolved_dispatch_reason = self._resolve_generator_dispatch(cfg, creator_facts)

        # `[a, b] = src` as one statement instead of the iterator-protocol
        # diamonds. Needs to see the final block order, after the generator
        # rewrite above, and before any analysis is computed.
        # A suspend-resume machine nothing recognised stays in its raw form: layout passes that only
        # relax for ordinary functions leave it alone.
        cfg.unresolved_dispatch = bool(unresolved_dispatch_reason and unresolved_dispatch_reason[1])
        ArrayDestructuringCfgPass(cfg).run()
        EnvArrayDestructuringCfgPass(cfg).run()
        self._run_layout_passes(cfg, rung)
        # The last rung also lets one loop exit be a `break` while others leave for the same block (LoopBreakStructurer).
        cfg.sibling_loop_exits = rung.sibling_loop_exits
        cfg.fold_arm_guards = rung.fold_guards
        cfg.loop_stubs = rung.loop_stubs
        cfg.verify()
        cfg.compute_dominators()
        cfg.compute_post_dominators()

        # ShortCircuitConditionCfgPass (stage 1 of StructuralAnalyzer.build())
        # requires cfg.loop_analysis to distinguish ordinary short-circuit
        # conditions from loop rotation artifacts.
        #
        # A rotated loop may duplicate the same guard or continue condition at
        # different points in the loop. Both tests can jump forward to the same
        # exit, which could otherwise be incorrectly folded into `a || b`.
        #
        # Therefore, loop analysis must be computed before build() runs.
        cfg.compute_loops()

        self._lost_edges = 0

        if raw:
            root = SequenceStructurer(cfg).run()
        else:
            root = StructuralAnalyzer(cfg).build()
            self._lost_edges = getattr(cfg, "lost_edges", 0)

        lines = JSEmitter(verbose).emit(root, labeled_exits=labeled_exits)

        # Raw output is the unstructured form on purpose: `goto`/`if (...) goto` there is expected, not a defect.
        return lines, unresolved_dispatch_reason

    @staticmethod
    def _warn_if_invalid_js(
            lines: list[str],
            unresolved_dispatch_reason: tuple[str, bool] | None,
    ) -> list[str]:
        """
        `StatementPrinter.visit_TerminatorJump`/`visit_TerminatorConditionalBranch`
        are the Printer's own fallback for a terminator no structurer
        pass claimed - `goto label_N;` / `if (...) goto label_N;`. Both
        are real Python-side output but neither is valid JavaScript
        syntax at all (`goto` isn't a JS keyword), so a caller that
        writes this straight to a `.js` file or feeds it to a JS parser
        gets a hard syntax error with no hint why.

        This is checked here, on the final emitted lines, rather than by
        asking every individual structurer pass whether it fully
        succeeded: `goto`/`label_` never appear in genuine output (no
        real JS construct this printer emits contains either token), so
        a plain substring scan is exact, and it catches every route to
        this shape in one place - not just the generator/async
        no-batch-context case this method's own caller already tracks a
        reason for (`unresolved_dispatch_reason`), but any other
        genuinely irreducible control flow a structurer pass simply
        doesn't cover yet.
        """
        if not any("goto label_" in line for line in lines):
            return lines

        if unresolved_dispatch_reason is not None:
            reason, confirmed = unresolved_dispatch_reason
            cause = reason if confirmed else f"possibly because {reason}"
        else:
            cause = (
                "this function's control flow could not be fully structured "
                "by any recognized loop/if/switch/try shape"
            )

        warning = [
            "// ⚠ WARNING: this output is NOT valid JavaScript.",
            f"// Cause: {cause}.",
            "// It contains raw `goto label_N;` / `if (...) goto label_N;` statements -",
            "// `goto` is not a JavaScript keyword, so this will fail to parse as-is.",
            "// If this is a generator/async function, re-run decompilation with batch_tables",
            "// built from the full section directory (FileOperations.build_batch_tables) so",
            "// its suspend/resume dispatch can be recognized before structuring runs.",
        ]

        logger.warning(
            "Emitted output contains unstructured `goto` statements and is not valid "
            "JavaScript (cause: %s).",
            cause,
        )

        return warning + lines
