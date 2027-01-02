from __future__ import annotations

import re
from typing import Any

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import RegionVisitor, IfRegion, LoopRegion, SwitchRegion
from hermes_decompiler.backend.transforms.shared import (
    has_side_effects, repoint_references, reclaim_definition, TRIVIAL_NODE_TYPES, prints_definition, is_held,
    substitute_register,
)
from hermes_decompiler.backend.transforms.shared._repoint import RegisterReadIndex, sibling_arm_instructions
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.expressions import (
    ConditionalExpression, Identifier, Literal, NullLiteral, StringLiteral, ThisPlaceholder,
)
from hermes_decompiler.ir.terminators import TerminatorReturn, TerminatorThrow
from ._base import RegionPass

logger = get_logger(__name__)


class _BlockCollector(RegionVisitor):
    """Every BasicBlock below a region (BasicBlock is a leaf: `generic_visit`)."""

    def __init__(self) -> None:
        self.blocks: list[BasicBlock] = []

    def generic_visit(self, node) -> None:
        if isinstance(node, BasicBlock):
            self.blocks.append(node)
            return

        super().generic_visit(node)


class _BranchCollector(RegionVisitor):
    """Every region that runs one of several arms (`if`, `switch`), outer ones first."""

    def __init__(self) -> None:
        self.branches: list[IfRegion | SwitchRegion] = []

    def visit_IfRegion(self, node: IfRegion) -> None:
        self.branches.append(node)
        super().visit_IfRegion(node)

    def visit_SwitchRegion(self, node: SwitchRegion) -> None:
        self.branches.append(node)
        super().visit_SwitchRegion(node)


def _mentions_node(tree, node) -> bool:
    """Is `node` itself (not a look-alike) part of `tree`?"""
    return any(part is node for part in tree.walk())


def _arms(region) -> list:
    """The bodies of an `if` or a `switch` (a chain of tests the `SwitchStructurer` rewrote, F-430)."""
    if isinstance(region, SwitchRegion):
        bodies = [case.body for case in region.cases] + [region.default_body]
    else:
        bodies = [region.then_body, region.else_body]

    return [body for body in bodies if body is not None]


def _every_path(region, predicate) -> bool:
    """Is `predicate` true of every way through? Not when one way runs no arm (no `else` / `default`)."""
    exhaustive = region.default_body if isinstance(region, SwitchRegion) else region.else_body

    return exhaustive is not None and all(predicate(body) for body in _arms(region))


def _never_completes(body) -> bool:
    """Does every path through `body` return or throw? Its writes never reach the code after the region."""
    if isinstance(body, BasicBlock):
        return isinstance(body.terminator, (TerminatorReturn, TerminatorThrow))

    if isinstance(body, IfRegion):
        return (
                body.else_body is not None
                and _never_completes(body.then_body) and _never_completes(body.else_body)
        )

    if isinstance(body, SwitchRegion):
        # A `break` is a Jump, so a case that leaves the switch that way reads as completing.
        return body.default_body is not None and all(_never_completes(arm) for arm in _arms(body))

    children = getattr(body, "children", None)

    return _never_completes(children[-1]) if children else False


def _other_switch_arm_instructions(root, instruction) -> set:
    """`sibling_arm_instructions` for `switch`: the cases of one (outside any loop) that cannot run after the arm
    holding `instruction`. A case that falls through runs on into the next, so such a `switch` has none."""
    collector = _BranchCollector()
    collector.visit(root)
    found: set = set()

    for region in collector.branches:
        if not isinstance(region, SwitchRegion) or any(case.falls_through for case in region.cases):
            continue

        parent = region.parent

        while parent is not None and not isinstance(parent, LoopRegion):
            parent = parent.parent

        if parent is not None:
            continue

        arms = [{i for b in body.covered_blocks for i in b.instructions} for body in _arms(region)]

        for arm in arms:
            if instruction in arm:
                found |= set().union(*(other for other in arms if other is not arm))

    return found


def _always_writes(body, register: int, value) -> bool:
    """Does every path through `body` end with `rN = <value equal to value>`?"""
    if body is None:
        return False

    if isinstance(body, IfRegion):
        return (
                body.else_body is not None
                and _always_writes(body.then_body, register, value)
                and _always_writes(body.else_body, register, value)
        )

    if isinstance(body, BasicBlock):
        written = None

        for instr in body.instructions:
            if instr.dest_reg == register and instr.value is not None:
                written = instr

        return written is not None and written.value is not None and written.value.structurally_equal(value)

    for child in reversed(getattr(body, "children", ())):
        if isinstance(child, IfRegion):
            if _always_writes(child, register, value):
                return True

            continue

        if isinstance(child, BasicBlock):
            if any(i.dest_reg == register for i in child.instructions):
                return _always_writes(child, register, value)

            continue

        return False

    return False


def _always_assigns(body, register: int) -> bool:
    """Does every path through `body` that reaches the code after it write `rN`
    (whatever the value)? A path that returns or throws never reaches it."""
    if body is None:
        return False

    if isinstance(body, IfRegion):
        return (
                body.else_body is not None
                and _always_assigns(body.then_body, register)
                and _always_assigns(body.else_body, register)
        )

    if isinstance(body, BasicBlock):
        return (
                isinstance(body.terminator, (TerminatorReturn, TerminatorThrow))
                or any(i.dest_reg == register and i.value is not None for i in body.instructions)
        )

    for child in reversed(getattr(body, "children", ())):
        if isinstance(child, IfRegion):
            if _always_assigns(child, register):
                return True

            continue

        if isinstance(child, BasicBlock):
            if _always_assigns(child, register):
                return True

            continue

        # A loop / try / switch: whether it runs, or finishes, is not known here.
        return False

    return False


