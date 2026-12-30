from __future__ import annotations

from typing import Any

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import RegionVisitor, LoopRegion
from hermes_decompiler.backend.transforms.cfg_passes._instruction_clone import clone_instruction
from hermes_decompiler.backend.regions.LoopKind import LoopKind
from hermes_decompiler.ir.expressions import Identifier, Literal
from hermes_decompiler.ir.statements import ContinueStatement
from hermes_decompiler.backend.transforms.shared import has_side_effects
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch, TerminatorJump
from ._base import RegionPass


def body_statements(block: BasicBlock) -> list:
    """What a latch block still prints in the body after the loop took its update and test."""
    return [
        instr for instr in block.instructions
        if instr.terminator is None and not instr.definition_used
        and (instr.statement is not None or instr.dest_reg is not None)
    ]


def repeated_copies(statements: list) -> list | None:
    """The statements once more, for a `continue` that would skip them; `None` unless all are register copies."""
    if not all(i.statement is None and isinstance(i.value, (Identifier, Literal)) for i in statements):
        return None

    return [clone_instruction(i, terminator=None, statement=False) for i in statements]


class LoopContinueRegionPass(RegionPass, RegionVisitor):
    """Converts residual unconditional jumps into `continue`.

    A jump is considered a genuine unlabelled `continue` only when:

        1. It is inside the current loop.
        2. It is an unconditional TerminatorJump.
        3. Its target is the semantic `continue` target selected by
           LoopConditionRegionPass.
        4. It is not the loop's ordinary sequential completion edge.

    This distinction is important for `for` loops.

    Example:

        if (i === 3) {
            continue;
        }

        console.log(i);

    Hermes may compile both paths to the same update block:

        conditional continue path ──┐
                                    │
        normal body completion ────┤──> update
                                    │
                                    v
                                  update
                                    |
                                  guard

    Therefore, `target == update` alone is NOT enough to identify a
    `continue`.

    The pass intentionally remains conservative. A jump whose structural
    role cannot be established is left untouched rather than being
    incorrectly rendered as `continue`.
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self._try_recognize_continues(node)
        self.visit(node.body)

    # ------------------------------------------------------------------
    # Main recognition
    # ------------------------------------------------------------------

    def _try_recognize_continues(self, loop: LoopRegion) -> None:
        target = loop.continue_target

        if target is None:
            self._drop_jumps_into_the_latch_statements(loop)

            return

        covered = loop.body.covered_blocks

        for block in list(covered):
            if block is loop.header_block:
                continue

            terminator = block.terminator

            if not isinstance(terminator, TerminatorJump):
                continue

            if terminator.target != target.address:
                continue

            if not self._is_continue_edge(loop, block, target):
                continue

            # The block the jump goes to prints statements in the body ahead of the update: `continue` would skip
            # them. From the tail of an arm it is the fall-through into them (F-418).
            if self._prints_in_body(loop, target):
                if self._is_tail_of_body(block, loop, target):
                    self._drop_jump(block, terminator)
                    continue

                # Elsewhere the way of the jump runs those statements too: register copies are printed again in
                # front of `continue`; anything else has no `continue` to stand for it and stays a jump (F-443).
                copies = repeated_copies(body_statements(target))

                if copies is None:
                    continue

                block.instructions[-1:-1] = copies

            self._convert(block, terminator)

    def _drop_jumps_into_the_latch_statements(self, loop: LoopRegion) -> None:
        """A `do-while` whose latch prints statements ahead of the `while` test has no `continue` target.

        A jump to that latch from the tail of an `if` arm, with nothing after the `if`s up to the end of the body,
        is the fall-through into those statements (a conditional one too, when its test has no effect): it is dropped (98/10170, 96/12323). Elsewhere it stays a `goto`.
        """
        latch = loop.condition_block

        if loop.loop_kind is not LoopKind.DO_WHILE or latch is None:
            return

        for block in list(loop.body.covered_blocks):
            terminator = block.terminator

            if (
                    block is latch
                    or not isinstance(terminator, (TerminatorJump, TerminatorConditionalBranch))
                    or terminator.target != latch.address
                    or isinstance(terminator, TerminatorConditionalBranch) and has_side_effects(terminator.condition)
                    or not block.instructions
                    or block.instructions[-1].terminator is not terminator
                    or not self._is_tail_of_body(block, loop, latch)
            ):
                continue

            self._drop_jump(block, terminator)

    @staticmethod
    def _drop_jump(block: BasicBlock, terminator) -> None:
        if block.instructions and block.instructions[-1].terminator is terminator:
            block.instructions.pop()
            block.terminator = None

    def _prints_in_body(self, loop: LoopRegion, block: BasicBlock) -> bool:
        """Is `block` the last item of the body, with statements of its own left after the loop took its update and
        test?"""
        children: list = getattr(loop.body, "children", None) or []

        return bool(children) and children[-1] is block and bool(body_statements(block))

    def _is_tail_of_body(self, block: BasicBlock, loop: LoopRegion, latch: BasicBlock) -> bool:
        """Is `block` the last thing run in its arm, and every `if` and `try` block holding it the last item of the
        body (bar the latch, which the body ends with)?"""
        node: Any = block
        region = self.graph.owner(block)

        while region is not None:
            if region is loop:
                return False

            if region.__class__.__name__ == "TryRegion":
                # From the end of the `try` block control leaves the `try` (running its `finally`); a handler's end
                # is left alone.
                if node is not getattr(region, "try_body"):
                    return False
            elif region.__class__.__name__ not in ("SequenceRegion", "IfRegion"):
                return False

            children = getattr(region, "children", None)

            if children is not None:
                rest = children[:-1] if region is loop.body and children and children[-1] is latch else children

                if not rest or rest[-1] is not node:
                    return False

            if region is loop.body:
                return True

            node, region = region, getattr(region, "parent", None)  # noqa

        return False

    # ------------------------------------------------------------------
    # Structural validation
    # ------------------------------------------------------------------

    def _is_continue_edge(
            self,
            loop: LoopRegion,
            block: BasicBlock,
            target: BasicBlock,
    ) -> bool:
        """Determine whether `block` -> `target` is a semantic `continue` edge.

        Deliberately distinguishes::

            branch-arm -> update           = continue
            final-body-block -> update     = ordinary loop completion

        The distinction is made from the region tree rather than from
        the target address alone.
        """

        # --------------------------------------------------------------
        # A direct jump from the loop's condition/update block is never
        # a source-level continue.
        # --------------------------------------------------------------

        if block is loop.condition_block:
            return False

        if block is loop.update_block:
            return False

        # --------------------------------------------------------------
        # If the block is owned directly by an IfRegion, a jump from that
        # branch to the loop's continue target is the canonical residual
        # continue shape.
        # --------------------------------------------------------------

        if self._is_inside_if_branch(block, loop):
            return True

        # --------------------------------------------------------------
        # A block may be the final block of a nested SequenceRegion.
        # Walk upward and determine whether it is part of a conditional
        # branch that bypasses the remainder of the current loop body.
        # --------------------------------------------------------------

        if self._has_conditional_ancestor(block, loop):
            return True

        # --------------------------------------------------------------
        # Do NOT turn the ordinary final-body jump into `continue`.
        # --------------------------------------------------------------

        return False

    # ------------------------------------------------------------------
    # Region ownership helpers
    # ------------------------------------------------------------------

    def _is_inside_if_branch(
            self,
            block: BasicBlock,
            loop: LoopRegion,
    ) -> bool:
        """Return True if `block` belongs to an IfRegion contained by this loop.

        Intentionally stops at the current LoopRegion so an enclosing
        loop's IfRegion cannot accidentally cause a local `continue`.
        """

        region = self.graph.owner(block)

        while region is not None and region is not loop:
            if region.__class__.__name__ == "IfRegion":
                return True

            region = getattr(region, "parent", None)

        return False

    def _has_conditional_ancestor(
            self,
            block: BasicBlock,
            loop: LoopRegion,
    ) -> bool:
        """Return True if block is nested below an IfRegion before reaching loop."""

        region = self.graph.owner(block)

        while region is not None:
            if region is loop:
                return False

            if region.__class__.__name__ == "IfRegion":
                return True

            region = getattr(region, "parent", None)

        return False

    # ------------------------------------------------------------------
    # Conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _convert(
            block: BasicBlock,
            terminator: TerminatorJump,
    ) -> None:
        if not block.instructions:
            return

        last = block.instructions[-1]

        if last.terminator is not terminator:
            # Preserve the invariant: only mutate the instruction that
            # actually owns the CFG terminator.
            return

        last.terminator = None
        last.value = None
        last.statement = ContinueStatement(label=None)

        block.terminator = None
