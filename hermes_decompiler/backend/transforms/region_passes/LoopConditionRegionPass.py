from __future__ import annotations

from typing import Any

import dataclasses
from collections import deque

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import (
    IfRegion,
    LoopKind,
    LoopRegion,
    RegionVisitor,
    SequenceRegion,
)
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import AssignmentOperator, Node
from hermes_decompiler.ir.Operators import BinaryOperator, UnaryOperator
from hermes_decompiler.ir.expressions import (
    Expression,
    UnaryExpression,
    BinaryExpression,
    AssignmentExpression,
    Identifier,
    NumericLiteral, NullLiteral,
    UndefinedLiteral, StringLiteral, BooleanLiteral,
)
from hermes_decompiler.backend.transforms.shared import (
    has_side_effects, is_dead_around, is_dead_from, reads_operand, substitute_register,
)
from hermes_decompiler.backend.transforms.shared._repoint import _reads_register_by_name
from hermes_decompiler.ir.statements import BreakStatement
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch
from ._base import RegionPass

logger = get_logger(__name__)

_SAFE_INIT_VALUE_TYPES = (
    NumericLiteral, StringLiteral, BooleanLiteral,
    NullLiteral, UndefinedLiteral, Identifier,  # Identifier = plain register/Mov copy
)


_NEGATED_EQUALITY = {
    BinaryOperator.STRICT_NOT_EQUAL: BinaryOperator.STRICT_EQUAL,
    BinaryOperator.NOT_EQUAL: BinaryOperator.EQUAL,
}


def _test_of(condition: Expression | None, negated: bool) -> tuple[Expression | None, bool]:
    """`condition`, negated or not, with its `!`s counted out, so that two spellings of one test compare equal."""
    while isinstance(condition, UnaryExpression) and condition.operator == UnaryOperator.LOGICAL_NOT:
        condition, negated = condition.operand, not negated

    if isinstance(condition, BinaryExpression) and isinstance(condition.operator, BinaryOperator) \
            and condition.operator in _NEGATED_EQUALITY:
        condition = dataclasses.replace(condition, operator=_NEGATED_EQUALITY[condition.operator])
        negated = not negated

    return condition, negated


class _IfRegionsOf(RegionVisitor):
    """The `if` regions that replaced the conditional branch of one block."""

    def __init__(self, block: BasicBlock) -> None:
        self.block = block
        self.found: list[IfRegion] = []

    def visit_IfRegion(self, node: IfRegion) -> None:
        if node.source_block is self.block:
            self.found.append(node)

        super().visit_IfRegion(node)


