from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import IfRegion, RegionVisitor, SequenceRegion
from hermes_decompiler.backend.transforms.region_passes._base import RegionPass
from hermes_decompiler.backend.transforms.region_passes.EmptyIfArmRegionPass import EmptyIfArmRegionPass
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import LogicalOperator
from hermes_decompiler.ir.expressions import BinaryExpression

logger = get_logger(__name__)


class NestedIfMergeRegionPass(RegionPass, RegionVisitor):
    """`if (A) { if (B) { X } }` becomes `if (A && B) { X }`.

    Only when neither `if` has an `else` and the outer arm holds nothing but the inner `if` (blocks that print
    nothing do not count): `B` then runs exactly when it ran before, after `A` and before `X`. It is the shape
    `if (A) { } else if (B) { X }` takes once the empty arm is gone (F-145, 96/12514, 96/5101).

    Cosmetic only; runs after `EmptyIfArmRegionPass`, which is what leaves the single inner `if` behind.
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in list(node.children):
            if not isinstance(child, BasicBlock):
                self.visit(child)

    def visit_IfRegion(self, node: IfRegion) -> None:
        # Merge from the inside out, then try again on this region: `if (A) { if (B) { if (C) { X } } }`.
        for body in (node.then_body, node.else_body):
            if body is not None:
                self.visit(body)

        while self._merge(node):
            pass

    @staticmethod
    def _and(left, right) -> BinaryExpression:
        """`left && right`, with a right-hand `a && b` spliced in as `(left && a) && b` (the same value, no parentheses)."""
        if isinstance(right, BinaryExpression) and right.operator == LogicalOperator.AND:
            return BinaryExpression(
                left=NestedIfMergeRegionPass._and(left, right.left), operator=LogicalOperator.AND, right=right.right
            )

        return BinaryExpression(left=left, operator=LogicalOperator.AND, right=right)

    @staticmethod
    def _merge(outer: IfRegion) -> bool:
        if outer.else_body is not None or outer.condition is None:
            return False

        inner = None

        for child in outer.then_body.children:
            if isinstance(child, IfRegion) and inner is None:
                inner = child
            elif isinstance(child, BasicBlock) and not EmptyIfArmRegionPass._prints(child):
                continue
            else:
                return False

        if inner is None or inner.else_body is not None or inner.condition is None:
            return False

        outer.condition = NestedIfMergeRegionPass._and(outer.condition, inner.condition)
        outer.then_body = inner.then_body
        outer.invalidate_coverage()
        logger.debug("nested if merged into the outer condition")

        return True
