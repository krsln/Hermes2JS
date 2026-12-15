"""Removes `rA = rB;` where `rA` already equals `rB` on every path that reaches it.

Hermes saves a register before a test and puts it back on the branch that goes on:

    r12 = r16;                 // save
    if (null !== r16) {
        r16 = r12;             // restore: r16 was not written, so this is a no-op
        ...

A forward must-analysis over the raw CFG (available copies: `rA = rB` ran and neither register was written since;
at a join only a fact that holds on every incoming path) finds these restores; the save is then dead and
`DeadMovEliminationPass` removes it later.

Only the REVERSE copy is a restore: `rA = rB` after `rB = rA`. The same copy twice (`r9 = r3` before each call of a
window) is left to the copy fold, which needs every copy to keep its own single reader.

It has to see the bytecode as it is: a later pass that folds an instruction into a condition takes its register
write out of the blocks, and the facts of this analysis would then outlive a write (96/13397 `loadRoute`). So it
runs FIRST. It also gives up on a function that holds an opcode which writes registers the IR does not name
(`GetNextPName` updates its index and size in place, `ResumeGenerator` writes two), and a `catch` block starts
with nothing known.
"""

from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock, CFG
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.expressions import AssignmentExpression, Identifier

logger = get_logger(__name__)

_Pair = tuple[int, int]

_IN_PLACE_OPCODES = frozenset({
    "GetNextPName", "GetPNameList", "IteratorBegin", "IteratorNext", "IteratorClose",
    "ResumeGenerator", "SaveGenerator", "StartGenerator", "CompleteGenerator", "CreateGenerator",
})


def _register_of(node) -> int | None:
    if isinstance(node, Identifier) and node.name.startswith("r") and node.name[1:].isdigit():
        return int(node.name[1:])

    return None


def _assigned_registers(node) -> set[int]:
    """Registers an expression assigns itself (`(r19 = f()) != null`)."""
    found: set[int] = set()

    def walk(n) -> None:
        if isinstance(n, AssignmentExpression):
            register = _register_of(n.left)

            if register is not None:
                found.add(register)

        if isinstance(n, (list, tuple)):
            for item in n:
                walk(item)
        elif hasattr(n, "__dataclass_fields__"):
            for name in n.__dataclass_fields__:
                walk(getattr(n, name, None))

    walk(node)
    return found


class RedundantRestoreCfgPass:
    def __init__(self, cfg: CFG) -> None:
        self.cfg = cfg

    def run(self) -> None:
        blocks = self._reachable()

        if any(str(instr.handler) in _IN_PLACE_OPCODES for block in blocks for instr in block.instructions):
            return

        entry_empty = {id(h["handler_block"]) for h in getattr(self.cfg, "exception_handlers", [])}
        predecessors: dict[int, list[BasicBlock]] = {id(b): [] for b in blocks}

        for block in blocks:
            for successor in block.successors:
                if id(successor) in predecessors:
                    predecessors[id(successor)].append(block)

        out: dict[int, frozenset[_Pair] | None] = {id(b): None for b in blocks}
        changed = True

        while changed:
            changed = False

            for block in blocks:
                state = self._entry(block, predecessors[id(block)], out, entry_empty)

                if state is None:
                    continue

                new = self._transfer(block, state, remove=False)

                if new != out[id(block)]:
                    out[id(block)] = new
                    changed = True

        removed = 0

        for block in blocks:
            state = self._entry(block, predecessors[id(block)], out, entry_empty)

            if state is not None:
                before = len(block.instructions)
                self._transfer(block, state, remove=True)
                removed += before - len(block.instructions)

        if removed:
            logger.debug("redundant restores removed: %d", removed)

    def _reachable(self) -> list[BasicBlock]:
        blocks: list[BasicBlock] = []
        seen: set[int] = set()
        stack = list(reversed(self.cfg.blocks))

        while stack:
            block = stack.pop()

            if id(block) in seen:
                continue

            seen.add(id(block))
            blocks.append(block)
            stack.extend(reversed(block.successors))

        return blocks

    @staticmethod
    def _entry(block, preds, out, entry_empty) -> frozenset[_Pair] | None:
        if id(block) in entry_empty or not preds:
            return frozenset()

        state: frozenset[_Pair] | None = None

        for pred in preds:
            theirs = out[id(pred)]

            if theirs is None:
                continue

            state = theirs if state is None else state & theirs

        return state

    def _transfer(self, block: BasicBlock, state: frozenset[_Pair], remove: bool) -> frozenset[_Pair]:
        """`state` holds directed facts: (a, b) is "`a = b;` ran and neither register was written since"."""
        facts = set(state)
        kept = []

        for instr in block.instructions:
            copy = self._as_copy(instr)

            # A restore: the same two registers were copied the other way round (the save) and nothing was written.
            if copy is not None and remove and (copy[1], copy[0]) in facts and copy[0] != copy[1]:
                continue

            kept.append(instr)

            written = {instr.dest_reg} if instr.dest_reg is not None else set()

            for part in (instr.value, instr.statement, instr.terminator):
                written |= _assigned_registers(part)

            facts = {f for f in facts if f[0] not in written and f[1] not in written}

            if copy is not None and copy[0] != copy[1]:
                facts.add(copy)

        written = _assigned_registers(block.terminator)
        facts = {f for f in facts if f[0] not in written and f[1] not in written}

        if remove:
            block.instructions[:] = kept

        return frozenset(facts)

    @staticmethod
    def _as_copy(instr) -> _Pair | None:
        if instr.terminator is not None or instr.statement is not None or instr.dest_reg is None:
            return None

        source = _register_of(instr.value)

        return None if source is None else (instr.dest_reg, source)
