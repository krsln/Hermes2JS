from __future__ import annotations

import dataclasses
from typing import Any

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import LoopKind, LoopRegion, RegionVisitor, SequenceRegion, SwitchRegion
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
                for block in self._printed_blocks(loop.body) for instr in block.instructions
        ):
            return

        block = children[-1]
        body_instructions = [i for i in block.instructions if i.terminator is None]

        if not body_instructions:
            return

        # Register copies after the write (`r6 = r27; ...`, the loop-carried Movs) neither read the target nor
        # write what the value reads, so the write can move past them to the update.
        index = len(body_instructions) - 1

        while index > 0 and self._is_inert_copy(body_instructions[index], target.name):
            index -= 1

        last = body_instructions[index]
        trailing = body_instructions[index + 1:]

        if (
                last.dest_reg is None
                or f"r{last.dest_reg}" != target.name
                or last.value is None
                or getattr(last, "statement", None) is not None
                or has_side_effects(last.value)
        ):
            return

        read_names = {n.name for n in last.value.walk() if isinstance(n, Identifier)}

        if any(f"r{i.dest_reg}" in read_names for i in trailing):
            return

        loop.update = dataclasses.replace(update, right=dataclasses.replace(value, obj=last.value))
        block.instructions.remove(last)

        logger.debug("loop update: folded the body's last write of %s into the for header", target.name)

    def _printed_blocks(self, region: Any, found: set | None = None) -> set:
        """The blocks reachable through the region tree below `region`. `covered_blocks` is a cache that can still
        name a block whose region was dissolved (a `continue` whose `if` was dropped as a fall-through, 96/10224)."""
        found = set() if found is None else found

        if isinstance(region, BasicBlock):
            found.add(region)
        elif isinstance(region, SwitchRegion):
            for case in region.cases:
                self._printed_blocks(case.body, found)

            if region.default_body is not None:
                self._printed_blocks(region.default_body, found)
        elif isinstance(region, SequenceRegion):
            for child in region.children:
                self._printed_blocks(child, found)
        else:
            for name in ("body", "then_body", "else_body", "try_body", "catch", "finally_"):
                part: Any = getattr(region, name, None)

                if part is not None:
                    self._printed_blocks(part, found)

        return found

    @staticmethod
    def _is_inert_copy(instr, target_name: str) -> bool:
        """`rK = rJ;` that touches neither the loop's target register nor a statement."""
        value = instr.value

        return (
                instr.dest_reg is not None
                and getattr(instr, "statement", None) is None
                and isinstance(value, Identifier)
                and value.name != target_name
                and f"r{instr.dest_reg}" != target_name
        )
