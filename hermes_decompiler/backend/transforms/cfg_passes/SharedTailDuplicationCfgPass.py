"""
Gives the test that skips a shared tail its own copy of it.

Hermes lays out `c ? x : y` / `a && b ? x : y` so that one small block is
reached both by jumps from several tests and by falling through the last
test, which jumps over it:

    if (!a) goto T;          // jumper
    if (!b) goto T;          // jumper
    ...
    if (c) goto END;         // P: skips T when c holds
    T: r0 = typeof a         // reached by the jumpers and by P's fall-through
    END: return r0

Neither arm owns `T`, so the structurers hand it to one test and the other
test loses its exit (a dropped `if`, or a raw `goto`). The block P falls
into gets a private copy placed right behind it; the jumpers keep the
original. Only a short run of plain instructions is copied, and never in a
function with exception handlers (a copy sits outside every try range).

The tail may also be a small forward region of a few blocks with an inner
test (`b != null ? b : null` after a `??`, 98/1871): every block in it
leaves only to a block of the region or to the single block `END` the
skipping test jumps to, and nothing outside enters it except by a forward
jump onto its first block.
"""

from __future__ import annotations

from typing import Any, cast

import dataclasses

from hermes_decompiler.backend.transforms.cfg_passes._instruction_clone import clone_instruction
from hermes_decompiler.backend.analysis.cfg import BasicBlock, CFG
from hermes_decompiler.backend.transforms.shared import TRIVIAL_NODE_TYPES, repoint_node
from hermes_decompiler.ir.expressions import Identifier
from hermes_decompiler.ir.terminators import (
    TerminatorConditionalBranch,
    TerminatorJump,
    TerminatorReturn,
    TerminatorThrow,
)


