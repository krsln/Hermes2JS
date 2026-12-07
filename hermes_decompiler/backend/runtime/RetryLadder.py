"""The retry ladder of `HermesAnalysis.generate_js`: which rung switches on what, and which attempt is kept (F-382).

Kept apart from the register state `HermesAnalysis` holds for the frontend; `HermesAnalysis` inherits it and supplies
`_generate_js` (one attempt at one rung) and `_warn_if_invalid_js`."""
import dataclasses
import logging
from typing import Any

from hermes_decompiler.frontend.batch_pipeline.tables import CreatorFacts


class _RecordBuffer(logging.Handler):
    """Collects log records so a discarded attempt can be silenced."""

    def __init__(self) -> None:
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


class RetryLadder:
    """`generate_js` and the rungs it climbs; the host class does the work of one attempt."""

    _lost_edges: int = 0

    def _generate_js(self, verbose, raw, creator_facts, duplicate_returns, labeled_exits=False) -> tuple[list[str], Any]:
        raise NotImplementedError

    def _warn_if_invalid_js(self, lines: list[str], reason: Any) -> list[str]:
        raise NotImplementedError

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

    def _attempt(self, verbose, raw, creator_facts, duplicate_returns, labeled_exits=False) -> Any:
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

