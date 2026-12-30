"""Register liveness questions the CFG passes ask about hand-built blocks.

The instruction trees were inlined before any control flow was known, so a read of a join register may no longer
name it in the printed tree; the bytecode operands still do. These helpers answer from both.
"""

from __future__ import annotations

import re

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.expressions import Identifier

OPERAND_REGISTER_RE = re.compile(r"Reg(?:8|32):\s*(\d+)")


def mentions_register(node, name: str) -> bool:
    """Does the tree `node` name the identifier `name` (`r3`)?"""
    if isinstance(node, Identifier):
        return node.name == name

    return isinstance(node, Node) and any(isinstance(n, Identifier) and n.name == name for n in node.walk())


def reads_operand(instruction, register: int) -> bool:
    """Does the BYTECODE instruction read `rN`? The first operand of a writing instruction is its destination."""
    entry = getattr(instruction, "entry", None)
    operands = [int(m) for m in OPERAND_REGISTER_RE.findall(getattr(entry, "args", "") or "")]

    if instruction.dest_reg is not None and operands and operands[0] == instruction.dest_reg:
        operands = operands[1:]

    return register in operands


def _reads_here(instruction, register: int, name: str) -> bool:
    """Is `rN` read at this instruction?"""
    # The bytecode operands are the reads at THIS point. A name inside an inlined value is only where the value
    # was defined (a join read prints the arm's copy: `r2[0] = r3` for a read of r1), so names count only where
    # no operands describe the instruction: a condition merged from several tests, or an instruction a pass made.
    described = bool(
        getattr(getattr(instruction, "entry", None), "args", "")) and instruction.terminator is None
    nodes = [] if described else [
        instruction.value, instruction.statement, getattr(instruction.terminator, "condition", None),
        getattr(instruction.terminator, "value", None),
    ]

    return any(n is not None and mentions_register(n, name) for n in nodes) or reads_operand(instruction, register)


def is_dead_on_entry(block: BasicBlock, register: int, visited: set) -> bool:
    """True if no path from the start of `block` reads `rN` before writing it."""
    if block in visited:
        return True

    visited.add(block)
    name = f"r{register}"

    for instruction in block.instructions:
        if _reads_here(instruction, register, name):
            return False

        if instruction.dest_reg == register and instruction.terminator is None:
            return True

    return all(is_dead_on_entry(succ, register, visited) for succ in block.successors)


def is_dead_around(flow, block: int, into: int, register: int) -> bool:
    """True if no path that leaves the block `block` by an edge other than the one to `into` reads `rN` before writing
    it. It walks the flow as it was before structuring (`FlowSnapshot`): the structurers take conditional jumps out of
    the blocks, and with them what those jumps read."""
    successors: list[int] = next((found for bid, found, _ in flow.blocks if bid == block), [])

    return _unread_along(flow, [bid for bid in successors if bid != into], register)


def is_dead_from(flow, block: int, register: int) -> bool:
    """True if no path from the start of the block `block` reads `rN` before writing it, in the flow as it was before
    structuring."""
    return _unread_along(flow, [block], register)


def _unread_along(flow, stack: list[int], register: int) -> bool:
    blocks = {bid: (successors, instructions) for bid, successors, instructions in flow.blocks}
    name = f"r{register}"
    visited: set[int] = set()

    while stack:
        current = stack.pop()

        if current in visited:
            continue

        visited.add(current)
        successors, instructions = blocks.get(current, ([], []))

        for instruction in instructions:
            entry = getattr(instruction, "entry", None)

            # `GetPNameList dest, object, index, size` also writes the index and the size of the key list.
            if entry is not None and entry.opcode == "GetPNameList":
                operands = [int(m) for m in OPERAND_REGISTER_RE.findall(entry.args)]

                if register in operands[2:] and register != operands[1]:
                    break

            if _reads_here(instruction, register, name):
                return False

            if instruction.dest_reg == register and instruction.terminator is None:
                break
        else:
            stack.extend([*successors, *flow.handlers.get(current, ())])

    return True