def _outer_values_first(arm_instructions, left_behind) -> list:
    """(write, is it the arm's last write of its register) of `arm_instructions`, walked backwards, except that a
    write whose value CONTAINS another write's value comes before that one.

    A repair renames the inner value in every reader behind the `if`, which rebuilds an outer value a reader holds
    (`t = x + 10; u = t * 2`: `[r3, r3 * r0]`): no reader holds `u`'s own value any more and its write never printed
    (F-471)."""
    writes: list = []
    reaching: set[int] = set()

    for write in reversed(arm_instructions):
        if write in left_behind:
            continue

        # The first write met walking backwards is the arm's LAST write of that register: the one that reaches
        # the code after the `if`.
        is_last = write.dest_reg is not None and write.dest_reg not in reaching

        if write.dest_reg is not None:
            reaching.add(write.dest_reg)

        writes.append((write, is_last))

    # Only writes a reader behind the join holds can clash, and mostly there is at most one. They swap places among
    # themselves; every other write keeps its turn.
    end = max((i.address for i in arm_instructions), default=0)
    held = [
        position for position, (w, _) in enumerate(writes)
        if w.join_read_address > end and w.definition_used and isinstance(w.value, Node)
        and not isinstance(w.value, TRIVIAL_NODE_TYPES)
    ]

    if len(held) < 2:
        return writes

    def holders(position: int) -> int:
        """How many of the other held values contain this one."""
        value = writes[position][0].value

        return sum(
            any(part is not writes[other][0].value and part.structurally_equal(value)
                for part in writes[other][0].value.walk())
            for other in held if other != position
        )

    ordered = [writes[position] for position in sorted(held, key=holders)]

    for position, pair in zip(held, ordered):
        writes[position] = pair

    return writes


def _blocks_of(body) -> list[BasicBlock]:
    if body is None:
        return []

    collector = _BlockCollector()
    collector.visit(body)

    return collector.blocks


