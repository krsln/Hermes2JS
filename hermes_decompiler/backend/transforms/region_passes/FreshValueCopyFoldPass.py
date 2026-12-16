from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.analysis.RegionLiveness import RegionLiveness
from hermes_decompiler.backend.regions import RegionVisitor
from hermes_decompiler.backend.transforms.shared import has_side_effects
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.expressions import Identifier, MemberExpression, NumericLiteral
from .DeadMovEliminationPass import DeadMovEliminationPass, _LoopConditionRegisterCollector


def _registers_in(node) -> set[int]:
    found: set[int] = set()

    def walk(n) -> None:
        if isinstance(n, Identifier):
            if n.name.startswith("r") and n.name[1:].isdigit():
                found.add(int(n.name[1:]))
            return

        if isinstance(n, (list, tuple)):
            for item in n:
                walk(item)
            return

        if hasattr(n, "__dataclass_fields__"):
            for name in n.__dataclass_fields__:
                walk(getattr(n, name, None))

    walk(node)
    return found


def _is_argument_read(value) -> bool:
    """`arguments[N]` with a literal index (pure, and no instruction writes it)."""
    return (
        isinstance(value, MemberExpression)
        and value.computed
        and isinstance(value.obj, Identifier)
        and value.obj.name == "arguments"
        and isinstance(value.prop, NumericLiteral)
    )


class _RegionHeldRegisters(RegionVisitor):
    """Registers named by expressions the regions hold themselves (conditions, updates, iterables, discriminants...)
    and by the blocks of a `catch`/`finally` (an exception can reach them from any point of the `try`): they are
    live everywhere, whatever the block-level flow says."""

    def __init__(self) -> None:
        self.registers: set[int] = set()
        # An `if` condition is evaluated at the end of the block whose branch the region replaced (`source_block`):
        # its registers are read THERE, not live everywhere (what that block writes itself stays global: a condition
        # merged from several tests cannot be told apart from the value the test saw).
        self.at_block_end: dict[BasicBlock, set[int]] = {}
        self._handler_depth = 0

    def _collect(self, node) -> None:
        for value in vars(node).values():
            for item in value if isinstance(value, (list, tuple)) else (value,):
                if isinstance(item, Node):
                    self.registers |= _registers_in(item)

    def visit_SequenceRegion(self, node) -> None:
        super().visit_SequenceRegion(node)

    def visit_LoopRegion(self, node) -> None:
        self._collect(node)
        super().visit_LoopRegion(node)

    def visit_IfRegion(self, node) -> None:
        self._collect_if(node)
        super().visit_IfRegion(node)

    def _collect_if(self, node) -> None:
        block = node.source_block

        if self._handler_depth or block is None or node.condition is None:
            self._collect(node)
            return

        read = _registers_in(node.condition)
        written = {instr.dest_reg for instr in block.instructions if instr.dest_reg is not None}

        self.at_block_end.setdefault(block, set()).update(read - written)
        self.registers |= read & written

        for name, value in vars(node).items():
            if name == "condition":
                continue

            for item in value if isinstance(value, (list, tuple)) else (value,):
                if isinstance(item, Node):
                    self.registers |= _registers_in(item)

    def visit_SwitchRegion(self, node) -> None:
        self._collect(node)
        for case in node.cases:
            self.registers |= _registers_in(getattr(case, "value", None))
            self.registers |= _registers_in(getattr(case, "values", None))
        super().visit_SwitchRegion(node)

    def visit_TryRegion(self, node) -> None:
        self.visit(node.try_body)

        for part in (node.catch, node.finally_):
            if part is None:
                continue

            self._handler_depth += 1
            self.visit(part.body)
            self._handler_depth -= 1

    def generic_visit(self, node) -> None:
        if self._handler_depth and isinstance(node, BasicBlock):
            for instr in node.instructions:
                for part in (instr.value, instr.statement, instr.terminator):
                    self.registers |= _registers_in(part)

            self.registers |= _registers_in(node.terminator)


