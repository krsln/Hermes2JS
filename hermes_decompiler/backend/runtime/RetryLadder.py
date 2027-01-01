"""The retry ladder of `HermesAnalysis.generate_js`: which rung switches on what, and which attempt is kept (F-382).

Kept apart from the register state `HermesAnalysis` holds for the frontend; `HermesAnalysis` inherits it and supplies
`_generate_js` (one attempt at one rung) and `_warn_if_invalid_js`."""
import dataclasses
import logging
import threading
from typing import Any

from hermes_decompiler.frontend.batch_pipeline.tables import CreatorFacts

# One attempt at a time per process: `_attempt` swaps the handlers of the shared package logger (F-404).
_LOGGER_SWAP = threading.RLock()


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
    edge_threading: bool = False  # ConstantEdgeThreadingCfgPass
    tail_copy: bool = False  # TerminalTailRegionCopyCfgPass
    loop_stubs: bool = False  # FallThroughLayoutCfgPass.relocate_terminal_tails(loop_stubs=True)
    fallen_into_tails: bool = False  # SharedTailDuplicationCfgPass.copy_fallen_into_tails


class RetryLadder:
    """`generate_js` and the rungs it climbs; the host class does the work of one attempt."""

    _lost_edges: int = 0
    _skipped_joins: int = 0
    _fallen_into_copies: int = 0
    _refused_sibling_exits: bool = False
    _test_moved_past_code: bool = False
    _force_sibling_exits: bool = False

    def _generate_js(self, verbose, raw, creator_facts, duplicate_returns, labeled_exits=False) -> tuple[list[str], Any]:
        raise NotImplementedError

    def _warn_if_invalid_js(self, lines: list[str], reason: Any) -> list[str]:
        raise NotImplementedError

    # Beyond rung 10: rung 10's copies plus `ConstantEdgeThreadingCfgPass` (96/155). It only runs for a function every
    # earlier rung left with a `goto`, so nothing already goto-free is restyled. (Rung 11 was the guard fold,
    # `GuardIntoConditionRegionPass`, removed on 2026-12-07 as dead: no function in 96, 98 or 99 used it; the rungs
    # after it moved down by one.)
    _THREADING_RUNG = 11

    # And one more: rung 10's copies plus a copy of a shared tail that only returns, throws or continues, for the jumpers
    # that reach it (98/2330, 96/7888). Last for the same reason: it only touches what nothing else structured.
    _TAIL_COPY_RUNG = 12

    # The same pass on rung 1's layout: rung 10's copies leave a `goto` into a block the copies then split (98/9589).
    _TAIL_COPY_PLAIN_RUNG = 13

    # Rung 1's layout with the `continue` stubs of an arm moved behind their tests, inside a `for ... of`'s `try` too
    # (98/8045: the shared tail the tests fall through to sits between the arm and its stubs).
    _LOOP_STUBS_RUNG = 14

    # Not part of the climb: rung 1's layout plus a copy of a block that one way falls into and a test jumps to,
    # while the test's other way goes round it (a `case` that falls through into the next one, F-435). Tried only
    # when the chosen tree runs such a block on the way that goes round it (`skipped_joins`).
    _FALL_THROUGH_CASE_RUNG = 15

    @classmethod
    def _rung(cls, level) -> "_Rung":
        """What retry `level` (False for the first attempt, then 1..15) switches on; see `_Rung`."""
        if not level:
            return _Rung()

        # The threading and tail-copy rungs rebuild a layout of their own on top of rung 1 or 10.
        plain = (cls._TAIL_COPY_PLAIN_RUNG, cls._LOOP_STUBS_RUNG, cls._FALL_THROUGH_CASE_RUNG)
        base = 1 if level in plain else min(level, 10)

        return _Rung(
            copies=True, widen=base >= 2, regions=base >= 3, statements=base >= 4, own_values=base >= 5,
            per_predecessor=base >= 5, large=base >= 6, decided_threading=base >= 6, constant_sink=base >= 7,
            bridge_everywhere=base >= 8, sibling_loop_exits=base >= 9, relocate_terminal_tails=base >= 10,
            edge_threading=level == cls._THREADING_RUNG,
            tail_copy=level in (cls._TAIL_COPY_RUNG, cls._TAIL_COPY_PLAIN_RUNG),
            loop_stubs=level == cls._LOOP_STUBS_RUNG,
            fallen_into_tails=level == cls._FALL_THROUGH_CASE_RUNG,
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
        skipped: dict[int, int] = {id(first): self._skipped_joins}
        refused: dict[int, bool] = {id(first): self._refused_sibling_exits}
        moved: dict[int, bool] = {id(first): self._test_moved_past_code}
        labeled_form = False
        lost: dict[int, int] = {id(first): first_lost}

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

            for level in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, self._THREADING_RUNG, self._TAIL_COPY_RUNG,
                          self._TAIL_COPY_PLAIN_RUNG, self._LOOP_STUBS_RUNG):
                if level == self._LOOP_STUBS_RUNG and not self._has_goto(first[0]):
                    # It only removes a `goto`: a tree that merely loses a path by the audit keeps its shape
                    # (98/7633 `resolveTransition`).
                    continue

                retry = self._attempt(verbose, raw, creator_facts, duplicate_returns=level)
                if not retry[3]:
                    continue
                levels[id(retry)] = level
                skipped[id(retry)], lost[id(retry)] = self._skipped_joins, self._lost_edges
                refused[id(retry)], moved[id(retry)] = self._refused_sibling_exits, self._test_moved_past_code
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

        if not raw and skipped[id(chosen)]:
            # The tree has every path, and one of them runs a block it goes round: no scan sees that, and no rung
            # of the climb is tried for it. The copy must leave nothing of the kind, no `goto` and no lost path.
            retry = self._attempt(verbose, raw, creator_facts, duplicate_returns=self._FALL_THROUGH_CASE_RUNG)

            if (retry[3] and self._fallen_into_copies and not self._skipped_joins and not self._has_goto(retry[0])
                    and self._lost_edges <= lost[id(chosen)]):
                chosen = retry
                levels[id(chosen)] = self._FALL_THROUGH_CASE_RUNG
                lost[id(chosen)], refused[id(chosen)] = self._lost_edges, self._refused_sibling_exits
                moved[id(chosen)] = self._test_moved_past_code

        if not raw and self._has_goto(chosen[0]):
            # What no rung structures prints as a labeled block with `break label_N;` (`_labeled_exits`): the same
            # tree, the same rung, only the jumps that stay are written in a form JavaScript has.
            labeled = self._attempt(verbose, raw, creator_facts, duplicate_returns=levels[id(chosen)],
                                    labeled_exits=True)

            if labeled[3] and not self._has_goto(labeled[0]):
                levels[id(labeled)] = levels[id(chosen)]
                lost[id(labeled)], refused[id(labeled)] = self._lost_edges, self._refused_sibling_exits
                moved[id(labeled)] = self._test_moved_past_code
                chosen, labeled_form = labeled, True

        if not raw and refused[id(chosen)]:
            chosen = self._with_sibling_exits(
                chosen, lost[id(chosen)], moved[id(chosen)], verbose, raw, creator_facts, levels[id(chosen)],
                labeled_form)

        lines, reason, _, _, records = chosen  # (lines, reason, failed, ok, records)
        # Only the attempt that is used speaks: the other one's warnings
        # (unstructured blocks, ...) describe output nobody sees.
        for record in records:
            logging.getLogger(record.name).handle(record)

        if raw:
            return lines

        return self._warn_if_invalid_js(lines, reason)

    def _with_sibling_exits(self, chosen, lost, moved, verbose, raw, creator_facts, level, labeled_exits) -> Any:
        """The chosen rung once more with the loop exits let through that were refused only because another exit
        leaves for the same block: without them the `break`s are not printed (F-465). It is kept unless it has more
        `goto`s, loses more paths than `chosen`, or moves a loop's test past code `chosen` kept behind it. No rung of the climb is tried for it: nothing else in the output
        shows that a `break` is missing."""
        self._force_sibling_exits = True
        try:
            retry = self._attempt(verbose, raw, creator_facts, duplicate_returns=level, labeled_exits=labeled_exits)
        finally:
            self._force_sibling_exits = False

        def gotos(result) -> int:
            return sum("goto label_" in line for line in result[0])

        worse = self._lost_edges > lost or (self._test_moved_past_code and not moved)

        return retry if retry[3] and gotos(retry) <= gotos(chosen) and not worse else chosen

    def _attempt(self, verbose, raw, creator_facts, duplicate_returns, labeled_exits=False) -> Any:
        """One `_generate_js` run with its log records held back.

        Returns `(lines, reason, failed, ok, records)`; an exception inside
        the retry is treated as "no better output" instead of failing the
        function the first attempt already produced."""
        with _LOGGER_SWAP:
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

