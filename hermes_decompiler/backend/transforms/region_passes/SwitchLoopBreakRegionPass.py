from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import LoopRegion, RegionVisitor, SwitchRegion
from hermes_decompiler.ir.expressions import Identifier
from hermes_decompiler.ir.statements import BreakStatement
from ._base import RegionPass


class SwitchLoopBreakRegionPass(RegionPass, RegionVisitor):
    """Names the loop in a `break` that leaves it from inside a `switch`.

    Every unlabelled `break` in the region tree is a loop exit (the `break` that ends a `case` is written by the
    printer). An `if (...)` chain on one value prints as a `switch`, and there the bare word only leaves the
    `switch`: the loop went on (F-453). Such a `break` gets the label of its loop.
    """

    def run(self) -> None:
        # innermost last: the loop, and how many `switch`es lie between it and the node being walked
        self._loops: list[tuple[LoopRegion, int]] = []
        self.visit(self.graph.root)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self._loops.append((node, 0))
        super().visit_LoopRegion(node)
        self._loops.pop()

    def visit_SwitchRegion(self, node: SwitchRegion) -> None:
        if not self._loops:
            super().visit_SwitchRegion(node)
            return

        loop, depth = self._loops[-1]
        self._loops[-1] = (loop, depth + 1)
        super().visit_SwitchRegion(node)
        self._loops[-1] = (loop, depth)

    def generic_visit(self, node) -> None:
        if not isinstance(node, BasicBlock) or not self._loops or not self._loops[-1][1]:
            return

        loop = self._loops[-1][0]

        for instr in node.instructions:
            if not isinstance(instr.statement, BreakStatement) or instr.statement.label is not None:
                continue

            if loop.label is None:
                if loop.header_block is None:
                    continue

                loop.label = f"loop_{loop.header_block.id}"

            instr.statement = BreakStatement(label=Identifier(name=str(loop.label)))
