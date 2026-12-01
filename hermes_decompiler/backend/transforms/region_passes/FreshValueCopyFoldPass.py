from __future__ import annotations

from hermes_decompiler.ir.expressions import Identifier
from .DeadMovEliminationPass import DeadMovEliminationPass, _LoopConditionRegisterCollector


class FreshValueCopyFoldPass(DeadMovEliminationPass):
    """`rA = E; rB = rA;` with `rA` dead afterwards becomes `rB = E;`.

    Hermes builds an object or array (or calls a function) into a temporary and copies it into the register the
    source variable lives in (`r2 = { "default": r7 }; r3 = r2;`, 3950 pairs over 96 and 98). When the two
    instructions are neighbours and nothing reads `rA` before it is written again, the temporary has no meaning
    of its own. The liveness check is `DeadMovEliminationPass._is_dead_after` (same conservative walk: an
    unresolved tail keeps the temporary).
    """

    def run(self) -> None:
        collector = _LoopConditionRegisterCollector()
        collector.visit(self.graph.root)
        self._protected_registers = collector.by_block

        for block in list(self.graph.blocks()):
            index = 0

            while index + 1 < len(block.instructions):
                first, second = block.instructions[index], block.instructions[index + 1]

                if self._can_fold(first, second) and self._is_dead_after(block, second, first.dest_reg):
                    second.value = first.value
                    block.instructions.remove(first)
                    continue

                index += 1

    @staticmethod
    def _can_fold(first, second) -> bool:
        if first.terminator is not None or second.terminator is not None:
            return False

        if first.dest_reg is None or second.dest_reg is None or first.dest_reg == second.dest_reg:
            return False

        if first.value is None or isinstance(first.value, Identifier):
            return False

        value = second.value

        return isinstance(value, Identifier) and value.name == f"r{first.dest_reg}"
