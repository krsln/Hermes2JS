from __future__ import annotations

from typing import Any

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import IfRegion, RegionVisitor, SequenceRegion
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.statements import ContinueStatement
from hermes_decompiler.ir.terminators import (
    TerminatorConditionalBranch,
    TerminatorJump,
    TerminatorReturn,
    TerminatorThrow,
)
from ._base import RegionPass

logger = get_logger(__name__)


class GuardExitRegionPass(RegionPass, RegionVisitor):
    """`if (c) return x;` whose exit block was laid out after the code it guards.

        if (a) {
            ...
            if (c) goto EXIT;          # taken: leave the function
        }                              # not taken: falls on to TAIL
        TAIL
        EXIT: return x;

    `IfStructurer` can only pull a branch target into the `if` when it sits
    inside the same sequence, so the guard stayed a raw `if (c) goto label`
    with `return x;` dangling after the tail. A target that only ends the
    function and is reached by this one branch can simply move into the `if`,
    provided the branch's fall-through really is the next thing that runs
    (checked against the tree, not the addresses).
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in list(node.children):
            if isinstance(child, BasicBlock):
                self._try_guard(node, child)

        for child in list(node.children):
            if not isinstance(child, BasicBlock):
                self.visit(child)

    def _try_guard(self, owner: SequenceRegion, block: BasicBlock) -> None:
        branch = block.terminator

        if isinstance(branch, TerminatorJump):
            self._try_jump_exit(owner, block, branch)
            return

        if not isinstance(branch, TerminatorConditionalBranch):
            return

        exit_block = next((b for b in block.successors if b.address == branch.target), None)
        others = [b for b in block.successors if b is not exit_block]

        if exit_block is not None and len(others) == 1 and exit_block.successors:
            self._try_region_exit(owner, block, branch, exit_block, others[0])
            return

        if (
                exit_block is None
                or len(others) != 1
                or exit_block.successors
                or not (
                exit_block.terminator is None or isinstance(exit_block.terminator, (TerminatorReturn, TerminatorThrow)))
                or list(exit_block.predecessors) != [block]
                or exit_block.address <= block.address
        ):
            return

        # The graph's owner map can lag behind earlier splices; trust the tree.
        exit_owner = self._holder(self.graph.root, exit_block)

        # A block no sequence holds (a bare `return undefined` an earlier pass took out of the tree, 98/8283
        # `_handleAnimatedStylesUpdate`) is still the guard's exit: it is the one way in, nothing prints it.
        orphan = exit_owner is None and exit_block not in self.graph.root.covered_blocks

        if exit_owner is None and not orphan:
            return

        # In the guard's own sequence the exit is pulled in only when something runs between the two: the
        # guarded code never falls into the exit (its one way in is this branch), so the code between ends
        # in exits of its own (98/12276 `validateType`: `if (!r) goto T; ...if/else that both exit...; T:`).
        if exit_owner is owner and not self._something_runs_between(owner, block, exit_block):
            return

        # Inside a loop the branch may be one of the loop's own exits. Walk the
        # CFG itself: the loop analysis predates the copies the duplication
        # passes make, and the loop regions may not be built yet.
        if self._on_a_cycle(block):
            return

        if not self._falls_on_to(owner, block, others[0]):
            return

        if not block.instructions or block.instructions[-1].terminator is not branch:
            return

        block.instructions.pop()
        block.terminator = None

        then_body = SequenceRegion()

        if orphan:
            self.graph.append(then_body, exit_block)
        else:
            exit_owner.children.remove(exit_block)
            exit_owner.invalidate_coverage()
            self.graph.transfer([exit_block], then_body)

        if_region = IfRegion()
        if_region.condition = branch.condition
        if_region.then_body = then_body
        if_region.else_body = None

        self.graph.insert_at(owner, owner.children.index(block) + 1, if_region)
        logger.debug("guard exit: block %d takes %d", block.id, exit_block.id)

    @staticmethod
    def _something_runs_between(owner: SequenceRegion, block: BasicBlock, exit_block: BasicBlock) -> bool:
        children = owner.children

        if block not in children or exit_block not in children:
            return False

        return children.index(exit_block) > children.index(block) + 1

    def _try_region_exit(self, owner, block: BasicBlock, branch, exit_block: BasicBlock, other: BasicBlock) -> None:
        """`if (c) goto X` where X starts code that only this branch enters and that ends the function.

        Several blocks (`found: { ...; return }`) laid out after the loop or `if`
        that holds the test: the whole tail moves into the `if`.
        """
        if exit_block.address <= block.address or exit_block not in [b for b in block.successors]:
            return

        exit_owner = self._holder(self.graph.root, exit_block)

        if exit_owner is None or exit_owner is owner or exit_block not in exit_owner.children:
            return

        tail = exit_owner.children[exit_owner.children.index(exit_block):]
        covered: set[Any] = set()

        # The function's own last `return` (another path enters it: the natural exit of a loop) is not part of
        # the tail the branch takes (98/5429 `findInitialRoute`).
        if (
                len(tail) > 1
                and isinstance(tail[-1], BasicBlock)
                and isinstance(tail[-1].terminator, TerminatorReturn)
                and tail[-1].predecessors
                and block not in tail[-1].predecessors
                and not any(
            pred in item.covered_blocks if not isinstance(item, BasicBlock) else pred is item
            for pred in tail[-1].predecessors
            for item in tail[:-1]
        )
        ):
            tail = tail[:-1]

        for item in tail:
            covered.update(
                b for b in ([item] if isinstance(item, BasicBlock) else item.covered_blocks) if b.address >= 0)

        # One way in (this branch), nothing leaves the tail except by ending the function.
        for member in covered:
            if any(pred is not block and pred not in covered for pred in member.predecessors):
                return
            if any(succ not in covered for succ in member.successors):
                return

        if not any(not member.successors for member in covered):
            return

        # The branch's other edge must be the next thing that runs (inside this loop
        # body or `if` arm), as in the one-block case.
        if not self._falls_on_in(owner, block, other):
            return

        if not block.instructions or block.instructions[-1].terminator is not branch:
            return

        block.instructions.pop()
        block.terminator = None

        for item in tail:
            exit_owner.children.remove(item)
        exit_owner.invalidate_coverage()

        then_body = SequenceRegion()
        self.graph.transfer(list(tail), then_body)

        if_region = IfRegion()
        assert isinstance(branch, TerminatorConditionalBranch)
        if_region.condition = branch.condition
        if_region.then_body = then_body
        if_region.else_body = None

        self.graph.insert_at(owner, owner.children.index(block) + 1, if_region)
        logger.debug("guard exit region: block %d takes %d items", block.id, len(tail))

    def _falls_on_in(self, owner, block: BasicBlock, follower: BasicBlock) -> bool:
        """Like `_falls_on_to`, and a loop body's end continues into the loop itself."""
        if self._falls_on_to(owner, block, follower):
            return True

        index = owner.children.index(block)

        if index + 1 < len(owner.children):
            return False

        parent = owner.parent

        if type(parent).__name__ == "LoopRegion" and follower in getattr(parent, "covered_blocks", ()):
            return True

        return self._ends_the_loop_body(owner, follower)

    def _ends_the_loop_body(self, owner: SequenceRegion, follower: BasicBlock) -> bool:
        """`block` is the last thing of its arm, the arm the last thing of the `if`s up to a loop body's end,
        and `follower` only jumps back to that loop (the `continue` block the other arm of an `if` printed:
        98/5429 `findInitialRoute`, `if (found) goto TAIL` at the end of a `for-of` body)."""
        # Only a jump back: a bare `continue`, or what an earlier pass left of one.
        if len(follower.successors) != 1 or len(follower.instructions) > 1 or any(
                i.terminator is None and not isinstance(i.statement, ContinueStatement)
                for i in follower.instructions
        ):
            return False

        sequence = owner

        while True:
            parent = sequence.parent

            if type(parent).__name__ == "LoopRegion":
                header = getattr(parent, "header_block", None)
                target = getattr(parent, "continue_target", None) or header

                return target is not None and follower.successors[0] is target

            if not isinstance(parent, IfRegion):
                return False

            holder = parent.parent

            if (
                    not isinstance(holder, SequenceRegion)
                    or not holder.children
                    or holder.children[-1] is not parent
            ):
                return False

            sequence = holder

    def _try_jump_exit(self, owner: SequenceRegion, block: BasicBlock, jump) -> None:
        """`goto EXIT` as the last thing of an arm, EXIT only ending the function.

        An exit block that nothing else enters can stand where its one jump is.
        """
        exit_block = next((b for b in block.successors if b.address == jump.target), None)

        if (
                exit_block is None
                or len(block.successors) != 1
                or exit_block.successors
                or not (
                exit_block.terminator is None or isinstance(exit_block.terminator, (TerminatorReturn, TerminatorThrow)))
                or list(exit_block.predecessors) != [block]
                or exit_block.address <= block.address
                or owner.children[-1] is not block
                or not block.instructions
                or block.instructions[-1].terminator is not jump
        ):
            return

        exit_owner = self._holder(self.graph.root, exit_block)

        if exit_owner is owner:
            return

        block.instructions.pop()
        block.terminator = None

        # Not in the tree at all: an earlier pass took a lone `return` out of it
        # (a trailing one), leaving this jump pointing at nothing.
        if exit_owner is not None:
            exit_owner.children.remove(exit_block)
            exit_owner.invalidate_coverage()

        self.graph.insert_at(owner, owner.children.index(block) + 1, exit_block)
        logger.debug("jump exit: block %d takes %d", block.id, exit_block.id)

    @staticmethod
    def _on_a_cycle(block: BasicBlock) -> bool:
        seen: set = set()
        stack = list(block.successors)

        while stack:
            current = stack.pop()

            if current is block:
                return True

            if current in seen:
                continue

            seen.add(current)
            stack.extend(current.successors)

        return False

    def _holder(self, region, block: BasicBlock) -> Any:
        """The sequence that directly holds `block`, found by walking the tree."""
        if isinstance(region, SequenceRegion):
            if any(child is block for child in region.children):
                return region

            for child in region.children:
                if not isinstance(child, BasicBlock):
                    found = self._holder(child, block)

                    if found is not None:
                        return found

            return None

        for child in self._sub_regions(region):
            found = self._holder(child, block)

            if found is not None:
                return found

        return None

    @staticmethod
    def _sub_regions(region) -> Any:
        parts = []

        for name in ("then_body", "else_body", "body", "try_body", "default_body"):
            part = getattr(region, name, None)

            if part is not None:
                parts.append(part)

        for name in ("catch", "finally_"):
            part = getattr(region, name, None)

            if part is not None and getattr(part, "body", None) is not None:
                parts.append(part.body)

        parts.extend(case.body for case in getattr(region, "cases", ()) if case.body is not None)

        return [p for p in parts if not isinstance(p, BasicBlock)]

    def _falls_on_to(self, owner: SequenceRegion, block: BasicBlock, follower: BasicBlock) -> bool:
        """True if the next thing to run after `block` finishes is `follower`."""
        sequence: SequenceRegion = owner
        item: Any = block

        while True:
            index = sequence.children.index(item)

            if index + 1 < len(sequence.children):
                nxt = sequence.children[index + 1]

                if isinstance(nxt, BasicBlock):
                    return nxt is follower

                covered = [b for b in nxt.covered_blocks if b.address >= 0]

                if follower in covered:
                    return follower is min(covered, key=lambda b: b.address)

                # An `if` swallowed its test block into the condition: that block is in no region, sits
                # right before the `if`'s own blocks and branches into them (96/5301).
                return (
                        isinstance(nxt, IfRegion)
                        and bool(covered)
                        and follower not in self.graph.root.covered_blocks
                        and follower.address < min(b.address for b in covered)
                        and any(x in covered for x in follower.successors)
                )

            parent = sequence.parent

            if not isinstance(parent, IfRegion):
                return False

            holder = parent.parent

            if not isinstance(holder, SequenceRegion) or parent not in holder.children:
                return False

            item, sequence = parent, holder
