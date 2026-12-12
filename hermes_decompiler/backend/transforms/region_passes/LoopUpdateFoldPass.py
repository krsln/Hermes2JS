from __future__ import annotations

import dataclasses

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import LoopKind, LoopRegion, RegionVisitor
from hermes_decompiler.backend.transforms.shared import has_side_effects
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.expressions import AssignmentExpression, Identifier, MemberExpression
from hermes_decompiler.ir.statements import ContinueStatement
from ._base import RegionPass

logger = get_logger(__name__)


class LoopUpdateFoldPass(RegionPass, RegionVisitor):
    """Folds the body's last write into a `rN = rN.length` update.

    A `while (arr.length > 0)` that reuses one register is compiled as

        for (; r3 > 0; r3 = r3.length) { ...; r3 = r8._readRequests; }

    where the last statement of the body only feeds the update. With no
    `continue` (which would skip that statement and reach the update with
    another value), the two are one expression: `r3 = r8._readRequests.length`.
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self._try_fold(node)
        self.visit(node.body)

    def _try_fold(self, loop: LoopRegion) -> None:
        update = loop.update

        if loop.loop_kind != LoopKind.FOR or not isinstance(update, AssignmentExpression):
            return

        target, value = update.left, update.right

        if not (
                isinstance(target, Identifier)
                and isinstance(value, MemberExpression)
                and not value.computed
                and isinstance(value.prop, Identifier)
                and value.prop.name == "length"
                and isinstance(value.obj, Identifier)
                and value.obj.name == target.name
        ):
            return

        children = loop.body.children

        if not children or not isinstance(children[-1], BasicBlock):
            return

        if any(
                isinstance(getattr(instr, "statement", None), ContinueStatement)
                for block in loop.covered_blocks for instr in block.instructions
        ):
            return

        block = children[-1]
        body_instructions = [i for i in block.instructions if i.terminator is None]

        if not body_instructions:
            return

        last = body_instructions[-1]

        if (
                last.dest_reg is None
                or f"r{last.dest_reg}" != target.name
                or last.value is None
                or getattr(last, "statement", None) is not None
                or has_side_effects(last.value)
        ):
            return

        loop.update = dataclasses.replace(update, right=dataclasses.replace(value, obj=last.value))
        block.instructions.remove(last)

        logger.debug("loop update: folded the body's last write of %s into the for header", target.name)
