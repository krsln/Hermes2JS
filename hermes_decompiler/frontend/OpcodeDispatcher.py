from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hermes_decompiler.core.Exceptions import AnalysisContextError, NoHandlerError, OpcodeDispatchError
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.frontend.handlers import HandlerLoader, OpcodeHandler, OpcodeContext
from hermes_decompiler.frontend.opcode import OpcodeEntry, OpcodeResult
from hermes_decompiler.ir.expressions import AwaitExpression, Expression, Identifier, RawExpression

if TYPE_CHECKING:
    from hermes_decompiler.backend.runtime import HermesAnalysis

logger = get_logger(__name__)

# Whether `HandlerLoader.load()` has already run in this process. Guards
# the lazy call in `OpcodeDispatcher.__init__` below so the (idempotent)
# module walk only happens once per process, same as the old module-load
# side effect did - see that method for why it's no longer done here at
# import time.
_handlers_loaded = False


_LEAVING_OPCODES = frozenset({"Ret", "Throw", "Jmp", "JmpLong"})


class OpcodeDispatcher:
    """
        Responsible for routing OpcodeEntry objects to their corresponding
        OpcodeHandler implementations.
    """

    def __init__(self, analysis: HermesAnalysis, *, function_id: int | None = None, batch_tables=None):
        # Loading handlers here - on first actual use - rather than as a
        # module-level call is deliberate: `HandlerLoader.load()` defaults
        # to `strict=True`, so a single broken handler module raises
        # `HandlerLoadError`. Raising that as a side effect of merely
        # `import`-ing this module would take down every caller of
        # anything in this package, including ones that never dispatch a
        # single opcode (e.g. tooling that just wants `OpcodeEntry`).
        # Deferring it to here means the failure surfaces at the same
        # point dispatch would otherwise start, through the ordinary
        # call/exception path already exercised by `Decompiler.build_context`,
        # instead of before any of that code can even run.
        global _handlers_loaded
        if not _handlers_loaded:
            HandlerLoader.load()
            _handlers_loaded = True

        if not analysis:
            raise AnalysisContextError("Analysis context cannot be None")
        self.analysis = analysis
        # Both simply threaded through into every OpcodeContext this
        # dispatcher builds - see PipelineContext.function_id/batch_tables
        # for what they are and OpcodeContext for why handlers need them.
        self.function_id = function_id
        self.batch_tables = batch_tables

    def dispatch(self, entry: OpcodeEntry, entries: list[OpcodeEntry], index: int) -> OpcodeResult:
        """
            Dispatch a single opcode to its handler.

            Raises:
                NoHandlerError: No handler registered for this opcode.
                OpcodeDispatchError: Handler raised an exception.
        """

        handler_cls = OpcodeHandler.get_handler(entry.opcode)

        if not handler_cls:
            # Not logged here - `_run_pass()` below is the single place that
            # logs a `NoHandlerError` (it also decides strict vs. recover),
            # so logging here too would double-log every occurrence.
            raise NoHandlerError(entry.opcode)

        try:
            context = OpcodeContext(
                self.analysis, entry, entries, index,
                function_id=self.function_id, batch_tables=self.batch_tables,
            )
            return handler_cls.handle(context)
        except Exception as e:
            raise OpcodeDispatchError(entry.opcode, entry.bytecode, e) from e

    @staticmethod
    def dispatch_all(
            entries: list[OpcodeEntry],
            analysis: HermesAnalysis,
            *,
            strict: bool = False,
            function_id: int | None = None,
            batch_tables=None,
    ) -> None:
        # Static, one-time backward-jump scan - see `compute_loop_ranges`.
        # Shared by both passes below.
        loop_ranges = OpcodeDispatcher.compute_loop_ranges(entries)
        skip_ranges = OpcodeDispatcher.compute_skip_ranges(entries)
        default_null_writes = OpcodeDispatcher.compute_default_null_writes(entries)
        chain_tail_writes = OpcodeDispatcher.compute_chain_tail_writes(entries)
        default_boolean_writes = OpcodeDispatcher.compute_default_boolean_writes(entries)

        # --- Pass 1 (scratch, discarded) ---------------------------------
        # Runs the exact same dispatch as the real pass, on a throwaway
        # HermesAnalysis, purely to harvest which register gets WRITTEN
        # at which address. `dest_reg`/`entry.address` are recorded on
        # every OpcodeResult unconditionally (regardless of any inlining
        # decision), so this pass doesn't need loop-range awareness
        # itself to produce correct data - it only needs to finish a
        # normal walk. Errors are always swallowed here (never `strict`):
        # a bad opcode shouldn't stop harvesting, and any real error is
        # still reported/raised by pass 2 below.
        scratch = type(analysis)(metadata=analysis.metadata)
        scratch.loop_ranges = loop_ranges
        scratch.skip_ranges = skip_ranges
        scratch.default_null_writes = default_null_writes
        scratch.chain_tail_writes = chain_tail_writes
        scratch.default_boolean_writes = default_boolean_writes
        OpcodeDispatcher._run_pass(
            entries, scratch, strict=False, function_id=function_id, batch_tables=batch_tables,
        )

        loop_carried_writes: dict[str, list[int]] = {}
        for result in scratch.results:
            if result.dest_reg is None:
                continue
            address = result.address
            if any(start <= address <= end for start, end in loop_ranges):
                loop_carried_writes.setdefault(result.name, []).append(address)

        # Which definitions the scratch pass left PRINTED as a statement of
        # their own: pinned by a bare `rN` read, or never folded into a reader
        # (`r0 = undefined` kept as `this` of a call that prints no `this`). A
        # later definition that prints makes an EARLIER value built from that
        # register stale - the read of the older value comes before the code
        # that pins/leaves the newer one, so pass 2 must be told. An unfolded
        # `Put*` pseudo-definition is not counted: it republishes the same
        # object (`o.k = v`), it is not a new value (a PINNED one is: it is
        # where an object/array literal under construction gets printed).
        analysis.printed_definitions = frozenset(
            (result.name, result.address)
            for result in scratch.results
            if result.dest_reg is not None
            and (result.definition_pinned or (not result.definition_used and not result.handler.startswith("Put")))
        )

        # --- Pass 2 (real) ------------------------------------------------
        # Same walk again, on the caller's actual `analysis`, now armed
        # with both the loop ranges and the loop-carried write addresses
        # harvested above - see `HermesAnalysis.defined_and_used_in_same_loop`.
        analysis.loop_ranges = loop_ranges
        analysis.skip_ranges = skip_ranges
        analysis.default_null_writes = default_null_writes
        analysis.chain_tail_writes = chain_tail_writes
        analysis.default_boolean_writes = default_boolean_writes
        analysis.loop_carried_writes = loop_carried_writes
        OpcodeDispatcher._run_pass(
            entries, analysis, strict=strict, function_id=function_id, batch_tables=batch_tables,
        )

    @staticmethod
    def _run_pass(
            entries: list[OpcodeEntry],
            analysis: HermesAnalysis,
            *,
            strict: bool,
            function_id: int | None = None,
            batch_tables=None,
    ) -> None:
        dispatcher = OpcodeDispatcher(analysis, function_id=function_id, batch_tables=batch_tables)
        # Only a generator's resume guard (`if (__resumeIsReturn) <copy of the finally>; return`) lays a dead-end
        # arm in front of a jump target on purpose; elsewhere the join logic below stays as it was.
        analysis.is_generator_body = any(entry.opcode == "ResumeGenerator" for entry in entries)
        sources = OpcodeDispatcher._lone_forward_sources(entries) if analysis.is_generator_body else {}

        guards: set[int] = set()

        for i, entry in enumerate(entries):

            if not entry.opcode:
                result = OpcodeResult(entry, value=RawExpression(source=f"// Unparsed: {entry.bytecode}"))
                analysis.add_result(result)
                continue

            if sources and entry.target_address is not None and OpcodeDispatcher._tests_the_resume_flag(entry, analysis):
                guards.add(entry.address)

            if (
                    i
                    and entry.address in sources
                    and sources[entry.address] in guards
                    and entries[i - 1].opcode in _LEAVING_OPCODES
            ):
                OpcodeDispatcher._forget_the_dead_end_arm(analysis, sources[entry.address], entry.address)

            analysis.current_address = entry.address
            analysis.current_entry = entry

            try:
                result = dispatcher.dispatch(entry, entries, i)

                # Special case for generator pattern
                if result.handler == "SaveGenerator":
                    OpcodeDispatcher._handle_generator_await(analysis)

            except NoHandlerError as e:
                logger.warning("No handler for opcode '%s' (line=%r)", e.opcode, entry.bytecode)
                if strict:
                    raise
                result = OpcodeResult(entry, value=RawExpression(source=f"// Unhandled opcode: {e.opcode}"))
                analysis.add_result(result)
            except OpcodeDispatchError as e:
                logger.error("Dispatch error for opcode '%s': %s", e.opcode, e.cause, exc_info=True)
                if strict:
                    raise
                result = OpcodeResult(entry, value=RawExpression(source=f"// Error: {e.cause}"))
                analysis.add_result(result)

    @staticmethod
    def _lone_forward_sources(entries: list[OpcodeEntry]) -> dict[int, int]:
        """target address -> the jump's address, for a target that exactly one forward jump reaches."""
        found: dict[int, list[int]] = {}

        for entry in entries:
            if entry.target_address is not None and entry.target_address > entry.address:
                found.setdefault(entry.target_address, []).append(entry.address)

        return {target: jumps[0] for target, jumps in found.items() if len(jumps) == 1}

    @staticmethod
    def _tests_the_resume_flag(entry: OpcodeEntry, analysis: HermesAnalysis) -> bool:
        """`JmpTrue <Addr>, rN` where `rN` holds the flag `ResumeGenerator` set (a generator's return test)."""
        if entry.opcode not in ("JmpTrue", "JmpTrueLong", "JmpFalse", "JmpFalseLong"):
            return False

        registers = re.findall(r"Reg(?:8|32):\s*(\d+)", entry.args)
        state = analysis.get_register_state(int(registers[-1])) if registers else None

        return state is not None and isinstance(state.value, Identifier) and state.value.name == "__resumeIsReturn"

    @staticmethod
    def _forget_the_dead_end_arm(analysis: HermesAnalysis, jump: int, target: int) -> None:
        """The code between a forward jump and its target ends in a `Ret`/`Throw`/`Jmp`, so nothing it wrote
        reaches the target: there the registers hold what they held at the jump (96/8059, `Mov r2, r1` in the
        fall-through arm, `r2` read in the arm the jump goes to)."""
        for name, state in list(analysis.registers.items()):
            if not jump < state.definition.address < target or state.handler != "Mov":
                continue

            before = [s for s in analysis.history.get(name, ()) if s.definition.address <= jump]

            if before:
                analysis.registers[name] = before[-1]
            else:
                pass

    @staticmethod
    def _handle_generator_await(analysis: HermesAnalysis) -> None:
        """
        Rewrites

            rX = Call(...)
            SaveGenerator

        into

            rX = await Call(...)

        before any later opcode consumes that register.
        """

        if len(analysis.results) < 2:
            return

        prev = analysis.results[-2]

        if prev.handler.startswith("Call") and isinstance(prev.value, Expression):
            prev.value = AwaitExpression(argument=prev.value)

    @staticmethod
    def compute_default_boolean_writes(entries: list[OpcodeEntry]) -> set[int]:
        """Addresses of `LoadConstTrue/False R` right behind a conditional jump that jumps over just that load
        (`x ?? false`: a comparison jump, not `JmpTrue/JmpFalse`): the ternary/chain fold owns these, a read after them is not renamed."""
        writes: set[int] = set()

        for jump, load, following in zip(entries, entries[1:], entries[2:]):
            if load.opcode in ("LoadConstTrue", "LoadConstFalse") and jump.opcode.startswith("J") \
                    and not jump.opcode.startswith("Jmp") and jump.target_address == following.address:
                writes.add(load.address)

        return writes

    @staticmethod
    def compute_chain_tail_writes(entries: list[OpcodeEntry]) -> set[int]:
        """Addresses of `LoadConstString R` right behind a `JmpTrue R` that jumps over it: the last operand of `a || b || ""`.
        The read after the chain sees the merged value, not the string only that path wrote (98/2477)."""
        writes: set[int] = set()

        for jump, load, following in zip(entries, entries[1:], entries[2:]):
            if load.opcode != "LoadConstString" or not jump.opcode.startswith("JmpTrue"):
                continue

            if jump.target_address != following.address:
                continue

            target = re.findall(r"Reg\d+: (\d+)", load.args)
            tested = re.findall(r"Reg\d+: (\d+)", jump.args)

            if target and target[0] in tested:
                writes.add(load.address)

        return writes

    @staticmethod
    def compute_default_null_writes(entries: list[OpcodeEntry]) -> set[int]:
        """
        Addresses of `LoadConstNull R` that directly follow a forward conditional jump over it which tests `R`
        (`if (R === undefined) R = null` / `if (R == null) R = null`): a default, whose value is `null` on one path
        and what `R` held on the other (`HermesAnalysis.is_join_passed` is the reader). A `LoadConstNull` right behind a `Catch` is kept as the
        negated address.
        """
        writes: set[int] = set()
        # The target of the `Jmp` that ends the try body, by the address of the `Catch` behind it: the handler's body
        # is what lies between the two.
        before_catch = {
            catch.address: previous.target_address
            for previous, catch in zip(entries, entries[1:])
            if catch.opcode == "Catch" and previous.opcode == "Jmp"
        }

        for jump, load, following in zip(entries, entries[1:], entries[2:]):
            if load.opcode == "LoadConstNull" and jump.opcode == "Catch" and before_catch.get(jump.address) == following.address:
                writes.add(-load.address)  # a handler's `R = null`: the try body wrote `R` on the other path

            if load.opcode != "LoadConstNull" or jump.target_address != following.address:
                continue

            target = re.findall(r"Reg\d+: (\d+)", load.args)
            tested = re.findall(r"Reg\d+: (\d+)", jump.args)

            if target and target[0] in tested:
                writes.add(load.address)

        return writes

    @staticmethod
    def compute_skip_ranges(entries: list[OpcodeEntry]) -> list[tuple[int, int]]:
        """
        Spans `(jump address, target address)` of every FORWARD jump: whatever
        lies strictly inside is skipped when the jump is taken, so a write
        there happens on only one path. Static and CFG-free, like
        `compute_loop_ranges`; `HermesAnalysis._is_phi_write` is the reader.
        """
        return [
            (entry.address, entry.target_address)
            for entry in entries
            if entry.target_address is not None and entry.target_address > entry.address
        ]

    @staticmethod
    def compute_loop_ranges(entries: list[OpcodeEntry]) -> list[tuple[int, int]]:
        """
        Cheaply derive loop-body address ranges from raw disassembly, ahead
        of (and independent from) full CFG/loop construction.

        Every jump-family opcode already has `target_address` populated by
        `OpcodeEntry._parse_comment()` from the `# Address: ...` marker. Any
        jump whose target is BEHIND its own address is - by definition - a
        backward branch, i.e. a loop back-edge: the bytecode between the
        target and the jump instruction is the loop body (this holds for
        `while`/`for`/`do-while`/`for-of`/`for-in` lowering alike, since
        they all compile down to a conditional or unconditional backward
        jump at the bottom of the loop).

        This is intentionally a static, single-pass, list-of-ranges result
        - not a general CFG. It only needs to answer one question later
        (`HermesAnalysis.defined_and_used_in_same_loop`): "are these two
        addresses inside the same loop body?".
        """
        ranges: list[tuple[int, int]] = []

        for entry in entries:
            if entry.target_address is None:
                continue
            if entry.target_address < entry.address:
                ranges.append((entry.target_address, entry.address))

        return ranges