class UnfoldedMergeRepairPass(RegionPass):
    """A value written in only ONE arm of an `if` is not a value the code
    after the `if` may inline. A `switch` is the same: its `case` and `default`
    bodies are the arms (`if_region` below may be either).

    The frontend analysis is linear: it never sees a control-flow merge. For
    `if (r3 == null) { r3 = r2[3] }` followed by a read of `r3`, the reader
    inlines `r2[3]` (the arm's write) and flags the arm instruction
    `definition_used`, so the arm prints nothing - `if (r3 == null) { }` -
    and the read claims the value unconditionally. Whether it is `r3` as it
    was or `r2[3]` depends on the path taken: a phi.

    The fold passes remove such arms when they can express the merge as one
    expression (`||`, `?:`, `??=`). For every arm they LEFT, this pass
    undoes the inlining that crossed the merge: the readers outside the `if`
    get `rN` back, the arm's write is printed again, and the definition
    that was current before the `if` (flagged used by the `if`'s own
    condition) is printed too when nothing else reads it.

    A reader INSIDE the same arm, after the write, is not a merge read and
    keeps its inlined value.
    """

    def __init__(self, graph, cfg, snapshot=None) -> None:
        super().__init__(graph, cfg)
        # The flow as it was before the structurers rewrote the edges (`FlowSnapshot`).
        self._snapshot = snapshot
        self._index: dict[int, set] | None = None
        self._read_index: RegisterReadIndex | None = None
        self._tail_copies: tuple | None = None
        self._after_the_if_cache: tuple | None = None
        self._sibling_bodies: list = []
        # Blocks of the `switch` being repaired that leave the function: they never reach the code after it.
        self._leaving: set = set()
        self._pinned_feeders: list[tuple] = []

    def _drop_indexes(self) -> None:
        """Forget what was indexed about the tree: a repair rewrote nodes."""
        self._index = None
        self._read_index = None

    def run(self) -> None:
        self._drop_indexes()
        self._tail_copies = None
        self._after_the_if_cache = None
        self._sibling_bodies = []
        self._made: set[int] = set()  # ids of the replacement identifiers this pass created

        collector = _BranchCollector()
        collector.visit(self.graph.root)

        # Inner regions first: their repair changes what an outer arm holds.
        for if_region in reversed(collector.branches):
            self._repair(if_region)

        for blocks, target in self.cfg.skipped_by_exits:
            self._repair_skipped_code(blocks, target)

    def _repair_skipped_code(self, blocks: list, target: BasicBlock) -> None:
        """`skip: { for (...) { if (c) { r = 7; break skip; } } r = n + 10; }`: the code behind the loop is one way to
        `target`, like an arm, but no `if` holds it. A reader there that took a value of that code gets the register
        back and the write prints (F-471)."""
        instructions = [i for blk in blocks for i in blk.instructions]
        skipped = set(instructions)
        written: set[int] = set()

        for write in reversed(instructions):
            if write.dest_reg is None or write.value is None or write.dest_reg in written:
                continue

            written.add(write.dest_reg)

            if (
                    not write.definition_used
                    or write.join_read_address < target.address
                    or isinstance(write.value, TRIVIAL_NODE_TYPES)
                    or isinstance(write.value, ThisPlaceholder)
            ):
                continue

            replacement = Identifier(name=f"r{write.dest_reg}")
            self._made.add(id(replacement))
            repoint_references(
                self.cfg, self.graph.root, write.value, replacement,
                min_block_id=min(b.id for b in blocks),
                exclude=skipped,
                register=write.dest_reg,
            )
            self._drop_indexes()
            write.definition_used = False

    def _repair(self, if_region: IfRegion | SwitchRegion) -> None:
        bodies = _arms(if_region)
        other_blocks = {blk for body in bodies for blk in _blocks_of(body)}
        self._leaving = {
            blk for blk in other_blocks if isinstance(blk.terminator, (TerminatorReturn, TerminatorThrow))
        } if isinstance(if_region, SwitchRegion) else set()

        # A `case` that returns or throws merges with nothing: `default: r2 = Error; throw ...` left `r2` to the
        # other cases, and repairing it printed a stray `Error;` (96/2163).
        if isinstance(if_region, SwitchRegion):
            bodies = [body for body in bodies if not _never_completes(body)]

        for body in bodies:
            arm_blocks = _blocks_of(body)

            if not arm_blocks:
                continue

            self._sibling_bodies = [other for other in bodies if other is not body]
            arm_instructions = [i for blk in arm_blocks for i in blk.instructions]
            arm_set = set(arm_instructions)
            # ...nor does a write in a block of a `switch` arm that itself returns or throws.
            left_behind = {i for blk in arm_blocks if blk in self._leaving for i in blk.instructions}

            for write, is_last in _outer_values_first(arm_instructions, left_behind):
                self._repair_write(if_region, write, arm_set, other_blocks, arm_blocks, is_last)

    def _repair_write(self, if_region, write, arm_set, region_blocks, arm_blocks, is_last=False) -> None:
        if write.dest_reg is None or write.value is None:
            return

        if not write.definition_used:
            # The arm's write already prints. A reader after the `if` normally
            # names the register and needs nothing repointed - unless a fold
            # handed it a COPY of the arm's value (`r5 = c ? a : b` folded inside
            # the arm, the `Add` after the `if` repointed to the same ternary):
            # on the path that skips the arm it reads the wrong thing.
            #
            # The OTHER path of the phi still needs its value: the default that
            # was current before the `if` and that the `if`'s own condition may
            # have consumed inline.
            self._reprint_default_for_printed_write(if_region, write, region_blocks)
            self._repoint_copies_of_printed_write(write, arm_set, region_blocks, arm_blocks, is_last)
            self._name_rereads_of_printed_write(if_region, write, region_blocks, is_last)
            return

        # `this` placeholders have no surface syntax; nothing to name.
        if isinstance(write.value, ThisPlaceholder):
            return

        # The code after the `if` names the register (`r2.call(...)`) rather than
        # holding a copy of this value, and this is the write that reaches it on
        # this arm's path: the statement has to print, whatever else inlined the
        # value inside the arm (`r3[12] = y`). Nothing is repointed - the reader
        # already says `rN`.
        if is_last and not has_side_effects(write.value) and self._named_after_the_if(write, region_blocks):
            write.definition_used = False
            self._drop_indexes()
            logger.debug("unfolded merge: r%s written in an arm is named after the if", write.dest_reg)
            # The arm's write prints now, so the path that skips the arm needs
            # the default it left (`r1 = len >= 0` that the `if`'s own test
            # inlined): `r0 = r1` read an unassigned `r1` there (96/12935).
            self._reprint_unprinted_default(if_region, write)
            return

        # The same node object defined by several instructions (constant loads
        # share one literal, a parameter load its `param1`) cannot tell whose
        # value a reader holds. A holder of ANOTHER opcode is a reader (`Mov r11,
        # r5` carrying the arm's value) and is exactly what gets repointed.
        # An object an earlier repair of this pass created (`Identifier r0`
        # handed to every reader it repointed) is shared on purpose.
        if id(write.value) not in self._made and self._shared_value_ends_the_repair(
                if_region, write, region_blocks, arm_blocks
        ):
            return

        # Every path writes the same thing: no phi, the inlined copy is right.
        if _every_path(if_region, lambda body: _always_writes(body, write.dest_reg, write.value)):
            return

        # A write run twice (printed and inlined) would repeat its effect. The
        # repoint below MOVES the effect: the arm prints it and the reader
        # names the register, so it runs once - and only on the path that
        # takes the arm (`x = c ? new A(a) : a`, `AnimatedAddition` 96/5146).
        # Only the arm's last write of the register reaches the reader.
        if has_side_effects(write.value) and not is_last:
            return

        if not self._read_after_the_if(write, region_blocks):
            return

        replacement = Identifier(name=f"r{write.dest_reg}")
        old_value = write.value
        self._made.add(id(replacement))

        # Not a reader in the OTHER arm of an `if` the write sits in: the structural match also
        # finds an identical value there (96/2065 `updateClassComponent`: the mount path's `A && B`
        # is the inner part of the update path's chain, which then read the mount path's `r19`).
        # Two arms cannot run one after the other (outside a loop).
        other_arm = sibling_arm_instructions(self.graph.root, write) | _other_switch_arm_instructions(
            self.graph.root, write)
        # Nor one the write can never reach: the register is unset on that path (96/43 `formatValue`:
        # the same `": " + name` laid out on a second path read `r15`, which only the first path sets).
        # (`false`/`null`/numbers/names are left alone: unrelated flags and registers share them, and the
        # flow cannot tell whose value a loop-carried reader holds, `!r5` read `!false`.)
        reaches = None

        if not isinstance(old_value, TRIVIAL_NODE_TYPES) or isinstance(old_value, StringLiteral):
            reaches = self._reader_reachability(write, strict=isinstance(old_value, StringLiteral))

        self._pinned_feeders = []
        stale_copies = self._copies_after_a_rewrite(write, old_value)

        def reader_value(reader) -> Any:
            if id(reader) in stale_copies:
                return stale_copies[id(reader)]

            if reader in other_arm or (reaches is not None and not reaches(reader)):
                return old_value

            return replacement

        repoint_references(
            self.cfg, self.graph.root, old_value, replacement,
            min_block_id=min(b.id for b in arm_blocks),
            exclude=arm_set,
            reader_value=reader_value if other_arm or reaches is not None or stale_copies else None,
            register=write.dest_reg,
        )

        # A `switch` arm copying a register (`Mov r13, r8`) shares its node with the definition before the
        # `switch`, which looks like a reader and is not one: with nothing renamed, unfolding the write only
        # printed stray `r12.flags;` statements (98/2632).
        unread = isinstance(if_region, SwitchRegion) and not is_held(self.cfg, self.graph.root, replacement)

        # A feeder that kept a computed value (not a bare register now) would print it a second time.
        for feeder, pinned, used in self._pinned_feeders:
            if unread or not isinstance(feeder.value, Identifier):
                feeder.definition_pinned, feeder.definition_used = pinned, used

        self._drop_indexes()

        if unread:
            return

        write.definition_used = False
        logger.debug("unfolded merge: r%s written in one arm is read after the if", write.dest_reg)

        self._reprint_default(if_region, write)

    def _shared_value_ends_the_repair(self, if_region, write, region_blocks, arm_blocks) -> bool:
        """True when `write`'s value node is shared with other instructions and that settles the repair.

        Either the sharing is ambiguous (nothing is repointed) or the readers are `Mov`s of the register and
        are repointed here; False lets the ordinary repair go on."""
        holders = [
            i for b in self.cfg.blocks for i in b.instructions
            if i.value is write.value and i.entry.opcode == write.entry.opcode
        ]

        if len(holders) > 1:
            # The extra holders being `Mov`s that read this register are
            # the readers of the join value; only THEY take the register
            # (a global repoint would also hit every other register the
            # value was copied into). Anything else is ambiguous.
            readers = [i for i in holders if i is not write and self._is_reader_mov_of(i, write)]
            # The `Mov` that handed the write its value (`Mov r13, r10` ...
            # `Mov r14, r13`) holds the same node because the write COPIED
            # it: it is the write's source, not an unrelated owner (96/4846).
            feeders = [i for i in holders if i is not write and self._is_source_mov_of(i, write)]

            # A `Mov` of a reader's register (`Mov r0, r1` after `Mov r1, r2`)
            # holds the same node and reads the register one step on.
            chained = self._chained_reader_movs(readers, holders)

            # The write's own register went out and came back (`Mov r4, r3` ... `Mov r3, r4`).
            round_trip = any(
                self._mov_source_register(i) == write.dest_reg for i in feeders
            )

            round_trip = round_trip and _every_path(if_region, lambda arm: any(
                i.dest_reg == write.dest_reg for b in _blocks_of(arm) for i in b.instructions
            ))

            if len(holders) - len(readers) - len(feeders) - len(chained) > 1 or not (readers or round_trip):
                return True

            # Only the write's own source shares the node (`Mov r4, r3` ... `Mov r3, r4`): nobody reads the
            # join value through a copy, the repair below applies as for any other write.
            if readers:
                self._repoint_reader_movs(write, if_region, region_blocks, arm_blocks, chained)
                return True

        return False

    def _copies_after_a_rewrite(self, write, value) -> dict:
        """Copies of a reader's register (`Mov r11, r7` ... `Mov r13, r11`) that run after
        the join register was written again: the copy holds the join value the reader took,
        and `r7` now names something else (96/5569 `render`: the iterator `IteratorBegin`
        put in `r7`, read as the section-header flag). They read the register they copy
        (`r11`), which therefore has to print: the reader's own `Mov` is kept as a statement.
        Returns `{id(copy): Identifier}`."""
        register = write.dest_reg
        instructions = [i for b in self.cfg.blocks for i in b.instructions]
        holders = [i for i in instructions if i.value is value and i is not write]
        readers = [i for i in holders if self._is_reader_mov_of(i, write)]

        if not readers:
            return {}

        chained = self._chained_reader_movs(readers, holders)
        rewrites = [i.address for i in instructions if i.dest_reg == register and i is not write and i.value is not value]
        found: dict = {}
        sources = readers + chained

        for copy in chained:
            source_register = self._mov_source_register(copy)
            feeders = [i for i in sources if i is not copy and i.dest_reg == source_register and i.address < copy.address]

            if not feeders:
                continue

            feeder = max(feeders, key=lambda i: i.address)

            if not any(feeder.address < address < copy.address for address in rewrites):
                continue

            found[id(copy)] = Identifier(name=f"r{feeder.dest_reg}")
            self._pinned_feeders.append((feeder, feeder.definition_pinned, feeder.definition_used))
            feeder.definition_pinned = True
            feeder.definition_used = False

        return found

    def _default_prints(self, write, region_blocks) -> bool:
        """Is the register assigned on the path that skips the arm? The copy is
        a pure value that needs no register; the register read in its place
        only has one when an earlier definition outside the `if` prints."""
        earlier = [
            i for blk in self.cfg.blocks if blk not in region_blocks for i in blk.instructions
            if i.address < write.address and i.dest_reg == write.dest_reg and i.value is not None
        ]

        if earlier and prints_definition(max(earlier, key=lambda i: i.address)):
            return True

        # The other arms of the same `if` / `switch` are the default when each always writes the register and that
        # write prints (`if (a && b) { r3 = x } else { r3 = new Set() }`: the `&&` used to be an outer `if`, whose
        # else arm was the earlier write, 96/7898).
        def prints_in(sibling) -> bool:
            if not _always_assigns(sibling, write.dest_reg):
                return False

            last = [
                i for blk in _blocks_of(sibling) for i in blk.instructions
                if i.dest_reg == write.dest_reg and i.value is not None
            ]

            return bool(last) and prints_definition(max(last, key=lambda i: i.address))

        return bool(self._sibling_bodies) and all(prints_in(body) for body in self._sibling_bodies)

    def _repoint_copies_of_printed_write(self, write, arm_set, region_blocks, arm_blocks, is_last) -> None:
        """Readers outside the `if` that hold the printed arm write's value
        itself read `rN` instead (see `_repair_write`). Only a pure value that is
        the arm's last write of the register, and only a non-trivial one: a bare
        literal or identifier is shared by unrelated readers."""
        if (
                not is_last
                or isinstance(write.value, ThisPlaceholder)
                or has_side_effects(write.value)
                # A `null` is often read by a condition (`if (r6 === null)`), which no block holds.
                or (not isinstance(write.value, NullLiteral) and not self._read_after_the_if(write, region_blocks))
                or not self._default_prints(write, region_blocks)
        ):
            return

        # A `null` load makes its own node (`python_literal`), so a reader holding THAT node is a reader of this
        # write (98/3490 `r6 = null` in an arm, `null === null` after it) and takes the register like any value.
        if (
                isinstance(write.value, TRIVIAL_NODE_TYPES) and not isinstance(write.value, NullLiteral)
                and not self._is_own_literal(write)
        ):
            self._repoint_movs_of_printed_write(write, arm_blocks, region_blocks)
            self._repoint_alias_readers_of_printed_write(write, arm_blocks, region_blocks)
            return

        # Only readers OUTSIDE the `if`: the sibling arm holds the very same value
        # object (`guard.call(.., r0.message)` next to `r18 = r0.message`) and runs
        # on a path where the register was never written.
        #
        # And only readers the write can reach: the register is never set on any other path
        # (96/1595 `deepDiffer`: the loop's `r17 = r6` made `r6 != null` in another branch
        # print `r17 != null`, a register nothing had set there).
        register = Identifier(name=f"r{write.dest_reg}")
        reaches = self._reader_reachability(write)

        def reader_value(reader) -> Any:
            return register if reaches is None or reaches(reader) else write.value

        repoint_references(
            self.cfg, self.graph.root, write.value, register,
            min_block_id=min(b.id for b in arm_blocks),
            exclude={i for blk in region_blocks for i in blk.instructions},
            structural=False, reader_value=reader_value, register=write.dest_reg,
        )

        self._drop_indexes()
        logger.debug("unfolded merge: copies of printed r%s after the if read the register", write.dest_reg)

    def _is_own_literal(self, write) -> bool:
        """A constant load that made its own node: whoever holds that node read this write (`[r4]` printed
        `[true]`, F-432). A `Mov` of the register carries the node on and does not count."""
        if not isinstance(write.value, Literal) or not write.entry.opcode.startswith("LoadConst"):
            return False

        return all(
            i is write or i.entry.opcode in ("Mov", "MovLong")
            for blk in self.cfg.blocks for i in blk.instructions if i.value is write.value
        )

    def _name_rereads_of_printed_write(self, if_region, write, region_blocks, is_last) -> None:
        """A second read after the join got its own copy of the arm's literal or name
        (`OpcodeResult.reread_copies`). No fold took this arm, so the register holds the arm's value or the
        earlier one and the copy reads it (`if (p) d = p; g(d) + d` printed the second `d` as `p`, F-431)."""
        if not write.reread_copies or not is_last or not self._default_prints(write, region_blocks):
            return

        if _every_path(if_region, lambda body: _always_writes(body, write.dest_reg, write.value)):
            return

        name = Identifier(name=f"r{write.dest_reg}")
        reaches = self._reader_reachability(write)
        inside = {i for blk in region_blocks for i in blk.instructions}

        for duplicate in write.reread_copies:
            holders = [
                i for blk in self.cfg.blocks for i in blk.instructions
                if (i.value is not None and _mentions_node(i.value, duplicate))
                or (i.statement is not None and _mentions_node(i.statement, duplicate))
            ]

            if all(i not in inside and (reaches is None or reaches(i)) for i in holders):
                self.cfg.reread_repoints.append((duplicate, name))

    def _reader_reachability(self, write, strict: bool = False) -> Any:
        """A predicate: can `write` run before this instruction? None when the flow is unknown."""
        if self._snapshot is None:
            return None

        successors = {block_id: list(succ) + self._snapshot.handlers.get(block_id, []) for block_id, succ, _ in
                      self._snapshot.blocks}
        block_of = {i: block_id for block_id, _, instructions in self._snapshot.blocks for i in instructions}
        origin = block_of.get(write)

        if origin is None:
            return None

        reachable = {origin}
        todo = [origin]

        while todo:
            for successor in successors.get(todo.pop(), ()):
                if successor not in reachable:
                    reachable.add(successor)
                    todo.append(successor)

        # A COPY of a tail (made after the snapshot) is as reachable as the original it was cut from, which
        # the address tells; an instruction with no original at all is read as reachable.
        by_address: dict[int, list[int]] = {}

        for block_id, _, instructions in self._snapshot.blocks:
            for i in instructions:
                by_address.setdefault(i.address, []).append(block_id)

        # A shared literal (`false`, `": "`) says little about which write a reader holds, and the snapshot's
        # edges miss the `finally` paths: a reader is only cut off from it when the flow as it stands now
        # agrees (a loop flag `!r5` read `!false`).
        now = {id(i): blk for blk in self.cfg.blocks for i in blk.instructions}
        start = now.get(id(write))
        ahead: set[int] = set()

        if strict and start is not None:
            todo = [start]

            while todo:
                for successor in todo.pop().successors:
                    if id(successor) not in ahead:
                        ahead.add(id(successor))
                        todo.append(successor)

        def on_a_cycle(block) -> bool:
            # a loop carries a write round to every reader in it, whatever the edges the snapshot kept
            seen: set[int] = set()
            todo = list(block.successors)

            while todo:
                nxt = todo.pop()

                if nxt is block:
                    return True

                if id(nxt) not in seen:
                    seen.add(id(nxt))
                    todo.extend(nxt.successors)

            return False

        def reachable_reader(reader) -> bool:
            if reader in block_of:
                if block_of[reader] in reachable or not strict or start is None:
                    return block_of[reader] in reachable

                home = now.get(id(reader))

                return home is None or home is start or id(home) in ahead or on_a_cycle(home)

            homes = by_address.get(reader.address)

            if not homes or any(home in reachable for home in homes):
                return True

            if not strict or start is None:
                return False

            home = now.get(id(reader))

            return home is None or home is start or id(home) in ahead

        return reachable_reader

    _MOV_SOURCE_RE = re.compile(r"Reg(?:8|32):\s*\d+,\s*Reg(?:8|32):\s*(\d+)")

    def _chained_reader_movs(self, readers, holders) -> list:
        """`Mov`s among `holders` that copy (transitively) a reader's register."""
        found: list = []
        # register -> address of the copy that put the reader's value in it. Only a
        # `Mov` that runs AFTER that copy reads it (in a loop, an earlier one
        # reads the previous iteration's register: `Mov r13, r10` before
        # `Mov r10, r14`, 96/4846).
        sources = {i.dest_reg: i.address for i in readers}

        grew = True
        while grew:
            grew = False

            for i in holders:
                if i in readers or i in found or i.entry.opcode not in ("Mov", "MovLong"):
                    continue

                source = self._MOV_SOURCE_RE.match(i.entry.args)

                if source is not None and sources.get(int(source.group(1)), i.address) < i.address:
                    found.append(i)
                    sources[i.dest_reg] = i.address
                    grew = True

        return found

    def _repoint_reader_movs(self, write, if_region, region_blocks, arm_blocks, chained=()) -> None:
        if (not isinstance(write.value, (*TRIVIAL_NODE_TYPES, ConditionalExpression)) or has_side_effects(write.value)
                or not self._read_after_the_if(write, region_blocks)):
            return

        self._repoint_movs_of_printed_write(write, arm_blocks, region_blocks)

        # A copy of a reader's register reads that register, not the arm's value.
        for instruction in chained:
            instruction.value = Identifier(name=f"r{self._mov_source_register(instruction)}")

        self._drop_indexes()
        write.definition_used = False
        logger.debug("unfolded merge: r%s read by Mov after the if", write.dest_reg)
        self._reprint_default(if_region, write)

    @staticmethod
    def _blocks_of(region) -> list:
        collector = _BlockCollector()
        collector.visit(region)

        return collector.blocks

    def _is_reader_mov_of(self, instruction, write) -> bool:
        """A `Mov rX, rN` (X != N) holding the write's value is its reader."""
        if instruction is write or instruction.dest_reg == write.dest_reg:
            return False

        if instruction.entry.opcode not in ("Mov", "MovLong"):
            return False

        # A copy that runs BEFORE the write (`Mov r4, r3` at the top, then `Mov r3, r4` in an arm: both hold the
        # parameter's node) read what the register held then, not the arm's value (96/6763: `r3 = r4`).
        if instruction.address < write.address:
            return False

        source = self._MOV_SOURCE_RE.match(instruction.entry.args)

        return source is not None and int(source.group(1)) == write.dest_reg

    def _is_source_mov_of(self, instruction, write) -> bool:
        """`instruction` is a `Mov` that wrote the register `write` (a `Mov`)
        copies from."""
        if write.entry.opcode not in ("Mov", "MovLong") or instruction.entry.opcode not in ("Mov", "MovLong"):
            return False

        source = self._MOV_SOURCE_RE.match(write.entry.args)

        return source is not None and instruction.dest_reg == int(source.group(1))

    def _repoint_movs_of_printed_write(self, write, arm_blocks, region_blocks) -> None:
        """A bare identifier/literal is shared by unrelated readers, so only a
        `Mov` that reads this very register and holds the arm's value takes the
        register: `r3 = 2; if (c) { r3 = r4 }; r8 = r3` printed `r8 = r4`."""
        inside = {i for blk in region_blocks for i in blk.instructions}
        minimum = min(b.id for b in arm_blocks)
        changed = False

        for block in self.cfg.blocks:
            if block.id < minimum:
                continue

            for instruction in block.instructions:
                if instruction in inside or instruction.value is not write.value:
                    continue

                if instruction.entry.opcode not in ("Mov", "MovLong"):
                    continue

                source = self._MOV_SOURCE_RE.match(instruction.entry.args)

                if source is None or int(source.group(1)) != write.dest_reg:
                    continue

                instruction.value = Identifier(name=f"r{write.dest_reg}")
                changed = True

        if changed:
            self._drop_indexes()
            logger.debug("unfolded merge: Mov of printed r%s after the if reads the register", write.dest_reg)

    _REGISTER_NAME_RE = re.compile(r"r\d+")
    _OPERAND_REGISTER_RE = re.compile(r"Reg(?:8|32):\s*(\d+)")

    def _repoint_alias_readers_of_printed_write(self, write, arm_blocks, region_blocks) -> None:
        """`Mov r2, r4` printed in an arm (`r2 = r4`) hands the register alias `r4`
        to whatever reads `r2` next - a store (`r0.baseState = r2`), a call
        argument. Read after the `if` that is the arm's value alone, and on the
        paths that skip the arm `r2` holds something else (`useReducer` 96/2215).

        The readers are found by the bytecode, not by the node they hold: every
        read of the alias gets a copy of its own, and a node shared between
        several arms' writes cannot say whose it is. An instruction that has
        this register as an operand, runs before the register is written again
        and does not also read the alias's own register (that `r4` could be a
        genuine read of it) reads the register."""
        value = write.value

        if not isinstance(value, Identifier) or not self._REGISTER_NAME_RE.fullmatch(value.name):
            return

        if value.name == f"r{write.dest_reg}":
            return

        source = int(value.name[1:])
        inside = {i for blk in region_blocks for i in blk.instructions}

        # The alias travels on through copies (`Mov r18, r17` hands `r17`'s value
        # to `r18`), and a reader of THAT copy reads `r18`, not this register. Only
        # what runs before this register is written again can be its reader.
        limit = min(
            (
                i.address for blk in self.cfg.blocks for i in blk.instructions
                if i.address > write.address and i.dest_reg == write.dest_reg and i not in inside
                   and i.value is not None
            ),
            default=None,
        )

        replacement = Identifier(name=f"r{write.dest_reg}")
        minimum = min(b.id for b in arm_blocks)
        changed = False

        for block in self.cfg.blocks:
            if block.id < minimum:
                continue

            for instruction in block.instructions:
                if (
                        instruction in inside
                        or instruction.address <= write.address
                        or (limit is not None and instruction.address >= limit)
                        or instruction.dest_reg == write.dest_reg
                ):
                    continue

                operands = {int(n) for n in self._OPERAND_REGISTER_RE.findall(instruction.entry.args)}

                if write.dest_reg not in operands or source in operands:
                    continue

                if instruction.value is not None:
                    new_value = substitute_register(instruction.value, value.name, replacement)

                    if new_value is not instruction.value:
                        instruction.value = new_value
                        changed = True

                if instruction.statement is not None:
                    new_statement = substitute_register(instruction.statement, value.name, replacement)

                    if new_statement is not instruction.statement:
                        instruction.statement = new_statement
                        changed = True

        if changed:
            self._drop_indexes()
            logger.debug("unfolded merge: readers of the alias of printed r%s after the if read the register",
                         write.dest_reg)

    def _named_after_the_if(self, write, region_blocks) -> bool:
        """Does code after the `if` read `write`'s register BY NAME, before
        anything writes it again?"""
        # What the arm's blocks end at and which tail copies it cannot reach do not depend on the write: one
        # `_repair` hands the same `region_blocks` set to every write of an arm, so they are worked out once
        # (the scan over every instruction of the arm per write was 2.8 s of 9.3 s in `UnfoldedMergeRepairPass`).
        cached = self._after_the_if_cache

        if cached is None or cached[0] is not region_blocks:
            cached = self._after_the_if_cache = (region_blocks, *self._arm_end_and_cut_off(region_blocks))

        _, arm_end, cut_off = cached
        end = write.address if arm_end is None else arm_end

        if self._read_index is None:
            self._read_index = RegisterReadIndex(self.cfg, self.graph.root)

        read_index = self._read_index
        assert read_index is not None

        return read_index.reads(write.dest_reg, end, ignore_blocks=(*region_blocks, *cut_off))

    @classmethod
    def _mov_source_register(cls, instruction) -> int:
        """The register a `Mov` reads; callers only pass instructions that were selected as `Mov`s."""
        match = cls._MOV_SOURCE_RE.match(instruction.entry.args)

        if match is None:
            raise ValueError(f"not a `Mov` with a register source: {instruction.entry.args!r}")

        return int(match.group(1))

    def _arm_end_and_cut_off(self, region_blocks) -> tuple[Any, Any]:
        """The last instruction address of the arm (`None` when it holds none) and the tail copies it cannot reach."""
        # A `catch` laid out behind the code after the `if` (a `try` inside the arm: 98/2676, 96/9338) is not
        # where the arm ends: its blocks sit at higher addresses than the reader, which would never be "after".
        handlers = set()
        stack = [h["handler_block"] for h in self.cfg.exception_handlers if h.get("handler_block") in region_blocks]

        while stack:
            blk = stack.pop()

            if blk in handlers:
                continue
            handlers.add(blk)
            stack.extend(nxt for nxt in blk.successors if nxt in region_blocks)

        # Nor is a `case` that returns: its block is often laid out behind the code after the `switch` (F-430).
        end = max(
            (
                i.address for blk in region_blocks if blk not in handlers and blk not in self._leaving
                for i in blk.instructions
            ),
            default=None,
        )

        # A COPY of a tail (SharedTailDuplicationCfgPass) keeps its original's instruction addresses, so the
        # copy on the other path reads `r3` "after" this arm by address. Only what the arm can reach reads
        # its value (98/8193: the copy's `r1 = r3` kept the original's `r1 = r3` from being repointed).
        cut_off = ()

        if self._tail_copies is None:
            self._tail_copies = tuple(b for b in self.cfg.blocks if getattr(b, "tail_copy", False))

        if self._tail_copies:
            reachable = set(region_blocks)
            todo = list(region_blocks)

            while todo:
                block = todo.pop()

                for successor in [*block.successors, *self._snapshot_handlers(block)]:
                    if successor not in reachable:
                        reachable.add(successor)
                        todo.append(successor)

            cut_off = tuple(b for b in self._tail_copies if b not in reachable)

        return end, cut_off

    def _snapshot_handlers(self, block) -> list:
        """The catch entries a block of a try range can run into (edges the CFG does not carry)."""
        return [
            handler["handler_block"] for handler in self.cfg.exception_handlers
            if block in handler.get("try_blocks", ()) and handler.get("handler_block") is not None
        ]

    def _reprint_default_for_printed_write(self, if_region, write, region_blocks) -> None:
        """`rN = d; if (c) { rN = v }; ...rN...` where `rN = v` prints: when `c`
        keeps the arm from running, the code after the `if` reads `d`, so
        `rN = d` has to print. It does not when the `if`'s condition inlined
        `d` (a constant compared against) and flagged it `definition_used`.

        Left alone when every path through the `if` writes the register (no
        path keeps the default), when nothing after the `if` names it, and
        when the default already prints."""
        if isinstance(write.value, ThisPlaceholder):
            return

        if not self._named_after_the_if(write, region_blocks):
            return

        self._reprint_unprinted_default(if_region, write)

    def _holders(self) -> dict[int, set]:
        """id(node) -> the blocks holding that node in a value, statement or
        terminator. Built once; dropped after a repair rewrites nodes."""
        if self._index is None:
            index: dict[int, set] = {}

            def walk(node, block) -> None:
                index.setdefault(id(node), set()).add(block)

                for child in node.children:
                    if isinstance(child, Node):
                        walk(child, block)

            for block in self.cfg.blocks:
                for instr in block.instructions:
                    for held in (instr.value, instr.statement, instr.terminator):
                        if isinstance(held, Node):
                            walk(held, block)

                if isinstance(block.terminator, Node):
                    walk(block.terminator, block)

            self._index = index

        return self._index

    def _read_after_the_if(self, write, region_blocks) -> bool:
        """Is a copy of `write.value` held by something outside the `if`?"""
        holders = self._holders().get(id(write.value), ())

        return any(block not in region_blocks for block in holders)

    def _fold_holder(self, definitions) -> Any:
        """The latest of `definitions`, unless a fold took its block out of the tree and put its value into an
        earlier one that still prints: `r5 = p2 !== undefined ? p2 : true` lives on the parameter load, the folded
        arm's `r5 = true` behind it (99/6342 `useDeprecated`). Any other earlier definition is stale, and stays
        unprinted."""
        latest = max(definitions, key=lambda i: i.address)
        live = {i for blk in _blocks_of(self.graph.root) for i in blk.instructions}

        if latest in live:
            return latest

        holders = [
            i for i in definitions
            if i in live and isinstance(i.value, Node) and any(node is latest.value for node in i.value.walk())
        ]

        return max(holders, key=lambda i: i.address) if holders else latest

    def _reprint_default(self, if_region, write) -> None:
        """Print the definition that was current before the `if` (the other
        path of the phi), unless something else still consumes it inline."""
        head = [
            i for blk in self.cfg.blocks for i in blk.instructions
            if i.address < write.address and i.dest_reg == write.dest_reg
               and i.definition_used and i.value is not None
        ]

        if not head:
            return

        default = self._fold_holder(head)

        if isinstance(default.value, ThisPlaceholder):
            return

        # A parameter load (`r1 = param1`) shares its `param1` node with every
        # other reader of the parameter, so "is something else still holding
        # it" is always yes and `reclaim_definition` never prints it: the
        # skipping path then reads an `r1` nothing assigned. Print it - unless
        # every path overwrites the register anyway.
        if default.entry.opcode.startswith("LoadParam"):
            if not _every_path(if_region, lambda body: _always_assigns(body, write.dest_reg)):
                default.definition_used = False
                self._drop_indexes()

            return

        region_blocks = {blk for body in _arms(if_region) for blk in _blocks_of(body)}

        if reclaim_definition(
                self.cfg, self.graph.root, default, default.value, write,
                ignore_blocks=region_blocks,
                ignore_regions={if_region},
        ):
            return

        # A literal or a plain name a test consumed (`r5 = -1; if (i === r5) ...; if (next) { r5 = 1 }; i + r5`):
        # the test keeps its copy, and the path that skips the arm needs the register assigned (F-429).
        if isinstance(default.value, TRIVIAL_NODE_TYPES):
            if self._named_after_the_if(write, region_blocks):
                self._reprint_unprinted_default(if_region, write)
                self._drop_indexes()

            return

        # Still held by something else - the `if`'s own condition, as a rule
        # (`r0 = this.context; if (r0) { r0 = x }; return !!r0`). A pure value
        # is free to evaluate twice, and the path that skips the arm reads
        # the register.
        if (
                not has_side_effects(default.value)
                and not isinstance(write.value, TRIVIAL_NODE_TYPES)
                and self._condition_holds(if_region, default.value)
        ):
            default.definition_used = False

    @staticmethod
    def _condition_holds(if_region, value) -> bool:
        """Is `value` (this very node) part of the `if`'s own condition, or of a `switch`'s tests?"""
        if isinstance(if_region, SwitchRegion):
            tests = [if_region.discriminant, *(test for case in if_region.cases for test in case.tests)]
        else:
            tests = [if_region.condition]

        return any(node is value for test in tests if isinstance(test, Node) for node in test.walk())

    def _reprint_reaching_literals(self, write, region_blocks) -> None:
        """Print the literal definitions of `write`'s register that only a test consumed and that are still live
        where the arms of its region join. In a run of `if`s the latest definition sits in the previous arm and
        prints, while the value from before the first `if`, inlined into that `if`'s own test
        (`d = 1; if (x === 1) d = 2;`), is what is left when no arm runs.

        The walk starts behind the arms and every write ends its path: a definition each arm overwrites does not
        get there (`case 1:` of `d = 2; switch (x) { case 1: d = 3; ...` must not bring back an older `d`)."""
        if self._snapshot is None:
            return

        successors = {
            block_id: succ + self._snapshot.handlers.get(block_id, []) for block_id, succ, _ in self._snapshot.blocks
        }
        predecessors: dict[int, list[int]] = {}

        for block_id, succ in successors.items():
            for successor in succ:
                predecessors.setdefault(successor, []).append(block_id)

        instructions_of = {block_id: instructions for block_id, _, instructions in self._snapshot.blocks}
        inside = {i for blk in region_blocks for i in blk.instructions}
        arms = {block_id for block_id, instructions in instructions_of.items() if inside.intersection(instructions)}
        joins = {successor for block_id in arms for successor in successors[block_id] if successor not in arms}
        todo = [block_id for join in joins for block_id in predecessors[join]]
        seen: set[int] = set()

        while todo:
            block_id = todo.pop()

            if block_id in seen:
                continue

            seen.add(block_id)
            definition = next(
                (i for i in reversed(instructions_of[block_id]) if i.dest_reg == write.dest_reg), None,
            )

            if definition is None:
                todo.extend(predecessors.get(block_id, ()))
            elif (
                    definition not in inside
                    and definition.definition_used
                    and isinstance(definition.value, TRIVIAL_NODE_TYPES)
                    and not isinstance(definition.value, (Identifier, ThisPlaceholder))
                    and self._only_a_test_consumed(definition)
            ):
                definition.definition_used = False
                self._drop_indexes()

    def _only_a_test_consumed(self, definition) -> bool:
        """Is the value `definition` loaded held by an `if` or `switch` test and by no expression? One that an
        expression inlined must stay where it was inlined: `r4 = a.routes; r4 = 1; r3 = r4.length - 1` overwrites what the
        `length` reads (96/7493)."""
        value = definition.value

        def holds(node) -> bool:
            return isinstance(node, Node) and any(found is value for found in node.walk())

        branches = _BranchCollector()
        branches.visit(self.graph.root)

        def in_a_test(node) -> bool:
            return any(self._condition_holds(region, node) for region in branches.branches)

        for block in self.cfg.blocks:
            for instruction in block.instructions:
                # Constant loads of one value share the node: another load of it is not a reader.
                if instruction.value is value and instruction.entry.opcode.startswith("LoadConst"):
                    continue

                # The comparison a jump tests (`r1 = param1 > r0`, `if (r1)`) is the test itself.
                if instruction.definition_used and in_a_test(instruction.value):
                    continue

                if holds(instruction.value) or holds(instruction.statement):
                    return False

        return in_a_test(value)

    def _reprint_unprinted_default(self, if_region, write) -> None:
        """The definition that was current before the `if` - for an arm write
        that already prints - when nothing prints it.

        That is the LATEST earlier definition of the register outside the `if`:
        when it already prints there is nothing to do - an older definition
        that happens to be unprinted is dead, and printing it would add a
        statement nothing reads. Nothing is repointed on this path, so a
        condition that inlined the default keeps its copy; only the path that
        skips the arm needs the register assigned."""
        # Every path through the `if` writes the register: no path keeps the
        # default, so it is dead.
        if _every_path(if_region, lambda body: _always_assigns(body, write.dest_reg)):
            return

        region_blocks = {blk for body in _arms(if_region) for blk in _blocks_of(body)}
        self._reprint_reaching_literals(write, region_blocks)

        earlier = [
            i for blk in self.cfg.blocks if blk not in region_blocks for i in blk.instructions
            if i.address < write.address and i.dest_reg == write.dest_reg and i.value is not None
        ]

        if not earlier:
            return

        default = self._fold_holder(earlier)

        if not default.definition_used or isinstance(default.value, ThisPlaceholder):
            return

        # A literal or a plain name is free to evaluate twice, so printing it as
        # well as leaving the copies other readers hold cannot change anything;
        # `reclaim_definition` would refuse because the condition it was folded
        # into (`r4 = param1 > 100`) still holds the very same node.
        if isinstance(default.value, TRIVIAL_NODE_TYPES):
            default.definition_used = False
            return

        reclaim_definition(
            self.cfg, self.graph.root, default, default.value, write,
            ignore_blocks=region_blocks,
            ignore_regions={if_region},
        )