class SharedTailDuplicationCfgPass:
    _MAX_INSTRUCTIONS = 12
    _MAX_REGION_BLOCKS = 4
    # The last rung only (`large`): a tail up to this size gets its copy.
    _LARGE_INSTRUCTIONS = 40
    _LARGE_REGION_BLOCKS = 10

    def __init__(self, cfg: CFG, regions: bool = False, per_predecessor: bool = False, large: bool = False) -> None:
        self.cfg = cfg
        # `large`: the tail may be several times bigger. Only the last rung: raising the limit for every
        # retry restyled functions the small limit already structured (98/13397 `loadRoute`).
        self.max_instructions = self._LARGE_INSTRUCTIONS if large else self._MAX_INSTRUCTIONS
        self.max_region_blocks = self._LARGE_REGION_BLOCKS if large else self._MAX_REGION_BLOCKS
        # `per_predecessor`: a small tail entered by a fall-through AND by jumps, while an EARLIER
        # test of the same chain skips it, gets one private copy per way in (98/2216 `getScriptURL`:
        # `r3 = r5` after the `file://` test). The last resort, run only when nothing else
        # structured the function.
        self.per_predecessor = per_predecessor
        # `regions`: also copy a tail of several blocks. Kept to the last
        # resort: on functions that structure fine without it, the copy
        # only breaks `||`/`&&` chains apart (96/7424) or loses a clamp
        # (98/14169).
        self.regions = regions

    def run(self) -> int:
        # A copy sits outside every try range: fine for a tail whose test and ways in all lie outside
        # them (98/13397 `loadRoute`: the `try` is the first thing of the function, the tail is far behind
        # it), wrong for anything a handler protects or starts at.
        protected = self._protected_blocks()

        copied = 0

        for tail in list(self.cfg.blocks):
            if protected and not self._same_handlers(tail, protected):
                continue

            faller = self._faller_that_skips(tail)

            if faller is not None:
                self._give_private_copy(faller, tail)
                copied += 1
                continue

            found = self._region_that_skips(tail) if self.regions else None

            if found is not None:
                self._give_private_region_copy(*found)
                copied += 1
                continue

            if self.per_predecessor and self._split_per_predecessor(tail):
                copied += 1
                continue

            if self.per_predecessor and self._copy_for_the_second_jumper(tail):
                copied += 1

        return copied

    def copy_fallen_into_tails(self) -> int:
        """`case 1: a = 10; case 2: a += 1; break;` - the block of `case 2` is fallen into by `case 1` and jumped to
        by its own test, while that test's other way goes round it to the end of the `switch`. No `if` can hold
        that (the block would run on every way), so each way in gets its own copy of it."""
        protected = self._protected_blocks()
        copied = 0

        for tail in list(self.cfg.blocks):
            if protected and not self._same_handlers(tail, protected):
                continue

            if not self._is_fallen_into_and_gone_round(tail):
                continue

            faller = self.cfg.blocks[self.cfg.blocks.index(tail) - 1]
            ways = [faller, *(p for p in tail.predecessors if p is not faller)]
            disagreed = self._reads_the_ways_disagree_on(tail, ways)

            if disagreed is None:
                continue

            self._name_the_reads(self._copy_per_way(tail, ways), *disagreed)
            copied += 1

        return copied

    def _reads_the_ways_disagree_on(self, tail: BasicBlock, ways: list[BasicBlock]) -> tuple | None:
        """`(frozen, definitions)` for the registers `tail` reads: IR generation put the value the falling way
        left into the tail's expressions (`r1 * 3` as `10 * 3`), which is wrong in the copies the other ways get.
        `frozen` pairs such a value with its register, `definitions` are the writes that have to print for the
        names to hold something. None when that cannot be done without running a write twice."""
        latest = self._writes_at_the_end_of(ways[0])
        own: set[int] = set()
        written: list = []  # the values the tail computes itself
        frozen: list = []
        registers: set[int] = set()

        for instruction in tail.instructions:
            pending = [n for n in (instruction.value, instruction.statement) if n is not None]

            while pending:
                node = pending.pop()

                if isinstance(node, Identifier):
                    named = node.name[1:]
                    if node.name[:1] == "r" and named.isdigit() and int(named) not in own:
                        registers.add(int(named))
                    continue

                if any(node is value for value in written):
                    continue

                holders = [n for n, write in latest.items() if write.value is node and n not in own]

                if holders:
                    disagreeing = [n for n in holders if not self._ways_agree(ways, n)]
                    if len(disagreeing) > 1:
                        return None
                    if disagreeing:
                        frozen.append((node, disagreeing[0]))
                        registers.add(disagreeing[0])
                    continue

                pending.extend(_children(node))

            if instruction.dest_reg is not None:
                own.add(instruction.dest_reg)
                written.append(instruction.value)

        definitions = []

        for register in registers:
            for way in ways:
                writes = self._reaching_writes(way, register)
                if writes is None:
                    return None
                definitions.extend(writes)

        if any(w.definition_used and not isinstance(w.value, TRIVIAL_NODE_TYPES) for w in definitions):
            return None

        return frozen, definitions

    @staticmethod
    def _writes_at_the_end_of(block: BasicBlock) -> dict:
        """Register -> its last write on the straight run of blocks that ends with `block`."""
        latest: dict = {}
        seen: set = set()

        while block not in seen:
            seen.add(block)

            for instruction in reversed(block.instructions):
                if instruction.dest_reg is not None and instruction.value is not None:
                    latest.setdefault(instruction.dest_reg, instruction)

            if len(block.predecessors) != 1:
                break

            block = block.predecessors[0]

        return latest

    @staticmethod
    def _reaching_writes(block: BasicBlock, register: int) -> list | None:
        """The writes of `register` that reach the end of `block`; None when a way there has none."""
        found: list = []
        seen: set = set()
        pending = [block]

        while pending:
            current = pending.pop()

            if current in seen:
                continue

            seen.add(current)
            write = next((i for i in reversed(current.instructions) if i.dest_reg == register), None)

            if write is not None:
                found.append(write)
            elif not current.predecessors:
                return None
            else:
                pending.extend(current.predecessors)

        return found

    def _ways_agree(self, ways: list[BasicBlock], register: int) -> bool:
        values: list = []

        for way in ways:
            writes = self._reaching_writes(way, register)
            if writes is None:
                return False
            values.extend(w.value for w in writes)

        return all(v is not None and v.structurally_equal(values[0]) for v in values)

    @staticmethod
    def _name_the_reads(clones: list, frozen: list, definitions: list) -> None:
        for write in definitions:
            write.definition_used = False

        for clone, memo in clones:
            for instruction in clone.instructions:
                for original, register in frozen:
                    value = memo.get(id(original), original)
                    name = Identifier(name=f"r{register}")

                    if instruction.value is not None and _holds(instruction.value, value):
                        instruction.value = repoint_node(instruction.value, value, name, structural=False)[0]
                    if instruction.statement is not None and _holds(instruction.statement, value):
                        instruction.statement = repoint_node(instruction.statement, value, name, structural=False)[0]

    def _is_fallen_into_and_gone_round(self, tail: BasicBlock) -> bool:
        blocks = self.cfg.blocks

        if tail not in blocks or len(tail.predecessors) < 2 or not self._is_short_straight(tail):
            return False

        index = blocks.index(tail)
        faller = blocks[index - 1] if index else None

        if faller is None or faller not in tail.predecessors or isinstance(faller.terminator,
                                                                           TerminatorConditionalBranch):
            return False

        jumpers = [p for p in tail.predecessors if p is not faller]

        for pred in jumpers:
            # A plain jump: a copy an earlier split made (`case`s that fall through one another).
            terminator = pred.terminator
            if not isinstance(terminator, (TerminatorConditionalBranch, TerminatorJump)):
                return False
            if terminator.target != tail.address or terminator.target <= pred.address:
                return False

        if any(tail.address - 1 - len(jumpers) <= b.address < tail.address for b in blocks):
            return False  # no free addresses in front of the tail

        end = tail.successors[0]

        # A test whose other way reaches the end without the tail, and which the faller is not behind.
        return any(
            self._reaches(other, end, avoiding=tail) and not self._reaches(pred, faller, avoiding=tail)
            for pred in jumpers if isinstance(pred.terminator, TerminatorConditionalBranch)
            for other in pred.successors if other is not tail
        )

    @staticmethod
    def _reaches(start: BasicBlock, goal: BasicBlock, avoiding: BasicBlock) -> bool:
        """Whether forward edges lead from `start` to `goal` without entering `avoiding`."""
        seen = {avoiding}
        pending = [start]

        while pending:
            block = pending.pop()
            if block is goal:
                return True
            if block in seen:
                continue
            seen.add(block)
            pending.extend(s for s in block.successors if s.address > block.address)

        return False

    def _protected_blocks(self) -> dict[BasicBlock, frozenset]:
        """Block -> the handlers that protect it or start at it (the fragments of a merged range are not looked
        at: the sets are only ever too big)."""
        found: dict[BasicBlock, set] = {}

        for number, handler in enumerate(self.cfg.exception_handlers):
            for block in handler.get("try_blocks", ()):
                found.setdefault(block, set()).add((number, "try"))

            if handler.get("handler_block") is not None:
                found.setdefault(handler["handler_block"], set()).add((number, "handler"))

        return {block: frozenset(handlers) for block, handlers in found.items()}

    @staticmethod
    def _same_handlers(tail: BasicBlock, protected: dict) -> bool:
        """The tail and every way into it sit under the same handlers (or none). The copy goes right in front
        of the tail, so it is inside the same try range as the tail and the test that gets it; a tail a way in
        from OUTSIDE the range reaches, or a handler's own entry, is left alone (98/1738 `getChildNodes`: the
        loop body of a for-of is the whole range, the push tail and both tests are in it)."""
        own = protected.get(tail, frozenset())

        if any(kind == "handler" for _, kind in own):
            return False

        return all(protected.get(pred, frozenset()) == own for pred in tail.predecessors)

    def _faller_that_skips(self, tail: BasicBlock) -> BasicBlock | None:
        if len(tail.instructions) > self.max_instructions or len(tail.predecessors) < 2:
            return None
        if tail.terminator is not None and not isinstance(tail.terminator, TerminatorJump):
            return None
        if len(tail.successors) != 1 or tail.successors[0].address <= tail.address:
            return None
        if any(i.terminator is not None and i.terminator is not tail.terminator for i in tail.instructions):
            return None

        blocks = self.cfg.blocks
        index = blocks.index(tail)

        if index == 0:
            return None

        faller = blocks[index - 1]
        branch = faller.terminator

        if not isinstance(branch, TerminatorConditionalBranch) or faller not in tail.predecessors:
            return None
        if branch.target <= faller.address:
            return None
        if branch.target != tail.successors[0].address and not (
                # A later rung only: at the first ones it changed shapes the plain skip already solved (96/2264).
                self.regions and self._skips_to_the_other_way(tail, blocks, index, branch)
        ):
            return None
        if faller.address >= tail.address - 1:
            return None

        # Every other way in is a forward jump onto the tail.
        for pred in tail.predecessors:
            if pred is faller:
                continue
            terminator = pred.terminator
            if not isinstance(terminator, (TerminatorJump, TerminatorConditionalBranch)):
                return None
            if terminator.target != tail.address or terminator.target <= pred.address:
                return None

        return faller

    @staticmethod
    def _skips_to_the_other_way(tail: BasicBlock, blocks, index: int, branch) -> bool:
        """The test jumps over the tail to the block right behind it, and that block runs on into the very
        place the tail jumps to (`if (c) goto B; T: x; jmp END; B: y; END:`, 98/8059 `processPercentage`):
        both ways meet at `END`, the tail's copy is the test's own `else`."""
        if index + 1 >= len(blocks):
            return False

        other = blocks[index + 1]
        end = tail.successors[0]

        return (
                other.address == branch.target
                and list(other.successors) == [end]
                and list(other.predecessors) == [blocks[index - 1]]
                and (other.terminator is None or isinstance(other.terminator, TerminatorJump))
                and other.address > tail.address
        )

    def _give_private_copy(self, faller: BasicBlock, tail: BasicBlock) -> None:
        blocks = self.cfg.blocks
        end = tail.successors[0]

        clone = BasicBlock(max(b.id for b in blocks) + 1, tail.address - 1)
        clone.tail_copy = True  # read by `UnfoldedMergeRepairPass`: its instructions keep the original's addresses

        for instruction in tail.instructions:
            clone.instructions.append(clone_instruction(instruction))

        if tail.instructions and tail.instructions[-1].terminator is tail.terminator:
            clone.terminator = clone.instructions[-1].terminator
        else:
            clone.terminator = TerminatorJump(target=end.address)

        # Read by `LoopStructurer`: the copy is laid out right behind the block that falls into it.
        clone.follows = faller

        faller.successors = [clone if s is tail else s for s in faller.successors]
        tail.predecessors.remove(faller)
        clone.predecessors.append(faller)
        clone.successors.append(end)
        end.predecessors.append(clone)

        blocks.insert(blocks.index(tail), clone)

    # -- tails of several blocks -------------------------------------------------

    def _region_that_skips(self, tail: BasicBlock) -> Any:
        """`(faller, region, end)` when the blocks from `tail` up to (not
        including) the target of the test in front of it form a small forward
        region, reached by a fall-through from that test and by forward jumps
        onto `tail` only."""
        blocks = self.cfg.blocks
        index = blocks.index(tail)

        if index == 0 or len(tail.predecessors) < 2:
            return None

        faller = blocks[index - 1]
        branch = faller.terminator

        if not isinstance(branch, TerminatorConditionalBranch) or faller not in tail.predecessors:
            return None
        if branch.target <= tail.address:
            return None

        region = []
        for block in blocks[index:]:
            if block.address >= branch.target:
                break
            region.append(block)

        end = next((b for b in blocks if b.address == branch.target), None)

        if end is None:
            return None

        # The blocks up to `END` are the region when nothing else sits among them (the plain shape); when a
        # block of another way sits there (`beside` sets `r1 = true` between the tail and `END`, 98/6324),
        # the region is the run of blocks only the region itself enters, ending in a jump to `END`.
        candidates = [region]

        plain = end.address == blocks[index + len(region)].address and all(
            pred in region for block in region[1:] for pred in block.predecessors
        )

        if not plain:
            closed = [tail]

            for block in region[1:]:
                if all(pred in closed for pred in block.predecessors):
                    closed.append(block)
                else:
                    break

            candidates = [closed] if closed != region else []

        for candidate in candidates:
            found = self._check_region(tail, faller, end, candidate, index, closed=candidate is not region)

            if found is not None:
                return found

        return None

    def _check_region(self, tail: BasicBlock, faller: BasicBlock, end: BasicBlock, region: list, index: int,
                      closed: bool) -> Any:
        blocks = self.cfg.blocks

        if not 2 <= len(region) <= self.max_region_blocks:
            return None

        if closed:
            if not isinstance(region[-1].terminator, TerminatorJump) or region[-1].terminator.target != end.address:
                return None
        elif end.address != blocks[index + len(region)].address:
            return None

        if sum(len(b.instructions) for b in region) > self.max_instructions:
            return None

        # Room for one address per copied block between the test and the tail.
        if faller.address >= tail.address - len(region):
            return None

        inside = set(region)
        reaches_end = False

        for position, block in enumerate(region):
            terminator = block.terminator

            if terminator is not None and not isinstance(terminator, (TerminatorJump, TerminatorConditionalBranch)):
                return None
            if any(i.terminator is not None and i.terminator is not terminator for i in block.instructions):
                return None

            last = position == len(region) - 1
            if last and isinstance(terminator, TerminatorConditionalBranch):
                return None  # its fall-through would reach the tail, not `END`

            for successor in block.successors:
                if successor is end:
                    reaches_end = True
                elif successor not in inside:
                    return None
                if successor.address <= block.address:
                    return None

            for pred in block.predecessors:
                if block is tail:
                    if pred is faller:
                        continue
                    pred_terminator = pred.terminator
                    if not isinstance(pred_terminator, (TerminatorJump, TerminatorConditionalBranch)):
                        return None
                    if pred_terminator.target != tail.address or pred_terminator.target <= pred.address:
                        return None
                elif pred not in inside:
                    return None

        if not reaches_end:
            return None

        return faller, region, end

    def _give_private_region_copy(self, faller: BasicBlock, region: list[BasicBlock], end: BasicBlock) -> None:
        blocks = self.cfg.blocks
        first_id = max(b.id for b in blocks) + 1
        base = region[0].address - len(region)

        clones = {
            block: BasicBlock(first_id + n, base + n)
            for n, block in enumerate(region)
        }

        for made in clones.values():
            made.tail_copy = True
        new_address = {block.address: clones[block].address for block in region}

        # One memo for the whole region: a reader inside it (`r3 = r2` behind the arm that wrote `r2`) holds the
        # very object its writer holds, and the ternary/merge passes find the readers of an arm's value by that
        # identity. Copied one by one the copy's reader kept the arm's constant, so the merge's ternary never
        # reached it and `r1 = r3` printed as `r1 = -1` (98/8193).
        memo: dict = {}

        for block in region:
            clone = clones[block]
            retargeted = None

            if isinstance(block.terminator, (TerminatorJump, TerminatorConditionalBranch)):
                retargeted = dataclasses.replace(
                    block.terminator,
                    target=new_address.get(block.terminator.target, block.terminator.target),
                )

            for instruction in block.instructions:
                clone.instructions.append(clone_instruction(instruction, terminator=retargeted, memo=memo))

            if retargeted is not None:
                clone.terminator = retargeted
            elif block is region[-1]:
                clone.terminator = TerminatorJump(target=end.address)
            else:
                clone.terminator = None

            clone.successors = [clones.get(s, s) for s in block.successors]

            for successor in clone.successors:
                successor.predecessors.append(clone)

        first = clones[region[0]]
        faller.successors = [first if s is region[0] else s for s in faller.successors]
        region[0].predecessors.remove(faller)
        first.predecessors.append(faller)

        position = blocks.index(region[0])
        blocks[position:position] = [clones[b] for b in region]

    # -- one copy per way in -------------------------------------------------------

    def _copy_for_the_second_jumper(self, tail: BasicBlock) -> bool:
        """`if (A) goto T; ...; if (B) goto T; ...; T: x; END:` - two tests jump to the same short tail, which
        runs on into `END`. `A || B` cannot be one condition when statements of the else arm stand in front of
        `B` (98/13588 `get`: `r4 = env[1]` is read by the test), so the later test gets its own copy of the tail
        and the earlier one keeps the original. The last rung only: on a function that structures without it,
        the copy breaks an `||` chain apart."""
        blocks = self.cfg.blocks

        if tail not in blocks or len(tail.predecessors) != 2 or not 1 <= len(tail.instructions) <= 6:
            return False

        # The tail runs on into a block behind it, or it ENDS the function / the path (`return`, `throw`: the
        # break path of a for-of that sets something and leaves, 98/8693).
        exits = isinstance(tail.terminator, (TerminatorReturn, TerminatorThrow)) and not tail.successors

        if tail.terminator is not None and not exits and not isinstance(tail.terminator, TerminatorJump):
            return False
        if any(i.terminator is not None and i.terminator is not tail.terminator for i in tail.instructions):
            return False
        if not exits and (len(tail.successors) != 1 or tail.successors[0].address <= tail.address):
            return False

        first, second = sorted(tail.predecessors, key=lambda b: b.address)

        for pred in (first, second):
            terminator = pred.terminator
            if not isinstance(terminator, TerminatorConditionalBranch):
                return False
            if terminator.target != tail.address or terminator.target <= pred.address:
                return False

        # Nothing falls into the tail: the two jumps are its only ways in, and `second` is a different test.
        if first is second or any(b.address == tail.address - 1 for b in blocks):
            return False

        end = None if exits else tail.successors[0]
        clone = BasicBlock(max(b.id for b in blocks) + 1, tail.address - 1)
        clone.tail_copy = True  # read by `UnfoldedMergeRepairPass`: its instructions keep the original's addresses

        for instruction in tail.instructions:
            clone.instructions.append(
                clone_instruction(instruction) if exits else clone_instruction(instruction, terminator=None))

        clone.predecessors = [second]

        if exits:
            clone.terminator = clone.instructions[-1].terminator
        else:
            assert end is not None
            clone.terminator = TerminatorJump(target=end.address)
            clone.successors = [end]
            end.predecessors.append(clone)

        retargeted = dataclasses.replace(cast(Any, second.terminator), target=clone.address)
        for instruction in second.instructions:
            if instruction.terminator is second.terminator:
                instruction.terminator = retargeted
        second.terminator = retargeted
        second.successors = [clone if s is tail else s for s in second.successors]
        tail.predecessors.remove(second)

        self._name_the_register_after_the_join(tail, [clone], blocks)

        blocks.insert(blocks.index(tail), clone)

        return True

    @staticmethod
    def _is_short_straight(tail: BasicBlock) -> bool:
        """A few plain instructions that run on into one block further on."""
        if len(tail.instructions) > 3:
            return False
        if tail.terminator is not None and not isinstance(tail.terminator, TerminatorJump):
            return False
        if any(i.terminator is not None and i.terminator is not tail.terminator for i in tail.instructions):
            return False

        return len(tail.successors) == 1 and tail.successors[0].address > tail.address

    def _split_per_predecessor(self, tail: BasicBlock) -> bool:
        blocks = self.cfg.blocks

        if tail not in blocks or len(tail.predecessors) < 3 or not self._is_short_straight(tail):
            return False

        index = blocks.index(tail)
        end = tail.successors[0]
        faller = blocks[index - 1] if index else None

        if faller is None or faller not in tail.predecessors or isinstance(faller.terminator,
                                                                           TerminatorConditionalBranch):
            return False

        jumpers = [p for p in tail.predecessors if p is not faller]
        for pred in jumpers:
            terminator = pred.terminator
            if not isinstance(terminator, (TerminatorJump, TerminatorConditionalBranch)):
                return False
            if terminator.target != tail.address or terminator.target <= pred.address:
                return False

        # An earlier test skips the tail altogether: otherwise it is an ordinary join.
        if not any(
                isinstance(b.terminator, (TerminatorJump, TerminatorConditionalBranch))
                and b.terminator.target == end.address and b.address < tail.address and b is not tail
                for b in blocks
        ):
            return False

        ways = [faller, *jumpers]
        if any(tail.address - len(ways) <= b.address < tail.address for b in blocks):
            return False  # no free addresses in front of the tail

        self._copy_per_way(tail, ways)

        return True

    def _copy_per_way(self, tail: BasicBlock, ways: list[BasicBlock]) -> list:
        """Replace `tail` by one copy per block of `ways` (its predecessors, the one that falls into it first).

        Returns each copy with the `deepcopy` memo of its values (the original node's id -> the copy's)."""
        blocks = self.cfg.blocks
        end = tail.successors[0]
        faller = ways[0]

        first_id = max(b.id for b in blocks) + 1
        clones = []
        memos = []

        for n, pred in enumerate(ways):
            clone = BasicBlock(first_id + n, tail.address - len(ways) + n)
            clone.tail_copy = True
            memo: dict = {}
            memos.append(memo)

            for instruction in tail.instructions:
                clone.instructions.append(clone_instruction(instruction, terminator=None, memo=memo))

            clone.terminator = TerminatorJump(target=end.address)
            clone.successors = [end]
            end.predecessors.append(clone)
            clone.predecessors.append(pred)
            clones.append(clone)

            if pred is faller:
                pred.successors = [clone if s is tail else s for s in pred.successors]
            else:
                retargeted = dataclasses.replace(cast(Any, pred.terminator), target=clone.address)
                for instruction in pred.instructions:
                    if instruction.terminator is pred.terminator:
                        instruction.terminator = retargeted
                pred.terminator = retargeted
                pred.successors = [clone if s is tail else s for s in pred.successors]

        self._name_the_register_after_the_join(tail, clones, blocks)

        position = blocks.index(tail)
        blocks[position:position + 1] = clones
        end.predecessors.remove(tail)
        tail.predecessors.clear()
        tail.successors.clear()

        return list(zip(clones, memos))

    @staticmethod
    def _name_the_register_after_the_join(tail: BasicBlock, clones: list[BasicBlock], blocks) -> None:
        """Every copy writes the register now, so a read after the join names it.

        IR generation froze the tail's value straight into the readers after it (`r4[5] = <value>`):
        that is one path's value. With a copy on every way in, the readers say `rN` and each copy
        prints its own write (98/2216: `r3 = r5` on three paths, `r3 = null` on a fourth)."""
        for instruction in tail.instructions:
            if instruction.dest_reg is None or instruction.value is None:
                continue

            old = instruction.value
            replacement = Identifier(name=f"r{instruction.dest_reg}")
            readers = 0

            for block in blocks:
                if block is tail or block in clones:
                    continue

                for other in block.instructions:
                    if other.value is not None and _holds(other.value, old):
                        other.value = repoint_node(other.value, old, replacement, structural=False)[0]
                        readers += 1
                    if other.statement is not None and _holds(other.statement, old):
                        other.statement = repoint_node(other.statement, old, replacement, structural=False)[0]
                        readers += 1
                    terminator = other.terminator
                    if terminator is not None and terminator is block.terminator and _holds(terminator, old):
                        updated = repoint_node(terminator, old, replacement, structural=False)[0]
                        other.terminator = updated
                        block.terminator = updated
                        readers += 1

            if readers:
                for clone in clones:
                    for duplicate in clone.instructions:
                        if duplicate.dest_reg == instruction.dest_reg:
                            duplicate.definition_used = False


def _children(node) -> list:
    if not dataclasses.is_dataclass(node):
        return []

    found: list = []

    for field in dataclasses.fields(node):
        child = getattr(node, field.name)
        children = child if isinstance(child, tuple) else (child,)
        found.extend(c for c in children if c is not None and not isinstance(c, (str, int, float, bool)))

    return found


def _holds(node, target) -> bool:
    if node is target:
        return True
    if not dataclasses.is_dataclass(node):
        return False

    for field in dataclasses.fields(node):
        child = getattr(node, field.name)
        children = child if isinstance(child, tuple) else (child,)
        if any(c is not None and not isinstance(c, (str, int, float, bool)) and _holds(c, target) for c in children):
            return True

    return False
