from __future__ import annotations

from typing import Any

from hermes_decompiler.backend.regions import RegionVisitor
from hermes_decompiler.backend.transforms.shared._repoint import _REGION_EXPRESSION_ATTRIBUTES
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.expressions import Identifier, ThisPlaceholder
from ._base import RegionPass

logger = get_logger(__name__)


class _RegionCollector(RegionVisitor):
    def __init__(self) -> None:
        self.regions: list = []

    def visit(self, node) -> None:
        self.regions.append(node)
        super().visit(node)


def _names(node, out: dict[str, int]) -> None:
    if isinstance(node, Identifier):
        out[node.name] = out.get(node.name, 0) + 1
        return

    if not isinstance(node, Node):
        return

    for child in node.children:
        if isinstance(child, Node):
            _names(child, out)


class DeadThisPlaceholderPass(RegionPass):
    """Drops a printed `rN = CreateThisForNew(rM)` / `CreateThisForSuper(rM)`
    nothing refers to.

    The placeholder stands for the `this` a `new`/`super` call allocates; it
    has no surface syntax and no effect of its own. The call handlers consume
    it when the window they read holds it, but hermes-98 often allocates it
    in a register that no window ever reads (a constructor inlined by the
    compiler, a `typeof` guard in front of the `new`), and it then prints as
    a dead `r3 = CreateThisForNew(r1)`.

    Only a placeholder whose register name is not mentioned by ANY other
    instruction, terminator or region condition of the function is removed:
    when the name is reused for something else the scan cannot tell the two
    lifetimes apart, and the statement stays.
    """

    def run(self) -> None:
        mentions: dict[str, int] = {}
        candidates = []

        for block in self.graph.blocks():
            for instr in block.instructions:
                for held in (instr.value, instr.statement, instr.terminator):
                    _names(held, mentions)

                if (
                        instr.dest_reg is not None
                        and isinstance(instr.value, ThisPlaceholder)
                        and not instr.definition_used
                        and instr.statement is None
                ):
                    candidates.append((block, instr))

            if isinstance(block.terminator, Node):
                _names(block.terminator, mentions)

        if not candidates:
            return

        collector = _RegionCollector()
        collector.visit(self.graph.root)

        for region in collector.regions:
            for attribute in _REGION_EXPRESSION_ATTRIBUTES:
                _names(getattr(region, attribute, None), mentions)

            for case in getattr(region, "cases", ()):
                for test in getattr(case, "tests", None) or ():
                    _names(test, mentions)

        for block, instr in candidates:
            # The placeholder's own value mentions its SOURCE register, not
            # its destination, so a mention of the destination is a reader.
            if mentions.get(f"r{instr.dest_reg}", 0) == 0:
                block.instructions.remove(instr)
                logger.debug("dropped dead this-placeholder r%s", instr.dest_reg)
                continue

            copies = self._dead_copies_before_the_exit(block, instr)

            if copies is not None:
                for dead in (instr, *copies):
                    block.instructions.remove(dead)

                logger.debug("dropped dead this-placeholder r%s and %d copies", instr.dest_reg, len(copies))

            if copies is None:
                if self._overwritten_unread(block, instr):
                    block.instructions.remove(instr)
                    logger.debug("dropped overwritten this-placeholder r%s", instr.dest_reg)
                    continue

                dead = self._only_read_after_an_own_write_before(block, instr, mentions)

                if dead is not None:
                    for gone in (instr, *dead):
                        block.instructions.remove(gone)

                    logger.debug("dropped this-placeholder r%s only read before it", instr.dest_reg)

    @staticmethod
    def _count(node, name: str) -> int:
        found: dict[str, int] = {}
        _names(node, found)

        return found.get(name, 0)

    def _only_read_after_an_own_write_before(self, block, instr, mentions: dict[str, int]) -> Any:
        """Every mention of the register sits in this block BEFORE the placeholder, each after a write of the
        register in the same block (96/5649: `r26 = f(); r30 = concat(r26); r26 = CreateThisForNew(r27)`): the
        placeholder is never read, whatever the earlier lifetime of the name was."""
        name = f"r{instr.dest_reg}"
        total = mentions.get(name, 0)
        written = False
        seen = 0
        copies = []

        for other in block.instructions[:block.instructions.index(instr)]:
            here = sum(self._count(held, name) for held in (other.value, other.statement, other.terminator))

            if here and not written:
                return None

            seen += here

            if other.dest_reg == instr.dest_reg:
                written = True

        # Plain copies after the placeholder whose own register nothing reads (`Mov r31, r26`, the `new` window's
        # copy) go with it.
        for other in block.instructions[block.instructions.index(instr) + 1:]:
            if sum(self._count(held, name) for held in (other.value, other.statement, other.terminator)):
                plain = (
                        isinstance(other.value, Identifier) and other.value.name == name and other.statement is None
                        and other.terminator is None and other.dest_reg is not None
                        and other.dest_reg != instr.dest_reg and not other.definition_used
                        and mentions.get(f"r{other.dest_reg}", 0) == 0
                )

                if not plain:
                    return None

                seen += 1
                copies.append(other)

            if other.dest_reg == instr.dest_reg:
                break

        return copies if written and seen == total else None

    def _overwritten_unread(self, block, instr) -> bool:
        """The register is written again in the same block before anything reads it (96/5649 `r26 =
        CreateThisForNew(r27)` ... `r26 = ...`, the `this` went into the `new` window): the placeholder is dead
        although the name is reused elsewhere in the function."""
        name = f"r{instr.dest_reg}"

        for other in block.instructions[block.instructions.index(instr) + 1:]:
            if sum(self._count(held, name) for held in (other.value, other.statement, other.terminator)):
                return False

            if other.dest_reg == instr.dest_reg:
                return True

        return False

    def _dead_copies_before_the_exit(self, block, instr) -> Any:
        """The copies of a placeholder in a block that ends the function (`throw new Error(..)` after
        `r23 = CreateThisForNew(Error); r32 = r23`, 98/12932): the register is reused elsewhere, so the
        function-wide mention count cannot clear it, but inside an exit block nothing reads it after the
        copies. Returns the plain copies to drop, or None when anything else reads the placeholder or a copy."""
        if block.successors:
            return None

        name = f"r{instr.dest_reg}"
        following = block.instructions[block.instructions.index(instr) + 1:]
        copies = []

        for position, other in enumerate(following):
            readers = sum(self._count(held, name) for held in (other.value, other.statement, other.terminator))

            if readers:
                plain = (
                        isinstance(other.value, Identifier) and other.value.name == name
                        and other.statement is None and other.terminator is None
                        and other.dest_reg is not None and other.dest_reg != instr.dest_reg
                )

                if not plain:
                    return None

                copy_name = f"r{other.dest_reg}"

                for later in following[position + 1:]:
                    if any(self._count(held, copy_name) for held in (later.value, later.statement, later.terminator)):
                        return None

                if self._count(block.terminator, copy_name):
                    return None

                copies.append(other)

            elif other.dest_reg == instr.dest_reg:
                break

        if self._count(block.terminator, name):
            return None

        return copies
