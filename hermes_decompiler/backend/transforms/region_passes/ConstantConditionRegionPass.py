from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import IfRegion, Region, RegionVisitor, SequenceRegion
from hermes_decompiler.backend.transforms.region_passes._base import RegionPass
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import UnaryOperator
from hermes_decompiler.ir.expressions import (
    BooleanLiteral, NullLiteral, NumericLiteral, StringLiteral, UnaryExpression, UndefinedLiteral,
)

logger = get_logger(__name__)


def _truth(condition) -> bool | None:
    """The truth value of a literal condition (`0`, `!0`, `null`, `""`, `true`), `None` for anything else."""
    if isinstance(condition, UnaryExpression) and condition.operator == UnaryOperator.LOGICAL_NOT:
        inner = _truth(condition.operand)

        return None if inner is None else not inner

    if isinstance(condition, (NullLiteral, UndefinedLiteral)):
        return False

    if isinstance(condition, (BooleanLiteral, NumericLiteral, StringLiteral)):
        value = condition.value

        # `NaN` is falsy too, and `value != value` is the only test that finds it.
        return bool(value) and value == value

    return None


class ConstantConditionRegionPass(RegionPass, RegionVisitor):
    """`if (0) { A } else { B }` becomes `B`; `if (!0) { A } else { B }` becomes `A`; a dead `if (0) { A }` goes.

    A constant edge that was threaded leaves the loop-state flags of a state machine behind as an `if` over a
    literal (98/3523 `parseURL`: `if (0) { r109 = r74.port; switch ... }`). The dead arm never runs, so printing
    it only hides the code that does.

    An arm is only dropped when nothing outside it can jump into it: every predecessor of every block of the arm
    is one of its own blocks or the block the `if` replaced. Anything else (a `goto`, a labeled exit, a tail
    copy) still names a block of the arm, and the arm stays.

    Runs after `EmptyIfArmRegionPass` (which would otherwise see the arm as code) and before the passes that
    only rename.
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in list(node.children):
            if not isinstance(child, BasicBlock):
                self.visit(child)

        index = 0

        while index < len(node.children):
            child = node.children[index]

            if isinstance(child, IfRegion) and self._fold(node, index, child):
                continue

            index += 1

    def visit_IfRegion(self, node: IfRegion) -> None:
        for body in (node.then_body, node.else_body):
            if body is not None:
                self.visit(body)

    def _fold(self, parent: SequenceRegion, index: int, region: IfRegion) -> bool:
        truth = _truth(region.condition)

        if truth is None:
            return False

        dead, live = (region.else_body, region.then_body) if truth else (region.then_body, region.else_body)

        if dead is not None and not self._closed(dead, region):
            return False

        survivors = list(live.children) if live is not None else []

        for child in survivors:
            if isinstance(child, Region):
                child.parent = parent

        parent.children[index:index + 1] = survivors
        parent.invalidate_coverage()
        logger.debug("constant `if` folded (%s)", "taken" if truth else "dead")

        return True

    @staticmethod
    def _closed(body, region: IfRegion) -> bool:
        """Can nothing but the arm itself (and the `if`'s own test block) enter the blocks of `body`?"""
        blocks = set(body.covered_blocks)

        for block in blocks:
            for predecessor in block.predecessors:
                if predecessor not in blocks and predecessor is not region.source_block:
                    return False

        return True