class LoopConditionRegionPass(RegionPass, RegionVisitor):
    """Extracts the loop condition and classifies the physical loop shape.

    Supported shapes:

        `while`:

            `header`
              |
              +-- condition false --> exit
              |
              v
             body
              |
              +--------------------> header


        `do-while`:

            `header`
              |
             body
              |
            condition
              |
              +-- true ------------> header
              |
              +-- false -----------> exit


        for:

            header
              |
             body
              |
             update
              |
            condition
              |
              +-- true ------------> header
              |
              +-- false -----------> exit

    The important distinction between `do-while` and `for` is that a
    source-level `for` has a distinct update phase immediately before
    the loop guard.

    The pass is deliberately conservative. If the CFG does not provide
    enough evidence to distinguish the shapes, it does not invent a
    `for` loop.

    Once a loop is classified as `FOR`, this pass also attempts to
    recover the `initializer` and `update` expressions (see
    `_extract_for_components`) so the Printer can render a proper
    `for (init; cond; update)` header instead of leaving those slots
    empty.
    """

    def __init__(self, graph, cfg, flow) -> None:
        super().__init__(graph, cfg)
        # the flow before structuring: which registers the way around a loop still reads
        self.flow = flow

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self._extract(node)
        self.visit(node.body)

    # ------------------------------------------------------------------
    # Main extraction
    # ------------------------------------------------------------------

    def _extract(self, loop: LoopRegion) -> None:
        header = loop.header_block

        # Defensive reset. This matters if the pass is ever run twice
        # against the same region tree.
        loop.condition = None
        loop.condition_block = None
        loop.update_block = None
        loop.continue_target = None
        loop.break_target = None
        loop.initializer = None
        loop.update = None
        loop.loop_kind = LoopKind.WHILE

        if header in loop.latches:
            self._extract_self_loop(loop)
            return

        if self._try_guarded_latch(loop):
            return

        if self._try_top_tested(loop):
            return

        self._extract_bottom_tested_fallback(loop)

    def _extract_self_loop(self, loop: LoopRegion) -> None:
        header = loop.header_block

        # ------------------------------------------------------------------
        # 1. Self-loop
        # ------------------------------------------------------------------

        if header in loop.latches:
            if self._consume_guard(header, loop, LoopKind.DO_WHILE, update_block=None):
                loop.continue_target = header
                self._inline_condition_operands(loop, loop.condition_block)
                return

            logger.warning(
                "Loop header block %d (0x%x): self-loop with no valid "
                "guard; leaving loop unclassified.",
                header.id, header.address,
            )
            return

    def _try_guarded_latch(self, loop: LoopRegion) -> bool:
        """Step 2: a single latch with its own conditional guard; True when it was classified."""

        # ------------------------------------------------------------------
        # 2. Bottom-tested loop, tried FIRST when the latch itself carries
        #    a conditional guard.
        # ------------------------------------------------------------------
        #
        # A single latch with its own TerminatorConditionalBranch is a
        # strong, unambiguous signal that the loop's real condition lives
        # there, not at the header - even when the header's own branch
        # ALSO happens to satisfy the top-tested edge-exits shape (e.g. an
        # ordinary early-`break`-style `if` sitting at the very start of
        # the loop body). Must stay in lockstep with
        # `_predicates.is_loop_guard_shaped`, which the structuring passes
        # (_DominanceIfBuilder / _CompoundConditionFolder /
        # LoopBreakStructurer) use to decide whether to leave the header's
        # branch untouched for this pass - if the two disagree about which
        # block holds the "real" guard, one pass ends up consuming what
        # the other was relying on staying intact.

        if (
                len(loop.latches) == 1
                and isinstance(next(iter(loop.latches)).terminator, TerminatorConditionalBranch)
        ):
            latch = next(iter(loop.latches))

            update_block = self._find_for_update_block(loop, latch)

            if self._classify_bottom_tested(loop, latch, update_block):
                return True

            # Latch had a conditional branch but didn't parse as a valid
            # guard (both edges leave / both stay) - fall through to the
            # top-tested attempt below rather than giving up immediately;
            # a malformed bottom-tested guess shouldn't block a genuinely
            # valid top-tested reading of the header.

        return False

    def _try_top_tested(self, loop: LoopRegion) -> bool:
        """Step 3: `while (...)`; True when the header's own branch was the guard."""
        header = loop.header_block

        # ------------------------------------------------------------------
        # 3. Top-tested loop: while (...)
        # ------------------------------------------------------------------

        if self._header_has_pre_condition_work(header):
            # The header still carries printable instructions that run
            # BEFORE its own conditional branch (see
            # `_header_has_pre_condition_work`) - a plain
            # `while (cond) { ... }` would evaluate `cond` ahead of them,
            # so express it as `while (true) { <header>; if (!cond) break; ... }`
            # instead, which keeps the original execution order exactly.
            if self._guard_as_leading_break(header, loop):
                return True

        if self._consume_guard(header, loop, LoopKind.WHILE, update_block=None):
            loop.continue_target = header
            return True

        return False

    def _extract_bottom_tested_fallback(self, loop: LoopRegion) -> None:
        """Step 4: bottom-tested loop, generic fallback."""
        header = loop.header_block

        # ------------------------------------------------------------------
        # 4. Bottom-tested loop, generic fallback (multi-latch or a latch
        #    without its own conditional - already excluded by step 2's
        #    guard clause above, so this only runs for shapes step 2
        #    didn't even attempt).
        # ------------------------------------------------------------------

        if len(loop.latches) != 1:
            logger.warning(
                "Loop header block %d (0x%x): expected exactly one latch "
                "for bottom-tested loop classification, got %d.",
                header.id, header.address, len(loop.latches),
            )
            return

        latch = next(iter(loop.latches))

        if latch is header:
            return

        # The latch must carry the actual loop guard.
        if not isinstance(latch.terminator, TerminatorConditionalBranch):
            logger.debug(
                "Loop header block %d (0x%x): latch block %d (0x%x) "
                "does not contain a conditional guard.",
                header.id, header.address, latch.id, latch.address,
            )
            return

        # A bottom-tested loop can be either:
        #
        #     do { body } while (cond)
        #
        # or:
        #
        #     for (...; cond; update) { body }
        #
        # First determine whether this is the canonical `for` shape.
        update_block = self._find_for_update_block(loop, latch)

        if self._classify_bottom_tested(loop, latch, update_block):
            return

        logger.warning(
            "Loop header block %d (0x%x): no valid loop guard found.",
            header.id, header.address,
        )

    # ------------------------------------------------------------------
    # Top-tested loops whose header does work before its own condition
    # ------------------------------------------------------------------

    @staticmethod
    def _header_has_pre_condition_work(header: BasicBlock) -> bool:
        """True when `header` still holds PRINTED (not inlined-away)
        instructions other than its own terminator carrier, and every
        one of them is a plain side-effect-free value computation.

        A `while (cond) { body }` evaluates `cond` before anything in
        `body`, but every such instruction executes BEFORE the header's
        conditional branch in the real bytecode - typically the
        per-iteration alias copy and length reload a bytecode-level
        `while (i < arr.length)` needs so its comparison has fresh
        operands (`r6 = r4; r5 = param1.length; if (r6 >= r5) exit`).
        Printed inside a `while (...)` body they run AFTER the check
        instead: the first check reads registers nothing has set yet,
        and every later one reads whatever the previous iteration left
        behind (confirmed bug, `tryLoopMultiReturnTest`: the loop exited
        after a single iteration).

        Deliberately limited to side-effect-free header work. A header
        that calls something before its branch is the iterator-protocol
        shape (`r = it.next(); if (r.done) exit`) that `ForEachRegionPass`
        - which runs later and expects the ordinary `while (cond)` form
        - recognizes on its own, so those are left exactly as before.
        """
        printed = [
            instruction
            for instruction in header.instructions
            if (
                    instruction.terminator is None
                    and not instruction.definition_used
                    and (instruction.value is not None or instruction.statement is not None)
            )
        ]

        if not printed:
            return False

        return all(
            instruction.statement is None
            and not has_side_effects(instruction.value)
            for instruction in printed
        )

    def _guard_as_leading_break(self, header: BasicBlock, loop: LoopRegion) -> bool:
        """Turn the header's guard into `if (<exit condition>) break;`
        placed right after the header's own instructions, leaving the
        loop itself unconditional (`while (true)`).
        """
        if not self._consume_guard(header, loop, LoopKind.WHILE, update_block=None):
            return False

        continue_condition = loop.condition

        loop.condition = None
        loop.condition_block = None
        loop.loop_kind = LoopKind.ENDLESS
        loop.continue_target = header

        assert continue_condition is not None

        if (
                isinstance(continue_condition, UnaryExpression)
                and continue_condition.operator == UnaryOperator.LOGICAL_NOT
        ):
            exit_condition = continue_condition.operand
        else:
            exit_condition = UnaryExpression(UnaryOperator.LOGICAL_NOT, continue_condition)

        from hermes_decompiler.frontend.opcode import OpcodeEntry, OpcodeResult

        new_id = self.cfg.allocate_block_id()
        break_block = BasicBlock(new_id, address=header.address)
        entry = OpcodeEntry(bytecode="<synthetic>: BreakStatement", hex_address="")
        break_block.instructions.append(OpcodeResult(entry, statement=BreakStatement(label=None)))
        self.cfg.blocks.append(break_block)

        then_body = SequenceRegion()
        self.graph.transfer([break_block], then_body)

        if_region = IfRegion()
        if_region.condition = exit_condition
        if_region.then_body = then_body
        if_region.else_body = None

        owner = self.graph.owner(header)
        assert owner is not None
        self.graph.insert_at(owner, owner.children.index(header) + 1, if_region)

        return True

    # ------------------------------------------------------------------
    # Bottom-tested classification (shared by both call sites above)
    # ------------------------------------------------------------------

    def _break_at_end_of_body(self, loop: LoopRegion) -> None:
        from hermes_decompiler.frontend.opcode import OpcodeEntry, OpcodeResult

        last = loop.body.children[-1] if loop.body.children else None

        if isinstance(last, BasicBlock) and any(
                isinstance(getattr(i, "statement", None), BreakStatement) for i in last.instructions
        ) and last.address == -1:
            return

        block = BasicBlock(self.cfg.allocate_block_id(), address=-1)
        entry = OpcodeEntry(bytecode="<synthetic>: BreakStatement", hex_address="")
        block.instructions.append(OpcodeResult(entry, statement=BreakStatement(label=None)))
        self.graph.transfer([block], loop.body)

    def _classify_bottom_tested(
            self,
            loop: LoopRegion,
            latch: BasicBlock,
            update_block: BasicBlock | None,
    ) -> bool:
        """Try `for` classification first (when `update_block` was
        found), falling back to `do-while` - either because
        `update_block` is `None` to begin with, because
        `_consume_guard` itself doesn't accept `latch` as a valid
        guard, or because the new soundness check below rejects a
        `for` reading that `_consume_guard` DID accept. Shared by both
        call sites in `_extract` (the bottom-tested-tried-first path
        and the generic bottom-tested fallback), which differ only in
        WHEN they attempt this, never in the classification logic
        itself.

        Returns True if EITHER classification succeeded (`loop.loop_kind`
        is now `FOR` or `DO_WHILE`) - the caller should return
        immediately in that case. False means `latch`'s own branch
        didn't parse as a valid guard for EITHER kind at all - genuinely
        unrelated to this method's own soundness check, so the caller
        should keep trying whatever fallback comes next.

        The soundness check runs in two parts, both guarding the exact
        same claim from two different angles - that `cond` is ALSO
        safe to check once before the very first iteration, using
        whatever value each register it reads happens to hold at that
        point:

        1. `_condition_boundary_registers_safe` - `cond`'s OTHER
           operand (the loop's boundary/limit, e.g. an `arr.length`
           re-read every iteration). Hermes' own `for`-loop lowering
           routinely reuses that same register for something else
           entirely (typically the ONE-TIME "is the array even
           non-empty" guard's own boolean result) in the code that
           runs right before falling into the loop, specifically
           BECAUSE that register's pre-loop value is never actually
           read by the real bytecode before the loop recomputes it in
           `update_block` on the first iteration - only this pass's
           OWN `for`-header rendering invents a new, non-existent read
           of it. Left unchecked, that reuse gets misread as the
           boundary's "initial" value, corrupting the very first
           condition check (confirmed bug in
           `loopBreakCrossesTryBoundaryTest`/9477: the guard's boolean
           got misread as the array length, so the printed `for`
           compared the counter against `true`/`false` instead,
           exiting after one iteration).

        2. The induction register itself, right below. Unlike the
           boundary register, this one's own pre-loop write (if any)
           is already found and inspected by `_extract_initializer` -
           but that method's own docstring is explicit that finding
           NOTHING is treated as "nothing to extract", leaving
           `loop.initializer` empty as a "strictly worse but still
           correct fallback". It isn't always correct: when the
           induction register genuinely has no reaching write outside
           the loop at all (confirmed bug in
           `loopBreakCrossesTryBoundaryTest`/15089, and independently
           in `tryFinallyLoopBreakTest`/15084 - a DIFFERENT register
           playing the induction role, so not something (1) above
           already catches there), an empty initializer slot leaves it
           JS `undefined`, so `undefined < boundary` is simply always
           `false` and the loop never runs even once - not "worse",
           wrong. The distinguishing case this still has to let through
           unmodified: the induction register IS a `LoadParam` (or
           anything else) whose value was already established well
           before `update_block`'s own single immediate predecessor -
           `_extract_initializer` deliberately never looks that far
           back (see its own docstring), so its blank result there
           does NOT mean "undefined", only "out of this method's own,
           narrower, reach". `_find_pre_loop_definition`'s wider
           backward search (used here, but not reused BY
           `_extract_initializer` itself, to keep that method's own
           narrow, already-proven-safe scope untouched) is what tells
           these two "blank" cases apart.

        `do-while` sidesteps all of this outright: its condition is
        only ever evaluated AFTER the first iteration already ran, by
        which point `update_block` has freshly (re)established every
        register it touches - which is exactly why falling back to it
        is always safe, never just "less bad".
        """
        if latch not in loop.body.children and len(latch.predecessors) < 2:
            # The latch sits inside an `if` of the body and nothing else jumps to it (no `continue`): the
            # paths that skip it leave the loop through the `if`'s other edge, so printing its test as the `while (...)` of the loop would test (stale
            # registers) on those paths too (98/2474 `do { ... } while (r9 !== r14[r8])`). Left as a branch,
            # whose back edge is an explicit `continue`: what falls off the end of the body is the exit.
            self._break_at_end_of_body(loop)
            return False

        self._note_code_behind_the_latch(loop, latch)

        if update_block is not None and self._consume_guard(
                latch, loop, LoopKind.FOR, update_block=update_block):
            if not self._settle_as_for(loop, update_block):
                self._demote_to_do_while(loop, latch)
            return True

        if self._consume_guard(latch, loop, LoopKind.DO_WHILE, update_block=None):
            loop.continue_target = self._continue_target_of_do_while(latch)
            self._inline_condition_operands(loop, loop.condition_block)
            return True

        return False

    def _note_code_behind_the_latch(self, loop: LoopRegion, latch: BasicBlock) -> None:
        """Code follows the latch in the body (`goto` targets laid out behind it): a test moved to the end of the
        loop is run by the paths through that code too, which left the loop before. Recorded, so that the
        sibling-exit retry does not choose such a tree (F-465, 98/3523 `parseURL`)."""
        children = loop.body.children

        if latch in children and children[-1] is not latch:
            self.cfg.test_moved_past_code = True

    def _settle_as_for(self, loop: LoopRegion, update_block: BasicBlock) -> bool:
        """`_consume_guard` took the latch as a `for` guard: True when the loop stays a `for` (header
        extracted), False when it has to become a `do-while` (see `_classify_bottom_tested`)."""
        loop.update_block = update_block
        loop.continue_target = update_block

        induction_reg = self._infer_induction_register(
            loop.condition, loop.update_block, loop.condition_block,
        )

        safe = (
                induction_reg is not None
                and self._condition_boundary_registers_safe(loop, induction_reg)
                and not self._tests_a_scratch_register(loop, induction_reg)
        )

        if safe:
            # `_extract_initializer` BEFORE `_extract_update`,
            # reversing `_extract_for_components`'s own order:
            # `_extract_update` REMOVES the induction register's
            # update instruction from `update_block` the moment
            # it finds it, with nothing that would put it back
            # were this to revert to `do-while` afterward - so
            # the initializer check below has to happen, and
            # potentially trigger that revert, BEFORE
            # `_extract_update` ever touches `update_block`. The
            # two are otherwise independent (different blocks),
            # so swapping them is not a behavior change on its
            # own for the case that stays `for`.
            self._extract_initializer(loop)

            if loop.initializer is None and induction_reg is not None:
                definition = self._find_pre_loop_definition(loop, induction_reg)

                # A definition laid out AFTER the header only reaches it over an outer loop's back edge, never on
                # the first entry (96/2131: `r15 = r13.return` further down feeds `for (; r15 < r13; )`).
                # Nor does one folded into its readers: it is not printed, the header would read it unset (F-459).
                if definition is None or definition.definition_used or definition.address > loop.header_block.address:
                    safe = False

        if safe:
            # Only a loop that stays a `for`: its header is checked
            # before the first iteration, which is what the safety
            # checks above vouch for.
            self._inline_condition_operands(loop, loop.update_block, induction_reg)
            self._extract_update(loop)
            return True

        return False

    def _tests_a_scratch_register(self, loop: LoopRegion, reg: int) -> bool:
        """The register the latch tests is a temporary of the body, not a loop variable: nothing in the loop reads what
        it holds on entry, and the guard in front neither reads it nor tests the value it starts with. A header would
        test that unrelated value first (F-462: `for (; r25 > 0; r25 = r39.length)` with the default shape in `r25`,
        so the loop never ran)."""
        header = loop.header_block

        if not is_dead_from(self.flow, header.id, reg):
            return False

        inside = {block.id for block in loop.body.covered_blocks}

        for bid, successors, instructions in self.flow.blocks:
            if bid in inside or header.id not in successors or not instructions:
                continue

            branch = instructions[-1].terminator

            if isinstance(branch, TerminatorConditionalBranch) and (
                    reads_operand(instructions[-1], reg)
                    or self._tests_the_first_value(loop, reg, branch.condition, branch.target != header.address)
            ):
                return False

        return True

    def _tests_the_first_value(self, loop: LoopRegion, reg: int, guard: Expression, negated: bool) -> bool:
        """The guard makes the loop's test with the value `reg` starts with: `if (0 < n)` for `r7 = 0; r7 < r3`
        (F-439). The other side of the comparison is `_condition_boundary_registers_safe`'s question."""
        definition = self._find_pre_loop_definition(loop, reg)

        if definition is None or definition.value is None:
            return False

        entry_test, entry_negated = _test_of(guard, negated)
        loop_test, loop_negated = _test_of(loop.condition, False)
        tested = repr(Identifier(name=f"r{reg}"))

        if entry_negated != loop_negated:
            return False

        if repr(loop_test) == tested:
            operands: list[Expression] = [entry_test] if entry_test is not None else []
        elif isinstance(entry_test, BinaryExpression) and isinstance(loop_test, BinaryExpression) \
                and entry_test.operator == loop_test.operator:
            operands = [
                getattr(entry_test, side) for side in ("left", "right") if repr(getattr(loop_test, side)) == tested
            ]
        else:
            return False

        first = self._value_in_front(loop, definition.value)

        return any(self._value_in_front(loop, operand) == first for operand in operands)

    def _value_in_front(self, loop: LoopRegion, value: Expression) -> str:
        """`value` as text, followed back through the copies made in front of the loop (`r56 = r39; r39 = 0`)."""
        seen: set[str] = set()

        while isinstance(value, Identifier) and value.name[:1] == "r" and value.name[1:].isdigit() \
                and value.name not in seen:
            seen.add(value.name)
            definition = self._find_pre_loop_definition(loop, int(value.name[1:]))

            if definition is None or not isinstance(definition.value, _SAFE_INIT_VALUE_TYPES):
                break

            value = definition.value

        return repr(value)

    def _demote_to_do_while(self, loop: LoopRegion, latch: BasicBlock) -> None:
        """The `for` reading was rejected: the same condition, checked after the body."""
        # `loop.condition`/`loop.condition_block` (already set by
        # `_consume_guard` above) stay exactly as they are - a
        # `do-while`'s condition is the same expression, just
        # checked at a different point - so nothing about them
        # needs undoing here. `loop.initializer` (if the
        # induction-register check above is what failed) is left
        # as whatever `_extract_initializer` produced - `None` in
        # the failing case, since a `do-while` has no header slot
        # for it anyway.
        loop.loop_kind = LoopKind.DO_WHILE
        loop.update_block = None
        loop.continue_target = self._continue_target_of_do_while(latch)
        self._inline_condition_operands(loop, loop.condition_block)

    @staticmethod
    def _continue_target_of_do_while(latch: BasicBlock) -> BasicBlock | None:
        """The latch, unless it still holds statements: `continue` runs the `while` test and nothing else, so a
        jump to a latch that prints `r1 = r1 + 1;` ahead of it is no `continue` (98/10170)."""
        printed = [i for i in latch.instructions if i.value is not None or i.statement is not None]

        return None if printed else latch

    def _inline_condition_operands(self, loop: LoopRegion, block: BasicBlock | None,
                                   induction_reg: int | None = None) -> None:
        """Fold the bound the latch recomputes into the loop condition.

        A bottom-tested loop reloads its bound right before the compare
        (`r0 = r1 + 1; r7 = r14.length; if (r0 < r7) goto body`). Printed as
        a `for`, the header would read `r7` BEFORE the first iteration -
        where the only definition is the entry guard's, inlined into the
        guard and never printed - while `r7 = r14.length` stays behind as
        the last statement of the body. Putting the value into the condition
        (`i < r14.length`) is what the bytecode computes at that very point.

        Only for a plain value (no calls/assignments), read by nothing but
        the condition: not later in the function, and not by the next
        iteration before it writes the register again.

        `block` is the one the condition is evaluated at the end of: the
        update block of a `for`, or the latch of a `do-while` (`do { ... r1 = r12.length }
        while (r11 < r1)` becomes `while (r11 < r12.length)`).
        """
        if loop.condition is None or block is None:
            return

        for reg in sorted(self._registers_read(loop.condition) - {induction_reg}):
            index = next(
                (
                    i for i in range(len(block.instructions) - 1, -1, -1)
                    if block.instructions[i].terminator is None and block.instructions[i].dest_reg == reg
                ),
                None,
            )

            if index is None:
                continue

            instruction = block.instructions[index]
            value = instruction.value

            if (
                    value is None
                    or instruction.statement is not None
                    or instruction.definition_used
                    or has_side_effects(value)
                    or (induction_reg is not None and induction_reg in self._registers_read(value))
                    or self._header_would_read_the_bound(loop, reg, value, induction_reg)
                    or self._is_unsafe_to_reorder(block, index, value)
                    or self._definition_is_read_elsewhere(loop, reg, instruction)
            ):
                continue

            loop.condition = substitute_register(loop.condition, f"r{reg}", value)
            block.instructions.pop(index)

    def _header_would_read_the_bound(self, loop: LoopRegion, reg: int, value, induction_reg: int | None) -> bool:
        """`r1 = r1.length` reads the register it defines. A `for` header also
        runs before the FIRST iteration, so when the entry guard already
        replaced `r1` by that same length (`decode`, 96/7575) the inlined
        `r1.length` would read a number; the statement stays and the condition
        reads `r1`. When `r1` still holds the array going in (the usual
        `i < arr.length` loop) the inlined form is exactly right."""
        if induction_reg is None or reg not in self._registers_read(value):
            return False

        outside = self._find_pre_loop_definition(loop, reg)

        return outside is not None and repr(outside.value) == repr(value)

    def _definition_is_read_elsewhere(self, loop: LoopRegion, reg: int, definition) -> bool:
        """True when something other than the (already extracted) loop
        condition may read what `definition` writes to `r{reg}`: code after it
        in bytecode order, or the loop's own code up to and including it -
        reached through the back edge - up to the next write of the register.
        The definition itself counts: `r2 = r2 + 1` reads what the previous
        iteration wrote, so folding it into the condition would drop the
        update (F-410)."""
        if _reads_register_by_name(self.cfg, reg, definition.address):
            return True

        # A test behind the loop an `if` already took into its region (`if (r2 !== r10)`) is in no instruction any
        # more (99/3616 `parseUrlencoded`): ask the flow as it was before structuring.
        if any(not is_dead_around(self.flow, latch.id, loop.header_block.id, reg) for latch in loop.latches):
            return True

        loop_instructions = sorted(
            (
                instruction
                for block in loop.covered_blocks
                for instruction in block.instructions
                if instruction.address <= definition.address
            ),
            key=lambda instruction: instruction.address,
        )

        for instruction in loop_instructions:
            carried = [instruction.value, instruction.statement, getattr(instruction.terminator, "condition", None)]

            if any(node is not None and reg in self._registers_read(node) for node in carried):
                return True

            if instruction.dest_reg == reg:
                break

        return False

    def _condition_boundary_registers_safe(self, loop: LoopRegion, induction_reg: int | None) -> bool:
        """True unless some register `loop.condition` reads - OTHER than
        `induction_reg`, already covered separately by
        `_extract_initializer` - is redefined inside `loop.update_block`
        with a value that DOESN'T match what that same register holds
        on the path INTO the loop from outside. See
        `_classify_bottom_tested`'s own docstring for why a mismatch
        here specifically means "unsafe to print as `for`", not just
        "unsafe to fill in a cosmetic slot".

        A register `loop.condition` reads that ISN'T touched anywhere
        in `update_block` at all needs no check: nothing about entering
        the loop changes its value between the first iteration's
        condition check and any later one, so wherever it originally
        came from is equally valid at both points.
        """
        if loop.condition is None or loop.update_block is None:
            return True

        other_registers = self._registers_read(loop.condition)

        if induction_reg is not None:
            other_registers = other_registers - {induction_reg}

        if not other_registers:
            return True

        inside_values = {
            instruction.dest_reg: instruction.value
            for instruction in loop.update_block.instructions
            if (
                    instruction.terminator is None
                    and instruction.dest_reg is not None
                    and instruction.value is not None
            )
        }

        for reg in other_registers:
            inside_value = inside_values.get(reg)

            if inside_value is None:
                continue

            outside_instruction = self._find_pre_loop_definition(loop, reg)

            if (
                    outside_instruction is None
                    or repr(outside_instruction.value) != repr(inside_value)
            ):
                return False

        return True

    @staticmethod
    def _find_pre_loop_definition(loop: LoopRegion, reg: int) -> Any:
        """Backward BFS for `reg`'s reaching definition, confined
        entirely to blocks OUTSIDE the loop body.

        Deliberately NOT `_reaching_definition_block`: that method
        walks through ALL of `before_block`'s predecessors, including -
        for a block inside a loop - the back-edge from the loop's own
        latch. For a register redefined every iteration (exactly the
        shape this is checking), that back-edge path "finds" a second,
        different definition purely because the search wasn't confined
        to outside the loop in the first place, so the ambiguity check
        (`len(found_blocks) == 1`) trips and returns `None` even when
        there's a perfectly good, unambiguous OUTSIDE definition. This
        walk instead never crosses into `loop.body.covered_blocks` at
        all, so the loop's own per-iteration redefinition is never a
        candidate to begin with.

        Returns the single reaching-definition instruction (so the
        caller can inspect its VALUE, not just its location), or
        `None` when zero or more than one such instruction exists.
        """
        covered = loop.body.covered_blocks
        header = loop.header_block

        visited: set = set()
        queue = deque(
            predecessor
            for predecessor in header.predecessors
            if predecessor not in covered
        )

        found = []

        while queue:
            block = queue.popleft()

            if block in visited:
                continue
            visited.add(block)

            instruction = next(
                (
                    instr
                    for instr in reversed(block.instructions)
                    if instr.dest_reg == reg and instr.value is not None
                ),
                None,
            )

            if instruction is not None:
                found.append(instruction)
                continue

            queue.extend(
                predecessor
                for predecessor in block.predecessors
                if predecessor not in covered
            )

        if len(found) != 1:
            return None

        return found[0]

    @staticmethod
    def _consume_guard(block: BasicBlock, loop: LoopRegion, kind: LoopKind, update_block: BasicBlock | None) -> bool:
        """Consume a conditional branch with exactly one edge leaving the loop.

        The branch is removed from the BasicBlock, since its condition
        becomes loop.condition. update_block is metadata only - it is
        not used to determine the condition itself.
        """

        branch = block.terminator

        if not isinstance(branch, TerminatorConditionalBranch):
            return False

        exits = set(loop.exits)

        target_block = next(
            (
                successor
                for successor in block.successors
                if successor.address == branch.target
            ),
            None,
        )

        fallthrough_candidates = [
            successor
            for successor in block.successors
            if successor is not target_block
        ]

        if len(fallthrough_candidates) != 1:
            return False

        fallthrough_block = fallthrough_candidates[0]

        target_is_exit = (
                target_block is not None
                and target_block in exits
        )

        fallthrough_is_exit = fallthrough_block in exits

        if target_is_exit and not fallthrough_is_exit:
            # if (condition) goto exit
            #
            # Continue looping while !condition.
            condition: Expression = UnaryExpression(
                UnaryOperator.LOGICAL_NOT,
                branch.condition,
            )

        elif fallthrough_is_exit and not target_is_exit:
            # if (condition) goto body
            #
            # Continue looping while condition.
            condition = branch.condition

        else:
            # Both edges leave, or both edges stay inside.
            # This is not a loop guard.
            return False

        # ------------------------------------------------------------------
        # Consume the terminator.
        # ------------------------------------------------------------------

        block.terminator = None

        if (
                block.instructions
                and block.instructions[-1].terminator is branch
        ):
            block.instructions.pop()

        loop.condition = condition
        loop.condition_block = block
        loop.loop_kind = kind

        if update_block is not None:
            loop.update_block = update_block

        return True

    # ------------------------------------------------------------------
    # FOR detection
    # ------------------------------------------------------------------

    @staticmethod
    def _find_for_update_block(
            loop: LoopRegion,
            condition_block: BasicBlock,
    ) -> BasicBlock | None:
        """Locate the block holding the for loop's update instruction.

        For Hermes' canonical numeric-for lowering, the update
        operation and the loop guard can live in the same BasicBlock::

            Inc ...
            JLess ... -> header

        In that shape the condition block itself is the update block.
        For a separated update block, use the unique in-loop predecessor.
        """

        covered = loop.body.covered_blocks

        # Canonical Hermes:
        #
        #     update instruction
        #     conditional guard
        #
        # in the same block.
        if condition_block.instructions:
            non_terminator_instructions = [
                instruction
                for instruction in condition_block.instructions
                if instruction.terminator is None
            ]

            if non_terminator_instructions:
                return condition_block

        # Generic separated-update form:
        candidates = [
            predecessor
            for predecessor in condition_block.predecessors
            if predecessor in covered
               and predecessor is not condition_block
        ]

        if len(candidates) != 1:
            return None

        candidate = candidates[0]

        if candidate is loop.header_block:
            return None

        if condition_block not in candidate.successors:
            return None

        return candidate

    # ------------------------------------------------------------------
    # FOR component recovery (initializer / update)
    # ------------------------------------------------------------------

    def _extract_for_components(self, loop: LoopRegion) -> None:
        """Best-effort recovery of the `for(initializer; condition; update)` slots.

        Purely cosmetic: only affects what the Printer shows in the
        for(...) header. Never touches loop.condition or
        loop.loop_kind, which are already final by the time this runs.

        Two independent lookups happen here:

        1. update - the trailing register-defining instruction still
           sitting in loop.update_block (e.g. `Inc r5, r6` /
           `Mov r5, r6`). Removed from the block so it isn't also
           rendered as an ordinary statement inside the loop body - it
           now lives exclusively in the for header.
        2. `initializer` - the last assignment to the loop's induction
           register found in the loop header's single out-of-loop
           predecessor (e.g. `LoadConstZero r5` -> `let r5 = 0`).
           Likewise, removed from that block once captured.

        Both lookups are deliberately conservative and bail out
        (leaving loop.initializer / loop.update as None) whenever the
        shape isn't the simple, unambiguous case described above. A
        missing initializer or update is not an error - the Printer
        already renders an empty slot for either
        (`for (; cond; update)` etc.), a strictly worse but still
        correct fallback.
        """

        self._extract_update(loop)
        self._extract_initializer(loop)

    def _extract_update(self, loop: LoopRegion) -> None:
        """Pull the induction register's own update instruction into loop.update.

        Register-aware by design, mirroring `_extract_initializer`
        below (`_infer_induction_register` first, then search for
        that register's definition specifically) rather than blindly
        taking whichever dest_reg-bearing instruction sits last in the
        block.

        Filtering by `instruction.dest_reg == induction_reg` matters
        at three levels of loop nesting: `_find_for_update_block`'s
        generic fallback can then resolve to a block that also holds
        some deeper nested loop's own unrelated instruction (e.g., an
        alias Mov, or an unrelated counter Inc sitting at that address
        purely by CFG shape - see `tripleNestedLabeledTest`'s
        `Inc r4, r13` hit-counter, sharing a block with the innermost
        loop's real machinery). Taking the plain last instruction
        without this filter would grab that unrelated write instead,
        producing a for header with a self-referential-looking update
        (`r13 = r13 + 1`) that doesn't match the induction register at
        all. Filtering fails safe instead: if the real update
        instruction isn't in this block, loop.update simply stays None
        (Printer already renders an empty update slot) rather than a
        wrong one.

        One more shape the backward scan has to see through: Hermes
        sometimes persists the induction register to its backing
        environment slot (e.g. because the loop variable is captured -
        see `generatorWithLoopTest`, where suspending at a `yield`
        forces every live register out to the environment first) and
        then, in the very next instruction, reloads that exact same
        slot straight back into the exact same register - a `x = R;
        ...; R = x` round trip with no other write of `R` in between.
        That reload is real bytecode but is not itself the update - the
        genuine mutation (the `Inc`/`Add`/etc.) sits one instruction
        earlier, writing the very value the reload just reads back
        unchanged. Naively taking the LAST dest_reg match would grab
        the reload (`for (...; ...; r7 = r1[1][1])` - a plain re-read,
        not an increment) and leave the real `Inc` behind as an
        ordinary statement inside the loop body instead of the header.
        `_is_environment_roundtrip_reload` recognizes exactly this
        adjacent store-then-reload pair and skips it, so the scan
        continues backward onto the genuine update.
        """
        update_block = loop.update_block

        if update_block is None:
            return

        induction_reg = self._infer_induction_register(loop.condition, update_block, loop.condition_block)

        if induction_reg is None:
            return

        for index in range(len(update_block.instructions) - 1, -1, -1):
            instruction = update_block.instructions[index]

            if instruction.terminator is not None:
                continue

            if instruction.value is None or instruction.dest_reg is None:
                continue

            if instruction.dest_reg != induction_reg:
                # Some other register's instruction sharing this block
                # (see docstring above) - not the induction register's
                # own update. Keep scanning backward rather than
                # accepting the first/last thing found.
                continue

            if self._is_environment_roundtrip_reload(update_block, index, induction_reg):
                # A no-op reload of the value the previous instruction
                # just stored - not the update itself. Keep scanning
                # backward onto whatever wrote that value in the first
                # place (see docstring above).
                continue

            if self._is_unsafe_to_reorder(update_block, index, instruction.value, instruction.dest_reg):
                # Extracting this instruction into the header's update
                # slot moves it to run AFTER everything else still left
                # in `update_block` (the Printer renders `for`'s update
                # clause as executing once per iteration, following the
                # body - see class docstring's `for` shape). That's only
                # sound if nothing still left behind in this block
                # overwrites a register this instruction's own
                # right-hand side reads; otherwise the update ends up
                # reading a value some LATER statement already clobbered,
                # instead of the one actually live at this point in the
                # real bytecode. See `_is_unsafe_to_reorder`'s own
                # docstring - this produced a real, confirmed bug in
                # `loopBreakCrossesTryBoundaryTest`: the real increment
                # (`r2 = r0 + 1`) reads the OLD index out of r0, but a
                # later instruction in the very same block reloads r0
                # with `param1.length` for the next condition check -
                # extracting the increment into the header let that
                # reload run first every iteration, so the loop compared
                # the freshly-incremented counter against `length + 1`-
                # ish garbage instead of the real length, and exited (or
                # never entered) immediately. Bail out exactly the way
                # every other unrecoverable shape in this method does -
                # leave `loop.update` empty and the instruction in place
                # as an ordinary body statement, where its original
                # position keeps it correctly ordered relative to
                # whatever it shares the block with.
                return

            loop.update = AssignmentExpression(
                left=Identifier(name=f"r{instruction.dest_reg}"),
                operator=AssignmentOperator.ASSIGN,
                right=instruction.value,
            )

            update_block.instructions.remove(instruction)
            return

    @staticmethod
    def _is_unsafe_to_reorder(update_block: BasicBlock, index: int, value, dest_reg: int | None = None) -> bool:
        """True when some instruction AFTER `update_block.instructions[index]`
        (up to, but not including, the block's terminator) writes a
        register that `value` - the candidate update instruction's own
        right-hand side - reads.

        Only registers `value` actually reads are checked - a later
        write to some unrelated register is fine, since nothing about
        moving the update instruction changes when THAT write runs
        relative to anything that reads it. `dest_reg is None` (no
        assignment, can't clobber anything) and a terminator-carrier
        instruction (about to become the loop's own condition, not
        ordinary body content) are both skipped, matching how the rest
        of this method treats them.
        """
        read_registers = LoopConditionRegionPass._registers_read(value)

        for later in update_block.instructions[index + 1:]:
            if later.terminator is not None:
                continue

            if later.dest_reg is not None and later.dest_reg in read_registers:
                return True

            # The update also moves PAST every later reader of the register it
            # writes: `Inc r2, r2; Mov r7, r2` stores the incremented value,
            # and a header update that runs after the body's last statement
            # would store the old one (`decode`, 96/7575).
            if dest_reg is not None and later.value is not None and \
                    dest_reg in LoopConditionRegionPass._registers_read(later.value):
                return True

        return False

    @staticmethod
    def _registers_read(node) -> set[int]:
        """Collect every register number read by `node` (an `Expression`
        subtree). Generic `dataclasses.fields` walk, same technique
        `LoopInductionAliasPass._repoint_node` uses to traverse an
        arbitrary IR node without hardcoding each `Expression` subclass's
        own shape.
        """
        registers: set[int] = set()

        def visit(n) -> None:
            if isinstance(n, Identifier):
                if n.name.startswith("r") and n.name[1:].isdigit():
                    registers.add(int(n.name[1:]))
                return

            if not dataclasses.is_dataclass(n) or not isinstance(n, Node):
                return

            for field in dataclasses.fields(n):
                value = getattr(n, field.name)

                if isinstance(value, Node):
                    visit(value)
                elif isinstance(value, tuple):
                    for item in value:
                        if isinstance(item, Node):
                            visit(item)

        visit(node)
        return registers

    @staticmethod
    def _is_environment_roundtrip_reload(update_block: BasicBlock, index: int, reg: int) -> bool:
        """True when `update_block.instructions[index]` is `r{reg} = <loc>`
        and the instruction immediately before it is `<loc> = r{reg}` for
        that exact same location - i.e. a value gets stored out and then
        read straight back into the same register with nothing in
        between, a pure round trip with no observable effect. Only the
        immediately adjacent case is recognized; anything less direct
        (an intervening instruction, a different register, a different
        location) is left to the caller's existing fallback rather than
        guessed at.
        """
        if index == 0:
            return False

        reload = update_block.instructions[index]
        store = update_block.instructions[index - 1]

        if store.terminator is not None:
            return False

        if not isinstance(store.value, AssignmentExpression):
            return False

        stored_from = store.value.right

        if not isinstance(stored_from, Identifier) or stored_from.name != f"r{reg}":
            return False

        # Same location on both sides (what got stored is exactly what
        # gets read back) - compared structurally, since these `Expression`
        # nodes don't define `__eq__`.
        return repr(store.value.left) == repr(reload.value)

    def _extract_initializer(self, loop: LoopRegion) -> None:
        """Pull the induction register's initial value into loop.initializer.

        Requires:

        - Exactly one predecessor of the header lies outside the loop
          body (the natural fall-in edge). Multiple out-of-loop
          predecessors mean there's no single unambiguous place the
          initializer could live, so this bails out.
        - The induction register can be inferred from loop.condition
          (see `_infer_induction_register`).
        - That predecessor's most recent write to the induction
          register (scanning backward from the end of the block, i.e.,
          the actual value the register holds at loop entry) has a
          safely capturable type.

        The most-recent-write requirement matters: scanning further
        back past a disqualified write, looking for an earlier one
        that does qualify, is wrong regardless of how "safe" that
        earlier value looks in isolation - if the register was written
        again afterward (by anything: a call's return value, an
        unrelated reassignment) before the loop was entered, that
        earlier value is stale and was never the register's value at
        loop entry. This produced a real bug in
        `tryCatchInsideLoopTest`: the predecessor wrote the induction
        register with an unrelated string literal and then overwrote
        it with a console.log(...) call's return value right before
        falling into the loop; scanning past the unsafe most-recent
        write surfaced the stale string as the initializer, rendering
        `for (r3 = "...start"; ...)` for what is actually a numeric
        loop.

        The fix: decide at the most recent write - use it if its type
        is safe, otherwise leave loop.initializer as None (empty
        header slot, still correct) - and never look further back.

        The write also stays where it is when the block ends with the
        loop's entry guard and the path around the loop reads the
        register: in the header it would not run there (F-439).
        """
        header = loop.header_block

        covered = loop.body.covered_blocks

        outside_predecessors = [
            predecessor
            for predecessor in header.predecessors
            if predecessor not in covered
        ]

        if len(outside_predecessors) != 1:
            return

        predecessor = outside_predecessors[0]

        induction_reg = self._infer_induction_register(loop.condition, loop.update_block, loop.condition_block)

        if induction_reg is None:
            return

        for instruction in reversed(predecessor.instructions):
            if instruction.terminator is not None:
                continue

            if instruction.dest_reg != induction_reg:
                continue

            # This is the register's MOST RECENT write in this
            # predecessor, i.e., its actual value at loop entry.
            # Decide here and now - do not keep scanning further back
            # past it (see docstring above).
            if (
                    instruction.value is not None
                    and isinstance(instruction.value, _SAFE_INIT_VALUE_TYPES)
            ):
                if not is_dead_around(self.flow, predecessor.id, header.id, induction_reg):
                    # It stays in front of the guard, so it has to print even when the guard's test took its value in.
                    instruction.definition_used = False
                    instruction.definition_pinned = True
                    return

                loop.initializer = AssignmentExpression(
                    left=Identifier(name=f"r{induction_reg}"),
                    operator=AssignmentOperator.ASSIGN,
                    right=instruction.value,
                )

                predecessor.instructions.remove(instruction)
                self._substitute_in_guard(predecessor, f"r{induction_reg}", instruction.value)

            return

    def _substitute_in_guard(self, predecessor: BasicBlock, name: str, value: Expression) -> None:
        """The `if` that tests the register in the block the initializer was taken out of reads the value now.

        `Mov r2, param1; if (null !== r2) { for (r2 = param1; null !== r2; ...) }` (loop inversion): the copy moved
        into the `for` header and the guard in front of the loop kept reading `r2`, which nothing assigned before
        it (96/1957 `findFirstSuspended`).
        """
        guards = _IfRegionsOf(predecessor)
        guards.visit(self.graph.root)

        for region in guards.found:
            if region.condition is not None:
                region.condition = substitute_register(region.condition, name, value)

    def _infer_induction_register(
            self,
            condition: Expression | None,
            update_block: BasicBlock | None,
            condition_block: BasicBlock | None = None,
    ) -> int | None:
        """Identify the induction register via reaching definitions.

        When both the condition's left and right operands are
        registers, whichever one is redefined inside update_block
        (per address-ordered reg_definitions) is the induction
        register. Unlike the previous behavior, this does not depend
        on operand order (left vs. right).

        `condition_block`, when given, tightens this from "does
        SOME definition of this register number exist anywhere in
        update_block" (a register-NUMBER-level check) to "does the
        SPECIFIC value read at condition_block's own use site actually
        REACH here from a definition inside update_block" (a proper,
        block-position-aware reaching-definition check).

        The distinction matters whenever a candidate register number
        gets reused for multiple, unrelated logical values across the
        loop - `cfg.reg_definitions[reg]` lists every block that ever
        writes `reg` ANYWHERE in the function, with no notion of which
        one a given read actually observes. A register can then
        appear to be "defined in update_block" by pure coincidence -
        some entirely unrelated temporary reusing the same register
        number there - while the value the condition ACTUALLY reads
        comes from somewhere else entirely (often the real induction
        register's own per-iteration alias - see
        `LoopInductionAliasPass`'s own docstring on why that alias
        exists in the first place). This produced a real, confirmed
        bug in tryCatchInsideLoopTest/section_15085: `r3 < r2`'s `r3`
        happened to ALSO be redefined (for an unrelated purpose) in
        update_block, so the old register-number-only check picked it
        as "the" induction register - when the condition's `r3` is
        actually just that iteration's alias of the REAL induction
        register (`r8`), which never appears in the condition
        expression at all. `r3`'s own reaching value at loop entry
        then resolved to unrelated, unsafe content (a `console.log(...)`
        call's return value), so `_extract_initializer` correctly
        refused to guess - but only because it got the wrong register
        in the first place; `items[i]` also then had no way to ever
        read anything but the loop's very first iteration's value.
        """

        node = condition
        if isinstance(node, UnaryExpression) and node.operator == UnaryOperator.LOGICAL_NOT:
            node = node.operand

        if not isinstance(node, BinaryExpression):
            return None

        candidates = []
        for operand in (node.left, node.right):
            if (
                    isinstance(operand, Identifier)
                    and operand.name.startswith("r")
                    and operand.name[1:].isdigit()
            ):
                candidates.append(int(operand.name[1:]))

        if condition_block is not None:
            for reg in candidates:
                reaching_block = self._reaching_definition_block(reg, condition_block)
                if reaching_block is update_block:
                    return reg

            # Every candidate's OWN reaching definition was positively
            # resolved but NONE of them point to update_block - the
            # register-number-only check below would very likely
            # produce a wrong answer here too (the same coincidental-
            # reuse risk it's always exposed to), so this is exactly
            # the case worth refusing rather than falling through to
            # it. Still allow the fallback below for the case this
            # tighter check couldn't resolve at all (ambiguous/
            # multi-predecessor reaching definition - ordinary
            # separated-update forms most commonly hit this, and the
            # old heuristic remains the best available signal there).
            if any(
                    self._reaching_definition_block(reg, condition_block) is not None
                    for reg in candidates
            ):
                return candidates[0] if candidates else None

        for reg in candidates:
            definitions = self.cfg.reg_definitions.get(reg, [])
            if any(block is update_block for _, block, _ in definitions):
                return reg

        # If neither candidate is defined in update_block, fall back to
        # the old left-operand assumption - the update may live in a
        # separate block (separated-update form), which this simple
        # reaching-def check can't resolve.
        return candidates[0] if candidates else None

    def _reaching_definition_block(self, reg: int, before_block: BasicBlock) -> BasicBlock | None:
        """Find which BasicBlock holds the reaching definition of `reg`
        for a read occurring in `before_block` - mirrors
        `ForEachRegionPass._resolve_identifier`'s own backward-BFS
        technique (see that method for the fuller rationale of each
        step), but returns the DEFINING BLOCK's identity rather than
        the defined VALUE, since that's all `_infer_induction_register`
        needs to compare against `update_block`.

        Requires every explored path that finds a definition to agree
        on the SAME block - a genuine disagreement (the register is
        defined differently depending on how control reached
        `before_block`) means there's no single answer to give, so
        this returns None rather than picking one arbitrarily.
        """
        for instr in reversed(before_block.instructions):
            if instr.dest_reg == reg and instr.value is not None:
                return before_block

        visited = {before_block}
        queue = deque(before_block.predecessors)
        found_blocks = set()

        while queue:
            block = queue.popleft()

            if block in visited:
                continue
            visited.add(block)

            defines_here = any(
                instr.dest_reg == reg and instr.value is not None
                for instr in block.instructions
            )

            if defines_here:
                found_blocks.add(block)
                continue

            queue.extend(block.predecessors)

        if len(found_blocks) == 1:
            return next(iter(found_blocks))

        return None