_MAX_COPY_DISTANCE = 8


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
        held = _RegionHeldRegisters()
        held.visit(self.graph.root)
        self._always_live = set(held.registers).union(*collector.by_block.values()) if collector.by_block else set(held.registers)

        # A block the CFG edges no longer reach is still printed where the regions put it (96/7616: the `push` call
        # that closes a loop body), so the liveness cannot see what it reads: those registers are global.
        reachable = self._reachable_blocks()

        for block in self.graph.blocks():
            if block not in reachable:
                for instr in block.instructions:
                    if not instr.definition_used:
                        self._always_live |= _registers_in(instr.value) | _registers_in(instr.terminator)
        self._at_block_end = held.at_block_end
        self._region_liveness: RegionLiveness | None = None
        self._live_out = self._compute_live_out()

        for block in list(self.graph.blocks()):
            index = 0

            while index + 1 < len(block.instructions):
                first, second = block.instructions[index], block.instructions[index + 1]

                if self._can_fold(first, second) and first.dest_reg is not None and (
                        self._is_dead_after(block, second, first.dest_reg)
                        or self._dead_by_liveness(block, index + 1, first.dest_reg)
                        or self._dead_by_region_liveness(second, first.dest_reg)
                ):
                    second.value = first.value
                    block.instructions.remove(first)
                    self._region_liveness = None
                    continue

                if self._try_forward_copy(block, index):
                    self._region_liveness = None
                    continue

                index += 1

    def _try_forward_copy(self, block: BasicBlock, index: int) -> bool:
        """`rB = rA; <reads rB>` with `rB` dead afterwards reads `rA` itself and the copy goes.

        The mirror of the fold above (`r0 = {  }; r9 = r0; copyDataProperties(r9, r8)`: `rA` stays live, the copy
        is the dead one). The reader is the next instruction, or the first one after pure assignments that touch neither name
        (a call window being filled), so nothing can write `rA` in between.
        """
        copy = block.instructions[index]
        if copy.terminator is not None or copy.statement is not None or copy.dest_reg is None:
            return False

        if _is_argument_read(copy.value):
            # `r5 = arguments[2]`: nothing writes `arguments[N]` in between, so there is no source register to guard.
            source = ""
        elif (
                isinstance(copy.value, Identifier)
                and copy.value.name.startswith("r") and copy.value.name[1:].isdigit()
                and int(copy.value.name[1:]) != copy.dest_reg
        ):
            source = copy.value.name
        else:
            return False

        target = f"r{copy.dest_reg}"
        user_index = index + 1

        # Plain pure assignments in between (a call window being filled) neither read the target nor write either name.
        while user_index < min(len(block.instructions), index + _MAX_COPY_DISTANCE):
            between = block.instructions[user_index]

            if not (
                    between.terminator is None and between.statement is None and between.dest_reg is not None
                    and between.value is not None and not has_side_effects(between.value)
                    and f"r{between.dest_reg}" not in (source, target)
                    and not any(isinstance(n, Identifier) and n.name == target for n in between.value.walk())
            ):
                break

            user_index += 1

        if user_index >= len(block.instructions):
            return False

        user = block.instructions[user_index]

        if (
                user.terminator is not None or user.statement is not None or user.value is None
                or user.dest_reg == copy.dest_reg
        ):
            return False

        reads = [n for n in user.value.walk() if isinstance(n, Identifier) and n.name == target]

        if len(reads) != 1 or not (
                self._dead_by_liveness(block, user_index, copy.dest_reg)
                or self._dead_by_region_liveness(user, copy.dest_reg)
        ):
            return False

        user.value = self._rewrite_reads(user.value, reads[0], copy.value)
        block.instructions.remove(copy)

        return True

    @staticmethod
    def _rewrite_reads(node, old, new):
        from hermes_decompiler.backend.transforms.shared._repoint import repoint_node

        return repoint_node(node, old, new, structural=False)[0]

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

    def _dead_by_region_liveness(self, instr, reg: int) -> bool:
        """`reg` is not read after `instr` along any path of the region tree as it prints (F-31/F-140): the CFG
        successor edges miss the flow the regions add (a loop body's closing block, tail copies, a region-held test).
        The analysis is redone after every change, since a fold moves reads; an instruction the tree does not print
        is never dead by it, and neither is one whose value was inlined into a reader (`definition_used` is True): the
        reader holds its own copy of the expression, so a rewrite of the instruction misses it and the fold would
        leave it naming a register nothing assigns (96/10399: `r7 = r6.id`, read at the call that ends the loop)."""
        if instr.definition_used:
            return False

        if self._region_liveness is None:
            self._region_liveness = RegionLiveness(self.graph.root)

        live = self._region_liveness.live_after_instruction(instr)

        return live is not None and reg not in live

    def _dead_by_liveness(self, block: BasicBlock, index: int, reg: int) -> bool:
        """`reg` is not live after `block.instructions[index]`: not named by any region-held expression or handler,
        not read by a later instruction of the block, and not live on entry to any successor (backward dataflow over
        the raw CFG)."""
        if reg in self._always_live:
            return False

        instructions = block.instructions

        for instr in instructions[index + 1:]:
            if reg in self._reads(instr):
                return False

            if instr.dest_reg == reg:
                return True

        if reg in self._at_block_end.get(block, ()):
            return False

        return reg not in self._live_out.get(block, set())

    @staticmethod
    def _reads(instr) -> set[int]:
        found = set()

        for part in (instr.value, instr.statement, instr.terminator):
            found |= _registers_in(part)

        return found

    def _reachable_blocks(self) -> set[BasicBlock]:
        blocks = list(self.graph.blocks())
        seen: set[BasicBlock] = set(blocks[:1])
        stack = list(seen)

        while stack:
            for successor in stack.pop().successors:
                if successor not in seen:
                    seen.add(successor)
                    stack.append(successor)

        return seen

    def _compute_live_out(self) -> dict:
        blocks: list[BasicBlock] = []
        seen: set[int] = set()
        stack = list(self.graph.blocks())

        while stack:
            block = stack.pop()

            if id(block) in seen:
                continue

            seen.add(id(block))
            blocks.append(block)
            stack.extend(block.successors)

        gen: dict[BasicBlock, set[int]] = {}
        kill: dict[BasicBlock, set[int]] = {}

        for block in blocks:
            used: set[int] = set()
            written: set[int] = set()

            for instr in block.instructions:
                used |= self._reads(instr) - written

                if instr.dest_reg is not None:
                    written.add(instr.dest_reg)

            used |= _registers_in(block.terminator) - written
            used |= self._at_block_end.get(block, set()) - written
            gen[block], kill[block] = used, written

        live_in: dict[BasicBlock, set[int]] = {block: set() for block in blocks}
        live_out: dict[BasicBlock, set[int]] = {block: set() for block in blocks}
        changed = True

        while changed:
            changed = False

            for block in reversed(blocks):
                out: set[int] = set()

                for successor in block.successors:
                    out |= live_in.get(successor, set())

                new_in = gen[block] | (out - kill[block])

                if out != live_out[block] or new_in != live_in[block]:
                    live_out[block], live_in[block] = out, new_in
                    changed = True

        return live_out
