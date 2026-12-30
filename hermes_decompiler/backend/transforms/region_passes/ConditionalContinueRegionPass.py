from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import IfRegion, LoopRegion, RegionVisitor, SequenceRegion
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.statements import BreakStatement, ContinueStatement
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch, TerminatorJump
from hermes_decompiler.backend.transforms.shared._negation import negate_condition
from ._base import RegionPass
from .LoopContinueRegionPass import body_statements, repeated_copies

logger = get_logger(__name__)


class ConditionalContinueRegionPass(RegionPass, RegionVisitor):
    """`if (c) continue;` compiled as a conditional branch back to the loop.

        header:  ...
                 JEqual   body_end_test -> header      # taken: next iteration
                 <rest of the body>
                 Jmp -> header

    `IfStructurer` leaves every backward branch alone (it may be the loop's own
    guard) and `LoopContinueRegionPass` only knows unconditional jumps, so such
    a branch survived as a raw `if (c) goto label`. The loop's own guard is
    consumed by `LoopConditionRegionPass`, so a conditional branch still left in
    the body whose target is the loop's continue target is a `continue` taken
    when the condition holds, with the rest of the body as its fall-through.

    Only the loop's own blocks (not a nested loop's: that would need a label).
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self._convert_loop(node)
        self.visit(node.body)

    def _convert_loop(self, loop: LoopRegion) -> None:
        target = loop.continue_target

        # A loop with no test of its own and no update (`while (true) { ... }` over a `for-in`'s
        # `GetNextPName`): the next iteration starts at the header (98/2493 `recomputePluginOrdering`).
        if target is None and loop.condition is None and loop.update_block is None:
            target = loop.header_block

        if target is None:
            return

        # A second latch: an empty block that only falls into the continue
        # target (`cloneObjectProperties`: `if (k !== K || o.k === undefined)
        # {...} else continue;` jumps to its own copy of the back edge), or a block that is
        # nothing but the jump back (98/4271 `render`: `JmpLong` to the header, a second copy
        # next to the normal latch).
        targets = {target.address} | {
            b.address
            for b in self.cfg.blocks
            if list(b.successors) == [target] and self._is_a_bare_back_edge(b)
        }

        for block in list(loop.body.covered_blocks):
            branch = block.terminator

            if (
                    not isinstance(branch, TerminatorConditionalBranch)
                    or branch.target not in targets
                    or block is loop.condition_block
                    or block is loop.update_block
                    or block is loop.header_block and loop.condition is not None
                    or not self._owned_directly_by(loop, block)
            ):
                continue

            self._convert(block, branch, loop)

    @staticmethod
    def _statements_of_latch(loop: LoopRegion) -> list:
        target = loop.continue_target
        children: list = getattr(loop.body, "children", None) or []

        return body_statements(target) if children and children[-1] is target else []

    @staticmethod
    def _is_a_bare_back_edge(block: BasicBlock) -> bool:
        if not block.instructions:
            return block.terminator is None

        return (
                len(block.instructions) == 1
                and block.instructions[0].statement is None
                and isinstance(block.instructions[0].terminator, TerminatorJump)
        )

    def _owned_directly_by(self, loop: LoopRegion, block: BasicBlock) -> bool:
        region = self.graph.owner(block)

        while region is not None and region is not loop:
            if isinstance(region, LoopRegion):
                return False

            region = getattr(region, "parent", None)

        return region is loop

    def _convert(self, block: BasicBlock, branch: TerminatorConditionalBranch, loop: LoopRegion) -> None:
        from hermes_decompiler.frontend.opcode import OpcodeEntry, OpcodeResult

        if not block.instructions or block.instructions[-1].terminator is not branch:
            return

        owner = self.graph.owner(block)

        # A latch that prints statements in the body runs them on this way too (F-443).
        copies = repeated_copies(self._statements_of_latch(loop))

        if copies is None:
            return

        block.instructions.pop()
        block.terminator = None

        new_id = self.cfg.allocate_block_id()
        marker = BasicBlock(new_id, address=-1)
        entry = OpcodeEntry(bytecode="<synthetic>: ContinueStatement", hex_address="")
        marker.instructions.extend(copies)
        marker.instructions.append(OpcodeResult(entry, statement=ContinueStatement(label=None)))
        self.cfg.blocks.append(marker)

        then_body = SequenceRegion()
        self.graph.transfer([marker], then_body)

        if_region = IfRegion()
        if_region.condition = branch.condition
        if_region.then_body = then_body
        if_region.else_body = None

        assert owner is not None
        self.graph.insert_at(owner, owner.children.index(block) + 1, if_region)
        self._break_after_last_test(loop, owner, block, branch, if_region)
        self._rejoin_else_arm(owner, block)

        logger.debug("conditional continue: block %d", block.id)

    def _break_after_last_test(self, loop, owner, block, branch, if_region) -> None:
        """`if (c) continue;` that ends the loop body, whose fall-through leaves the loop.

        A body that falls off its end starts the next iteration, so when the test is the last thing in the body
        and the block it falls into is outside the loop, that path needs its own `break`; without it the code of
        the found path reads as the loop's exit for both ways out (98/2404 `getEventTypePropName`: `if (r11 ==
        null) continue;` then the match's code after the loop).
        """
        if owner is not loop.body or owner.children[-1] is not if_region:
            return

        inside = loop.body.covered_blocks
        fall_through = [s for s in block.successors if s.address != branch.target]

        if len(fall_through) != 1 or fall_through[0] in inside or fall_through[0] is loop.header_block:
            return

        from hermes_decompiler.frontend.opcode import OpcodeEntry, OpcodeResult

        exit_path = fall_through[0]
        after = getattr(loop, "parent", None)
        position = -1

        if isinstance(after, SequenceRegion) and loop in after.children:
            position = after.children.index(loop) + 1

        # The block the test falls into is reached only from here and sits right behind the loop: it is the
        # found path, which the done path skips, so it moves into the body ahead of the `break`.
        if (
                isinstance(after, SequenceRegion)
                and 0 < position < len(after.children)
                and after.children[position] is exit_path
                and isinstance(exit_path, BasicBlock)
                and list(exit_path.predecessors) == [block]
                and exit_path.terminator is None
        ):
            self.graph.detach(exit_path)
            self.graph.insert_at(owner, owner.children.index(if_region) + 1, exit_path)

        marker = BasicBlock(self.cfg.allocate_block_id(), address=-1)
        entry = OpcodeEntry(bytecode="<synthetic>: BreakStatement", hex_address="")
        marker.instructions.append(OpcodeResult(entry, statement=BreakStatement(label=None)))
        self.cfg.blocks.append(marker)
        self.graph.insert_at(owner, len(owner.children), marker)
        logger.debug("conditional continue: break after the last test, block %d", block.id)

    def _rejoin_else_arm(self, owner: SequenceRegion, block: BasicBlock) -> None:
        """`if (c) { T } else { F; if (d) continue; }` where F also falls into T.

        `IfStructurer` gave T and F to the two arms because F's own branch was
        still unresolved, losing F's fall-through edge into T. Once that branch
        is a `continue` the shape is `if (!c) { F; if (d) continue; } T`.
        """
        parent = getattr(owner, "parent", None)

        if (
                not isinstance(parent, IfRegion)
                or parent.else_body is not owner
                or not isinstance(parent.then_body, SequenceRegion)
                or not parent.then_body.children
        ):
            return

        entry = parent.then_body.children[0]

        if not isinstance(entry, BasicBlock) or entry not in block.successors:
            return

        inside = owner.covered_blocks
        then_blocks = parent.then_body.covered_blocks

        if any(
                pred not in inside and pred in then_blocks
                for pred in entry.predecessors
        ):
            return

        # the continue is the last thing the arm does, so the fall-through
        # edge is the only way out of it.
        last = owner.children[-1]

        if not isinstance(last, IfRegion) or last.else_body is not None:
            return

        sequence = getattr(parent, "parent", None)

        if not isinstance(sequence, SequenceRegion) or parent not in sequence.children:
            return

        then_body = parent.then_body
        assert parent.condition is not None
        parent.condition = negate_condition(parent.condition)
        parent.then_body = owner
        parent.else_body = None
        owner.parent = parent
        then_body.parent = sequence
        sequence.children.insert(sequence.children.index(parent) + 1, then_body)
        sequence.invalidate_coverage()
        logger.debug("conditional continue: rejoined fall-through into block %d", entry.id)
