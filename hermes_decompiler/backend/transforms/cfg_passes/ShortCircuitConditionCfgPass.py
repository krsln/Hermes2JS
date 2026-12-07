from __future__ import annotations

from typing import Any, cast

import copy
import dataclasses
import re

from hermes_decompiler.backend.transforms.cfg_passes._instruction_clone import clone_instruction
from hermes_decompiler.backend.analysis.cfg import BasicBlock, CFG
from hermes_decompiler.core.Exceptions import StructurerInvariantError
from hermes_decompiler.ir import LogicalOperator, Node
from hermes_decompiler.ir.Operators import AssignmentOperator, BinaryOperator
from hermes_decompiler.ir.expressions import (
    AssignmentExpression, BinaryExpression, CallExpression, Identifier, Literal, MemberExpression, UndefinedLiteral,
)
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch, TerminatorJump
from hermes_decompiler.backend.transforms.shared import (
    negate_condition, TRIVIAL_NODE_TYPES, has_side_effects, keep_call_this_unbound, substitute_register,
    is_dead_on_entry, mentions_register, reads_operand, OPERAND_REGISTER_RE,
)


class ShortCircuitConditionCfgPass:
    """Collapses pure control-flow short-circuit condition chains.

    This pass runs before RegionGraph and IfStructurer and recognizes
    control-flow-only `&&` / `||` expressions lowered into multiple
    conditional test blocks that share a branch target::
        if (a) goto T; if (!a) goto ELSE;
        if (b) goto T; if (!b) goto ELSE;
        ... ...
    The exact source operator is already reflected in the polarity of
    the individual conditions. For example, JmpTrue and JmpFalse may
    negate operands as required by the original short-circuit expression.
    At the CFG level, this pass therefore only needs to recognize a chain
    of single-purpose test blocks whose conditional branches share the
    same target, then combine their conditions into one logical expression.

    This allows source constructs such as `a || b` to be represented as
    one structured condition rather than multiple independent branches.
    Without this normalization, the shared target may have multiple
    predecessors, causing IfStructurer's single-entry validation to reject
    what was originally a single source-level condition. After the chain
    is merged, the shared target has one predecessor and can be structured
    normally.

    This pass handles only control-flow conditions. Value-producing
    short-circuit expressions, such as ``const x = a || b;``
    are handled later by `region_passes.BooleanChainRegionPass`. The two
    passes operate on intentionally disjoint inputs: this pass only merges
    pure test blocks, while BooleanChainRegionPass handles blocks that
    participate in value-producing assignments. Re-check this separation
    before loosening `_is_pure_test_block`.

    The pass must run after `cfg.compute_loops()` so loop blocks can be
    excluded from merging. Loop rotation may duplicate the same source
    condition into separate guard and continue-test blocks that resemble
    a short-circuit chain but must remain structurally distinct.

    It must also run before ``RegionGraph`` is constructed.
    """

    def __init__(self, cfg: CFG) -> None:
        self.cfg = cfg

        if cfg.loop_analysis is None:
            raise ValueError("ShortCircuitConditionCfgPass needs the CFG's loop analysis")

        self._loops = cfg.loop_analysis.loops
        self._loop_blocks = self._collect_loop_blocks(cfg)
        self._loop_headers = frozenset(loop.header for loop in self._loops.values())
        self._loop_members = frozenset(
            b for loop in self._loops.values() for b in loop.members
        )

    @staticmethod
    def _collect_loop_blocks(cfg: CFG) -> frozenset[BasicBlock]:
        """Return every block that belongs to a discovered loop."""

        loop_analysis = cfg.loop_analysis

        if loop_analysis is None:
            raise StructurerInvariantError(
                "Loop analysis must be computed before "
                "ShortCircuitConditionCfgPass."
            )

        blocks: set[BasicBlock] = set()

        # The header's and the latches' tests are the loop's own; the tests inside its body fold like
        # any others (96/11027: `if (!a || typeof a !== "object") { init }` inside a `for-in`).
        for loop in loop_analysis.loops.values():
            # A bottom-tested loop (its latch carries the test) whose header's branch stays inside the loop
            # holds an ordinary in-body `if` there (96/15065: `if (i === 1 && j === 1) break outer;` at the
            # top of the inner body): that one folds like any other.
            ordinary_header = (
                    isinstance(loop.header.terminator, TerminatorConditionalBranch)
                    and all(s in loop.members for s in loop.header.successors)
                    and any(isinstance(l.terminator, TerminatorConditionalBranch) for l in loop.latches)
                    and loop.header not in loop.latches
            )

            if not ordinary_header:
                blocks.add(loop.header)

            blocks.update(loop.latches)

        return frozenset(blocks)

    def _crossed_test_inside_the_loop(self, block, successor, branch) -> bool:
        """`if (0 === t) goto A; if (11 !== t && 15 !== t) goto END; A:` in a loop body (98/2658): the first test falls
        into a second one whose fall-through is the first one's target, and no target of either leaves the loop, so
        neither test is the loop's own condition: they are one `||` inside the body, whatever block is the header."""
        if successor is None or not isinstance(successor.terminator, TerminatorConditionalBranch):
            return False

        if not self._falls_into(successor, branch.target) or successor.terminator.target <= successor.address:
            return False

        by_address = {b.address: b for b in self.cfg.blocks}
        targets = [by_address.get(branch.target), by_address.get(successor.terminator.target)]

        if any(t is None for t in targets):
            return False

        loops = [
            loop for loop in self._loops.values()
            if loop.header is block or block in loop.members
        ]

        return bool(loops) and all(
            all(t is loop.header or t in loop.members for t in targets) and successor in loop.members
            for loop in loops
        )

    def _both_tests_leave_the_loop(self, block, successor, branch) -> bool:
        """`if (a) break-to-X; if (b) break-to-X;` inside a loop body.

        Two tests that jump out of every loop they sit in, to the one block
        outside (`if (tag === 24 || tag === 3) { found }`), are an ordinary `||`;
        the loop's own latch/continue tests are never like that.
        """
        if successor is None or not isinstance(successor.terminator, TerminatorConditionalBranch):
            return False

        if successor.terminator.target != branch.target or branch.target <= successor.address:
            return False

        target = next((b for b in self.cfg.blocks if b.address == branch.target), None)

        if target is None:
            return False

        for loop in self._loops.values():
            inside = loop.header is block or block in loop.members or loop.header is successor or successor in loop.members

            if inside and (target is loop.header or target in loop.members):
                return False

        return True

    def run(self) -> None:
        self._created = False

        while self._merge_one_pass():
            pass

        if self._created:
            # An edge block the analyses have not seen: dominance is asked about it.
            self.cfg.compute_dominators()
            self.cfg.compute_post_dominators()

    def _merge_one_pass(self) -> bool:
        """Find and merge the first eligible (block, fallthrough) pair.

        Returns True if a merge happened (caller should re-scan, since
        merging can expose further chains: a||b||c merges pairwise).
        """

        for block in self.cfg.blocks:
            next_block = self._fallthrough(block)
            constants = [
                i for i in (next_block.instructions if next_block is not None else ())
                if i.terminator is None and i.dest_reg is not None and isinstance(i.value, Literal)
            ]
            merged = self._try_merge(block)

            if merged:
                if next_block is not None and next_block not in self.cfg.blocks:
                    self._remember_dropped_constants(constants)

                return True

        return False

    def _remember_dropped_constants(self, constants: list) -> None:
        """The constants a merged-away block loaded (`r1 = undefined` for `p === undefined`): the test took the value,
        but a `return r1` past it still names the register. `ReturnValueResolutionPass` finds the value here when no
        block of the flow has it any more (99/5563)."""
        self.cfg.__dict__.setdefault("dropped_constants", []).extend(constants)

    def _try_merge(self, block: BasicBlock) -> bool:

        branch = block.terminator

        if not isinstance(branch, TerminatorConditionalBranch):
            return False

        successor = self._fallthrough(block)

        if (
                block in self._loop_blocks
                and not self._both_tests_leave_the_loop(block, successor, branch)
                and not self._crossed_test_inside_the_loop(block, successor, branch)
        ):
            # Loop header/latch/member - never fold its condition into
            # or out of another block. See _collect_loop_blocks.
            return False

        if successor is None:
            return False

        if successor in self._loop_blocks and not self._both_tests_leave_the_loop(block, successor, branch):
            return False

        if branch.target <= block.address:
            # Backward branch = loop latch/continue test, never a
            # short-circuit && / || chain (those only ever jump
            # forward toward a merge point). Must not touch these -
            # loop structuring / LoopConditionExtractor needs the
            # original per-iteration test blocks intact.
            return False

        # Inside a loop body the tests of a `case` chain stay separate when they jump to different
        # places: SwitchStructurer wants them (98/2211 `processTransformOrigin` lost its `switch` to a
        # crossed fold), and so do labels that share a body while another case follows. Two tests to the same
        # place with nothing else after them are an ordinary `||` (96/2026: `24 === a || 3 === a`).
        if (
                block in self._loop_members
                and isinstance(successor.terminator, TerminatorConditionalBranch)
                and self._is_case_test(successor.terminator.condition, branch.condition)
                # The same register is not the same value when the second block loads it again
                # (98/2621: `r20 = r21.tag; if (22 !== r20)` then `r20 = r21.memoizedState; if (null !== r20)`).
                and not self._reloads_the_subject(successor, branch.condition)
                # The second test falls into the first one's target: `0 === t || 11 === t || 15 === t` lowered as
                # `if (0 === t) goto A; if (11 === t) goto A; if (15 !== t) goto END; A:`, the crossed form; no
                # `switch` has a body that a later test's fall-through enters (98/2658).
                and not self._falls_into(successor, branch.target)
                and (
                successor.terminator.target != branch.target
                or self._case_chain_has_another_body(block, successor, branch.target)
        )
        ):
            return False

        pure = self._is_pure_test_block(successor)

        if not pure and not self._is_inlined_setup_block(successor) and not self._is_pure_setup_block(successor):
            # Has real work in it (side effects) - not just a test,
            # can't be folded into block's condition.
            return False

        if list(successor.predecessors) != [block]:
            # Reached from somewhere other than block's fallthrough -
            # not part of the same short-circuit chain.
            return False

        next_branch = successor.terminator

        if not isinstance(next_branch, TerminatorConditionalBranch):
            return False

        if next_branch.target <= successor.address:
            # Same reasoning as the guard on `branch` above - a
            # backward second test means this is loop machinery, not
            # a short-circuit chain, even if the target happens to
            # coincide with branch.target.
            return False

        if (
                next_branch.target == branch.target
                and not pure
                # A constant comparison behind inlined setup is a link of a `case` chain:
                # SwitchStructurer wants those as separate tests. A plain value
                # (`a || b || c` over parameters) is one condition.
                and not (
                self._is_inlined_setup_block(successor)
                and self._is_case_test(next_branch.condition, branch.condition)
                and self._case_chain_has_another_body(block, successor, branch.target))
        ):
            # `a || (r2 = f; b)` with a pure `f`: the test takes the value.
            exits = [s for s in (self._arm_of(block, branch), self._fallthrough(successor)) if s is not None]

            # A constant the second test loads and the code after both tests reads
            # (`r3 = null; if (a === r3) goto R;` ... `b === r3`): the test takes the
            # value, the fall-through gets its own copy of the load (96/1139).
            constants = (
                self._constants_for_the_end_edge(successor, exits[0], exits[1], [])
                if len(exits) == 2 else []
            )
            folded = (
                self._fold_pure_setup(successor, next_branch.condition, exits, rematerialized=constants)
                if len(exits) == 2 else None
            )

            if folded is None:
                return False

            self._merge(block, successor, next_branch, folded, rematerialize=constants)
            return True

        if next_branch.target != branch.target or not pure:
            # Different targets: not a same-target chain. It can still be the
            # crossed form (see `_try_merge_crossed`).
            return self._try_merge_crossed(block, successor, next_branch)

        self._merge(block, successor, next_branch)
        return True

    def _try_merge_crossed(self, block, successor, next_branch) -> bool:
        """`if (!a || b) { A } END` compiles to

            X: if (!a) goto A          (first jump lands on the second
            Y: if (b') goto END         test's fall-through)
            A: ...

        `END` is reached exactly when X's test fails and Y's holds, so the
        two blocks are one test `!c1 && c2` jumping to `END`, falling through
        to `A`. The tests may have been given their constants as setup
        (`r3 = "px"; if (r4 !== r3)`) that the condition already inlined.
        """
        branch = block.terminator
        fall_through = self._fallthrough(successor)

        if fall_through is None or fall_through.address != branch.target:
            return False

        second = next_branch.condition
        arm = self._arm_of(block, branch)
        end_block = next((x for x in successor.successors if x.address == next_branch.target), None)
        sunk: list = []
        already: list = []

        if not self._is_inlined_setup_block(successor):
            if end_block is None or arm in self._loop_headers:
                return False

            # Join copies (`Mov r4, r3`) the arm overwrites anyway only matter
            # on the way to END: they move onto that edge (see `_sink_copies`).
            sunk = self._copies_for_the_end_edge(successor, arm, end_block)

            # A copy the path into the test already made (`r0 = r3; r28 = r18;` ahead of the first test,
            # repeated between the two tests with nothing written in between) needs no edge copy: the
            # register still holds the value on the way to END (98/4238 `computeWindowedRenderLimits`).
            already = [i for i in sunk if self._copy_already_made(block, i)]
            sunk = [i for i in sunk if i not in already]

            # A constant the test reads AND END reads (`r1 = 0; ... a[r1]` in the
            # test, `a[r1]` again in END): the test takes the value, END gets its
            # own copy of the load on the edge into it (96/9112 `parseTranslateX`).
            constants = self._constants_for_the_end_edge(successor, arm, end_block, sunk)

            # END is where the loop's own test or latch lives (96/11027: the body's closing store):
            # a test that jumps straight onto it is fine, an edge block with copies in front of it is not.
            if end_block in self._loop_blocks and (sunk or constants):
                return False

            # A pure value the second test reads through its register
            # (`r0 = arguments[1]; if (r0 !== undefined)`): the test takes the
            # value itself when nothing reads the register afterwards.
            self._kept_effects: list[Any] = []
            second = self._fold_pure_setup(
                successor, second, [arm, end_block], skip=[*sunk, *already], rematerialized=constants, end_reads=True,
            )

            if second is None:
                return False

            sunk = sorted([*sunk, *constants], key=lambda i: i.address)

        if self._setup_feeds_a_join(successor, arm, ignore={i.dest_reg for i in [*sunk, *already]}):
            return False

        edge = None

        if sunk:
            assert end_block is not None
            edge = self._sink_copies(sunk, end_block, successor)

            if edge is None:
                return False

        combined = BinaryExpression(
            left=negate_condition(branch.condition),
            operator=LogicalOperator.AND,
            right=second,
        )

        merged = TerminatorConditionalBranch(
            condition=combined, target=edge.address if edge is not None else next_branch.target,
        )

        # `block` now jumps to Y's old target and falls through to `A`.
        self._rewire_crossed(block, successor, branch, merged, end_block, edge)

        # A call kept in the test as `(rN = f(x))` stays a definition of `rN` for the lookups that walk the
        # blocks back from a reader (`return rN` must not take an earlier write of the register): `rN = rN`.
        for effect in getattr(self, "_kept_effects", []):
            silent = copy.copy(effect)
            silent.value = Identifier(name=f"r{effect.dest_reg}")
            silent.statement = None
            silent.terminator = None
            silent.definition_used = False

            for index, instruction in enumerate(block.instructions):
                if instruction.terminator is merged:
                    block.instructions.insert(index, silent)
                    break

        self._kept_effects = []

        return True

    def _copy_already_made(self, block: BasicBlock, copy_instruction) -> bool:
        """Did every path into `block` (walking back through single predecessors) already run the same
        `Mov rD, rS`, with neither register written since?"""
        if copy_instruction.entry.opcode not in ("Mov", "MovLong"):
            return False

        destination = copy_instruction.dest_reg
        sources = self._source_registers(copy_instruction)

        if destination is None or len(sources) != 1:
            return False

        current = block

        for _ in range(6):
            for instruction in reversed(current.instructions):
                if instruction.terminator is not None or instruction.dest_reg is None:
                    continue

                if (
                        instruction.dest_reg == destination
                        and instruction.entry.opcode in ("Mov", "MovLong")
                        and self._source_registers(instruction) == sources
                ):
                    return True

                if instruction.dest_reg == destination or instruction.dest_reg in sources:
                    return False

            if len(current.predecessors) != 1:
                return False

            current = current.predecessors[0]

        return False

    def _copies_for_the_end_edge(self, successor: BasicBlock, arm: BasicBlock, end_block: BasicBlock) -> list:
        """The `Mov`s of the second test block that only END reads: dead on entry
        to the arm (which writes the register first) and to every handler, and
        not read by anything else of the block."""
        setup = [i for i in successor.instructions if i.terminator is None]
        copies = []

        for instruction in setup:
            if (
                    instruction.dest_reg is None
                    or instruction.value is None
                    or instruction.statement is not None
                    or not is_dead_on_entry(arm, instruction.dest_reg, set())
                    or not all(is_dead_on_entry(b, instruction.dest_reg, set()) for b in self._handlers())
            ):
                continue

            if instruction.entry.opcode in ("Mov", "MovLong"):
                if not any(
                        other is not instruction and (
                                reads_operand(other, instruction.dest_reg)
                                or (other.value is not None
                                    and mentions_register(other.value, f"r{instruction.dest_reg}"))
                        )
                        for other in successor.instructions
                ):
                    copies.append(instruction)

        return copies

    def _constants_for_the_end_edge(self, successor: BasicBlock, arm: BasicBlock, end_block: BasicBlock, taken) -> list:
        """Constant loads of the second test block that END also reads: the arm
        overwrites the register first, and only this block leads to END, so a
        copy of the load on the edge into END gives it the same value."""
        if self.cfg.exception_handlers:
            # Only outside every protected range, and the register unread by every handler (96/474: a `try`
            # later in the arm, the test and END before and after it).
            if (
                    self._in_try(successor) or self._in_try(end_block) or self._in_try(arm)
                    # A rotated loop's guard and its body test share registers (96/956 `replacer`).
                    or successor in self._loop_blocks or end_block in self._loop_blocks or arm in self._loop_blocks
                    # (a handler counts only where the register still holds the test's value on the way to its
                    # protected range: a `for-of` after END writes the iterator first, 96/11000)
                    or not all(
                is_dead_on_entry(h, d, set()) for d in self._written(successor)
                for h in self._handlers_reached(successor, d))
            ):
                return []
        elif list(end_block.predecessors) != [successor]:
            return []

        found = []

        for instruction in successor.instructions:
            if (
                    instruction.terminator is not None
                    or any(instruction is t for t in taken)
                    or instruction.dest_reg is None
                    or instruction.statement is not None
                    or not (
                    (instruction.entry.opcode.startswith("LoadConst")
                     and isinstance(instruction.value, (Literal, UndefinedLiteral)))
                    # A read of an environment slot: nothing between the test and END writes it, so END's own
                    # copy of the load sees the same value (98/2654 `requestUpdateLane`: `r10 = env[296]`
                    # tested, then `r10 & -r10` in END).
                    or self._is_plain_environment_load(instruction, successor)
            )
                    # The block's LAST write of the register is what END reads (96/3450: `r2 = env[3]; r6 = r2.status;
                    # r2 = 200`); the earlier ones only feed the test.
                    or [i for i in successor.instructions if i.dest_reg == instruction.dest_reg][-1] is not instruction
                    or not is_dead_on_entry(arm, instruction.dest_reg, set())
                    or is_dead_on_entry(end_block, instruction.dest_reg, set())
            ):
                continue

            found.append(instruction)

        return found

    def _is_plain_environment_load(self, instruction, block: BasicBlock) -> bool:
        if not instruction.entry.opcode.startswith("LoadFromEnvironment") or instruction.value is None:
            return False

        if has_side_effects(instruction.value):
            return False

        written = {i.dest_reg for i in block.instructions if i.dest_reg is not None}

        # The environment register it reads must not be one this block writes.
        return not (self._source_registers(instruction) & written)

    def _sink_copies(self, copies: list, end_block: BasicBlock, successor: BasicBlock) -> Any:
        """A block on the edge into `end_block` that runs the copies. It sits right
        before END; the block that used to fall into END jumps over it."""
        blocks = self.cfg.blocks
        index = blocks.index(end_block)

        if self.cfg.exception_handlers and (
                self._in_try(successor) or self._in_try(end_block) or (index and self._in_try(blocks[index - 1]))
        ):
            # An edge block would sit outside every try range.
            return None

        if index == 0 or blocks[index - 1] is successor:
            return None

        last = blocks[index - 1]

        if last.terminator is not None and not isinstance(last.terminator, TerminatorJump):
            if end_block in last.successors:
                return None
        elif last.terminator is None:
            if end_block not in last.successors or last.address >= end_block.address - 1:
                return None

        edge = BasicBlock(max(b.id for b in blocks) + 1, end_block.address - 1)

        for instruction in copies:
            edge.instructions.append(clone_instruction(instruction, statement=False))

        if last.terminator is None:
            last.terminator = TerminatorJump(target=end_block.address)

        edge.successors.append(end_block)
        end_block.predecessors.append(edge)
        blocks.insert(index, edge)
        self._created = True

        return edge

    @staticmethod
    def _is_pure_setup_block(block: BasicBlock) -> bool:
        """Only value writes plus its own branch (the crossed form folds them
        into the test, see `_fold_pure_setup`). At most one of them may have an
        effect (a call): it runs once, on the same path, inside the test."""
        setup = [i for i in block.instructions if i.terminator is None]

        return (
                all(i.dest_reg is not None and i.value is not None and i.statement is None for i in setup)
                and sum(1 for i in setup if has_side_effects(i.value)) <= 1
        )

    def _effect_read_by_end(self, setup: list, exits: list) -> bool:
        """The setup of a crossed test holds ONE effect (a call) whose register END reads again while the arm
        (the exit the first test also reaches) writes it first: the call stays in the test as an assignment."""
        if len(exits) != 2:
            return False

        effects = [
            i for i in setup
            if i.dest_reg is not None and i.value is not None and has_side_effects(i.value)
        ]

        if len(effects) != 1:
            return False

        register = effects[0].dest_reg

        if is_dead_on_entry(exits[1], register, set()) or not is_dead_on_entry(exits[0], register, set()):
            return False

        # END must read the register BY NAME: a read the frontend already inlined from an earlier write
        # (`return r12.notFound` for `Ret r2`) would keep that stale value once the call is in the test.
        name = f"r{register}"

        for instruction in exits[1].instructions:
            nodes = [instruction.value, instruction.statement, getattr(instruction.terminator, "condition", None),
                     getattr(instruction.terminator, "value", None)]

            if reads_operand(instruction, register):
                return any(n is not None and mentions_register(n, name) for n in nodes)

            if instruction.dest_reg == register and instruction.terminator is None:
                return False

        return False

    def _fold_pure_setup(
            self, successor: BasicBlock, condition, exits: list, skip=(), rematerialized=(), end_reads=False
    ) -> Any:
        """The second test's condition with its pure setup instructions
        substituted in, or None when that is not exact.

        Every setup instruction must be a side-effect-free value whose register
        is dead on entry to both exits of the pair (written before any read,
        on every path), so dropping the write loses nothing."""
        setup = [i for i in successor.instructions if i.terminator is None and not any(i is k for k in skip)]
        effect_seen = False
        assigned: set[int] = set()  # effects whose register END reads: kept as `(rN = value)` in the test
        relaxed = end_reads and self._effect_read_by_end(setup, exits)
        dead = self._dead_for_fold if relaxed else is_dead_on_entry
        probe = condition  # what the later instructions have made of it (only to count uses)

        for position in range(len(setup) - 1, -1, -1):
            instruction = setup[position]

            if instruction.value is not None and has_side_effects(instruction.value):
                # One effect, evaluated once and in order, inside a test that has
                # no effect of its own; what ran before it is its own operands.
                name = f"r{instruction.dest_reg}"
                if (
                        effect_seen
                        or (has_side_effects(probe) and not self._read_before_any_effect(probe, name))
                        or sum(1 for n in probe.walk() if isinstance(n, Identifier) and n.name == name) != 1
                        or not self._feeds_only(instruction, setup[:position])
                ):
                    return None
                effect_seen = True

                # The call's result is read again on the way to END (the exit only this test reaches): it stays
                # an assignment inside the condition, `(r19 = f(x)) != null`; the other exit must not read it.
                if (
                        relaxed and instruction.dest_reg is not None
                        and not all(is_dead_on_entry(b, instruction.dest_reg, set()) for b in exits)
                        and all(is_dead_on_entry(b, instruction.dest_reg, set()) for b in exits[:1])
                ):
                    assigned.add(id(instruction))
                    self._kept_effects.append(instruction)

            dead_copy = (
                    instruction.dest_reg is not None
                    and getattr(getattr(instruction, "entry", None), "opcode", None) in ("Mov", "MovLong")
                    and self._copy_only_feeds_dead_copies(successor, instruction)
            )

            if self._setup_instruction_blocks_the_fold(
                    instruction, position, setup, successor, probe, exits, rematerialized,
                    dead, dead_copy, relaxed, end_reads, assigned,
            ):
                return None
            probe = substitute_register(probe, f"r{instruction.dest_reg}", instruction.value)

        return self._substitute_setup(setup, assigned, condition)

    def _setup_instruction_blocks_the_fold(
            self, instruction, position, setup, successor, probe, exits, rematerialized,
            dead, dead_copy, relaxed, end_reads, assigned,
    ) -> bool:
        """True when this setup instruction cannot be dropped into the test: it is no plain value, or something
        outside the test still reads its register."""
        return bool(
                    instruction.dest_reg is None
                    or instruction.value is None
                    or instruction.statement is not None
                    # A copy (`Mov r5, r4`) is an input of a join the exits read
                    # through another register's inlined value; a fold cannot see
                    # that, so only values the test itself computes are folded.
                    # (A copy the same block writes the register of again is not that: nothing outside
                    # the block can see it, `r9 = r8; r9 = r9.type` reads `r8.type`, 98/11306.)
                    or (instruction.entry.opcode in ("Mov", "MovLong")
                        # A value `ValueConditionFoldCfgPass` computed (`r7 = r4 && f(r4)`) is not a plain copy.
                        and not any(instruction is f for f in getattr(self.cfg, "folded_values", ()))
                        and not any(later.dest_reg == instruction.dest_reg for later in setup[position + 1:])
                        and not self._copy_feeds_the_test(successor, instruction, probe, setup[position + 1:])
                        and not self._copy_is_the_call_receiver(instruction, probe, setup[position + 1:])
                        and not self._copy_is_private_to_the_block(successor, instruction, setup[position + 1:])
                        and not self._copy_dies_with_the_test(successor, instruction, setup[position + 1:], exits,
                                                              probe)
                        # A crossed test whose copy only the test reads: the exits copy the register on into
                        # registers nobody reads (`r1 = r22` at every `continue`), which liveness sees through.
                        and not ((relaxed or end_reads) and self._copy_dead_by_liveness(instruction, exits))
                        and not dead_copy)
                    or not (
                    # The global object is the same on every path and every reader
                    # already inlined it: nothing is left to read the register.
                    instruction.entry.opcode == "GetGlobalObject"
                    # A copy only other dead copies read has no reader to protect.
                    or dead_copy
                    # A load END gets its own copy of is only dead on the first exit.
                    or all(dead(b, instruction.dest_reg, set())
                           for b in (exits[:1] if any(
                instruction.dest_reg == r.dest_reg for r in rematerialized) else exits))
                    # The register already holds this undefined on every path in: the store changes nothing.
                    or self._store_repeats_undefined(successor, instruction)
                    # Written again later in the same block: the exits only ever see the later value.
                    or ((relaxed or end_reads) and any(
                later.dest_reg == instruction.dest_reg for later in setup[position + 1:]))
                    or id(instruction) in assigned
            )
                    # A handler is entered by an edge the CFG does not have: it
                    # may read the register the try body had set.
                    or not (
                    instruction.entry.opcode == "GetGlobalObject"
                    or dead_copy
                    or all(dead(b, instruction.dest_reg, set())
                           for b in self._handlers_reached(successor, instruction.dest_reg))
            )
        )

    def _substitute_setup(self, setup: list, assigned: set, condition) -> Any:
        """`condition` with every setup instruction's value substituted in (None when a stale inline is found)."""
        # Forward, one register file: a name inside a value means the register as it
        # was at that instruction, and a register the setup writes twice
        # (`r0 = env; r1 = r0[0]; r0 = undefined`) is not one name.
        current: dict = {}
        resolved: dict = {}
        writes = [i.dest_reg for i in setup]

        for instruction in setup:
            # A name that reads a register the setup has since overwritten with a
            # constant is the frontend's stale inline of the older value
            # (`r4 = r0[0]` ... `r0 = undefined` ... `r4(r0)`): which one is meant is
            # not known here.
            read_here = self._source_registers(instruction)

            assert instruction.value is not None
            for node in instruction.value.walk():
                if (
                        isinstance(node, Identifier)
                        and isinstance(current.get(node.name), (Literal, UndefinedLiteral))
                        and writes.count(int(node.name[1:])) > 1
                        # Named by the instruction's own operands, it is that constant.
                        and int(node.name[1:]) not in read_here
                ):
                    return None

            # A copy: the setup's own node stays the identity a later repair looks for.
            value = copy.deepcopy(self._substitute_all(instruction.value, current, resolved))
            resolved[id(instruction.value)] = value

            if id(instruction) in assigned:
                value = AssignmentExpression(
                    left=Identifier(name=f"r{instruction.dest_reg}"), operator=AssignmentOperator.ASSIGN, right=value
                )

            current[f"r{instruction.dest_reg}"] = value

        return self._substitute_all(condition, current, resolved)

    def _store_repeats_undefined(self, block: BasicBlock, instruction) -> bool:
        """`r8 = undefined` (a constant load) in front of a test, when every path into `block` last wrote `r8` the
        same way and nothing wrote it since: `r8 = undefined; if (!x) goto E; typeof x === "object" || typeof x ===
        "function"` (99/3606) loads it again between the two tests of an `||`. Written by an earlier instruction
        of the same block it is not a repeat."""
        register = instruction.dest_reg

        if register is None or not isinstance(instruction.value, UndefinedLiteral):
            return False
        if any(i is not instruction and i.dest_reg == register for i in block.instructions[:block.instructions.index(
                instruction)]):
            return False

        def holds(current: BasicBlock, seen: set[int]) -> bool:
            if current.id in seen:
                return True
            seen.add(current.id)

            for i in reversed(current.instructions):
                if i.dest_reg == register:
                    return isinstance(i.value, UndefinedLiteral) and i.terminator is None and i.statement is None

            return bool(current.predecessors) and all(holds(p, seen) for p in current.predecessors)

        return bool(block.predecessors) and all(holds(p, {block.id}) for p in block.predecessors)

    def _copy_feeds_the_test(self, successor: BasicBlock, copy_instruction, probe, later: list) -> bool:
        """`r18 = r13; if (r18) goto T;  r18 = r12; if (r18) goto T`: both tests read the one register they copy
        their operand into, so the second copy exists only to be tested and the test takes the source register
        in its place when nothing after the copy writes that register (98/11466: `a || b` in a `for...of`)."""
        name = f"r{copy_instruction.dest_reg}"
        source = copy_instruction.value
        before = successor.predecessors[0] if len(successor.predecessors) == 1 else None

        return (
                isinstance(source, Identifier)
                and before is not None
                and isinstance(before.terminator, TerminatorConditionalBranch)
                and isinstance(before.terminator.condition, Identifier)
                and before.terminator.condition.name == name
                and not any(i.dest_reg is not None and f"r{i.dest_reg}" == source.name for i in later)
                and sum(1 for n in probe.walk() if isinstance(n, Identifier) and n.name == name) == 1
        )

    def _copy_only_feeds_dead_copies(self, block: BasicBlock, copy_instruction) -> bool:
        """Is the register a copy writes read only by other plain copies that nothing reads either?

        `r12 = r13` ... `r6 = r12` ... `r12 = r6` is a loop-carried cycle of copies (96/2158
        `captureCommitPhaseError`, React's `Ya`): every read is a copy into a register that is
        written again before anything real reads it, so dropping one copy loses nothing. Followed
        forward from the copy with the set of registers still carrying its value."""
        # A handler is entered by an edge the CFG does not have: the copies it could still see must be dead
        # there too (98/2474: a `try`/`finally` function whose `||` of two length tests reuses r9/r8).
        if self.cfg.exception_handlers and not all(
                is_dead_on_entry(handler, copy_instruction.dest_reg, set())
                for handler in self._handlers_reached(block, copy_instruction.dest_reg)
        ):
            return False

        start = block.instructions.index(copy_instruction) + 1
        seen: set = set()

        def reads(instruction, register: int) -> bool:
            described = bool(
                getattr(getattr(instruction, "entry", None), "args", "")) and instruction.terminator is None
            name = f"r{register}"
            nodes = [] if described else [
                instruction.value, instruction.statement, getattr(instruction.terminator, "condition", None),
                getattr(instruction.terminator, "value", None),
            ]

            return reads_operand(instruction, register) or any(
                n is not None and mentions_register(n, name) for n in nodes)

        def walk(current: BasicBlock, index: int, carried: frozenset) -> bool:
            for instruction in current.instructions[index:]:
                for register in carried:
                    if not reads(instruction, register):
                        continue

                    is_copy = (
                            instruction.terminator is None
                            and instruction.dest_reg is not None
                            and instruction.entry.opcode in ("Mov", "MovLong")
                            and self._source_registers(instruction) == {register}
                    )

                    if not is_copy:
                        return False

                    carried = carried | {instruction.dest_reg}

                if instruction.terminator is None and instruction.dest_reg in carried and not any(
                        reads(instruction, r) for r in carried):
                    carried = carried - {instruction.dest_reg}

                if not carried:
                    return True

            if (current, carried) in seen:
                return True

            seen.add((current, carried))

            return all(walk(successor, 0, carried) for successor in current.successors)

        return walk(block, start, frozenset({copy_instruction.dest_reg}))

    @staticmethod
    def _copy_is_the_call_receiver(copy_instruction, probe, later: list) -> bool:
        """`r12 = r10; r11 = r12.includes(...)`: the copy exists only to be the receiver of the one call the test
        makes, so the call takes the source register (98/12172 `a.includes("x") || a.includes("y")`).
        Every read of the copy in the test is such a receiver, and nothing after it writes the source."""
        name = f"r{copy_instruction.dest_reg}"
        source = copy_instruction.value

        if not isinstance(source, Identifier) or any(
                i.dest_reg is not None and f"r{i.dest_reg}" == source.name for i in later
        ):
            return False

        reads = sum(1 for n in probe.walk() if isinstance(n, Identifier) and n.name == name)
        receivers = sum(
            1 for n in probe.walk()
            if isinstance(n, CallExpression) and isinstance(n.callee, MemberExpression)
            and isinstance(n.callee.obj, Identifier) and n.callee.obj.name == name
        )

        return reads == 1 and receivers == 1

    def _copy_is_private_to_the_block(self, successor: BasicBlock, copy_instruction, later: list) -> bool:
        """`r11 = r7; ... r8[r11] ... r8[r11]` (the key the test indexes twice): no other block reads the copy's
        register, by operand or by an inlined name, and nothing after it writes the source, so the readers the
        test inlines are all there is to it (96/9613 `a[k] && deepEqual(a[k], b[k])` inside a for-of)."""
        source = copy_instruction.value

        if not isinstance(source, Identifier) or any(
                i.dest_reg is not None and f"r{i.dest_reg}" == source.name for i in later
        ):
            return False

        register = copy_instruction.dest_reg
        name = f"r{register}"

        for block in self.cfg.blocks:
            if block is successor:
                continue

            # A block that writes the register before it reads it does not see the copy (`r6 = 'function'` in
            # the next test, 96/1998 `updateActionStateImpl`).
            for other in block.instructions:
                if reads_operand(other, register) or (
                        other.value is not None and mentions_register(other.value, name)
                ):
                    return False

                if other.dest_reg == register:
                    break

        return True

    def _copy_dies_with_the_test(
            self, successor: BasicBlock, copy_instruction, later: list, exits: list, probe
    ) -> bool:
        """`r9 = r12` whose register nothing reads once the test is over: written before any read on every
        path from both exits and from every handler the test can still be inside of, and the source is not
        rewritten after it. `_copy_is_private_to_the_block` asks the same flow-insensitively (any block that
        reads the register before writing it fails it, including a loop's own tests that read the value an
        earlier block of the loop set: 98/2474 `r5 === a.length || r12 === b.length` before the loops)."""
        source = copy_instruction.value
        register = copy_instruction.dest_reg

        if successor in self._loop_blocks or not isinstance(source, Identifier) or any(
                i.dest_reg is not None and f"r{i.dest_reg}" == source.name for i in later
        ):
            return False

        # The test no longer mentions the copy (an earlier link of the setup took its value: 96/2153
        # `r7 = r1; r5 = r7 & 42; if (0 !== r5)`), or it is a comparison taking the copy once as a plain operand
        # (`r9 === r8`).
        mentions = sum(1 for n in probe.walk() if isinstance(n, Identifier) and n.name == f"r{register}")

        if mentions > 1 or (
                mentions == 1
                and not (
                isinstance(probe, BinaryExpression)
                and any(
            isinstance(side, Identifier) and side.name == f"r{register}" for side in (probe.left, probe.right))
                # A comparison with a constant is a link of a `case` chain, which SwitchStructurer wants apart.
                and not any(isinstance(n, (Literal, UndefinedLiteral)) for n in (probe.left, probe.right))
        )
        ):
            return False

        # A copy the test no longer mentions, in a register both exits write, is the join's value register (`r6 = e` / `r6 = e.message` of a ternary,
        # 96/13916): the copy is one arm's value, whatever the test says. Folding it away leaves the chain half folded.
        if mentions == 0 and all(any(i.dest_reg == register for i in b.instructions) for b in exits):
            return False

        return all(is_dead_on_entry(b, register, set()) for b in exits) and all(
            is_dead_on_entry(b, register, set()) for b in self._handlers_reached(successor, register)
        )

    @classmethod
    def _read_before_any_effect(cls, node, name: str) -> bool:
        """Is `name` evaluated before anything in `node` that can have an effect?
        Then an effect substituted for it still runs first, as it did as setup."""
        return cls._eval_order(node, name) == "read"

    @classmethod
    def _eval_order(cls, node, name: str) -> str | None:
        """'read' if `name` is reached first, 'effect' if an effect is, else None
        (operands left to right, an operation after its operands)."""
        if isinstance(node, Identifier):
            return "read" if node.name == name else None

        if not isinstance(node, Node):
            return None

        for field in dataclasses.fields(node):
            value = getattr(node, field.name)

            for child in (value if isinstance(value, tuple) else (value,)):
                if isinstance(child, Node):
                    found = cls._eval_order(child, name)

                    if found is not None:
                        return found

        children = [
            c for f in dataclasses.fields(node)
            for c in (getattr(node, f.name) if isinstance(getattr(node, f.name), tuple) else (getattr(node, f.name),))
            if isinstance(c, Node)
        ]

        # The operation itself is the effect once its operands have run.
        return "effect" if has_side_effects(node) and not any(has_side_effects(c) for c in children) else None

    @classmethod
    def _substitute_all(cls, node, mapping: dict, resolved: dict | None = None) -> Any:
        """`node` with every `Identifier` named in `mapping` replaced, at once.

        A subtree that IS (by identity) an earlier instruction's value was inlined
        from there: its names mean the registers as that instruction saw them, so
        it takes that instruction's own resolution instead of being read again
        with the registers as they are now (`r4 = r2[1]` ... `r2 = a[0]` ... `r4(r2)`)."""
        if resolved and id(node) in resolved:
            return resolved[id(node)]

        if isinstance(node, Identifier):
            return mapping.get(node.name, node)

        if not dataclasses.is_dataclass(node) or not isinstance(node, Node):
            return node

        updates = {}

        for field in dataclasses.fields(node):
            value = getattr(node, field.name)

            if isinstance(value, Node):
                new_value = cls._substitute_all(value, mapping, resolved)

                if new_value is not value:
                    updates[field.name] = new_value
            elif isinstance(value, tuple):
                items = tuple(cls._substitute_all(i, mapping, resolved) if isinstance(i, Node) else i for i in value)

                if any(new is not old for new, old in zip(items, value)):
                    updates[field.name] = items

        return dataclasses.replace(node, **keep_call_this_unbound(node, updates)) if updates else node

    @classmethod
    def _source_registers(cls, instruction) -> set:
        """The registers the BYTECODE instruction reads (its operands after the destination)."""
        entry = getattr(instruction, "entry", None)
        operands = [int(m) for m in OPERAND_REGISTER_RE.findall(getattr(entry, "args", "") or "")]

        if instruction.dest_reg is not None and operands and operands[0] == instruction.dest_reg:
            operands = operands[1:]

        return set(operands)

    def _feeds_only(self, effect, earlier: list) -> bool:
        """Is everything set up before `effect` either a constant, already inlined
        into its reader, or part of the chain that computes `effect`'s operands
        (`r0 = env; r1 = r0[0]; r0 = r1.getId()`)? Those are evaluated before the
        effect inside the one expression, as they were."""
        needed = {n.name for n in effect.value.walk() if isinstance(n, Identifier)}

        for instruction in reversed(earlier):
            name = f"r{instruction.dest_reg}"

            if name in needed:
                needed |= {n.name for n in instruction.value.walk() if isinstance(n, Identifier)}
            elif not (
                    isinstance(instruction.value, TRIVIAL_NODE_TYPES)
                    or instruction.definition_used
                    # A pure value nothing in the chain reads (`r0 = getEnvironment(0)` whose
                    # member was resolved to a name): dropping it loses nothing, and the fold
                    # has already checked its register is dead on both exits.
                    or (instruction.value is not None and not has_side_effects(instruction.value))
            ):
                return False

        return True

    def _in_try(self, block: BasicBlock) -> bool:
        return any(block in handler["try_blocks"] for handler in self.cfg.exception_handlers)

    @staticmethod
    def _written(block: BasicBlock) -> set:
        return {i.dest_reg for i in block.instructions if i.terminator is None and i.dest_reg is not None}

    def _handlers_reached(self, start: BasicBlock, register: int) -> list[BasicBlock]:
        """The handlers that can still see `rN` as `start` left it: those whose protected range holds `start`
        or a block reached from it before the register is written again. A `for-of` later in the function
        guards its own loop only (its handler reads the iterator, which `IteratorBegin` sets after the test,
        96/12624), so it does not count for a test before the loop."""
        if not self.cfg.exception_handlers:
            return self._handlers()

        reached = set()
        seen = {id(start)}
        pending = [start]

        while pending:
            block = pending.pop()

            for handler in self.cfg.exception_handlers:
                if block in handler["try_blocks"]:
                    reached.add(id(handler["handler_block"]))

            if block is not start:
                first = next(
                    (
                        "write" if i.dest_reg == register and i.terminator is None else "read"
                        for i in block.instructions
                        if (i.dest_reg == register and i.terminator is None) or register in self._source_registers(i)
                    ),
                    None,
                )

                if first == "write":
                    continue

            for successor in block.successors:
                if id(successor) not in seen:
                    seen.add(id(successor))
                    pending.append(successor)

        return [b for b in self._handlers() if id(b) in reached]

    def _handlers(self) -> list[BasicBlock]:
        return [
            b for b in self.cfg.blocks
            if not b.predecessors and b is not self.cfg.entry and not self._is_suspend_return(b)
        ]

    def _is_suspend_return(self, block: BasicBlock) -> bool:
        """The `Ret` a `SaveGenerator` is followed by (`await`'s suspend): nothing enters it by an edge, but it
        runs straight after the save and reads what that block computed, never a test's registers before it
        (96/6029 `_anon_0`: `r1` of the call, not of the `height` test)."""
        if not block.instructions or getattr(getattr(block.instructions[0], "entry", None), "opcode", None) != "Ret":
            return False

        before = [b for b in self.cfg.blocks if b.address is not None and b.address < block.address]

        if not before:
            return False

        previous = max(before, key=lambda b: b.address)

        return bool(previous.instructions) and getattr(
            getattr(previous.instructions[-1], "entry", None), "opcode", None) == "SaveGenerator"

    def _live_in(self) -> dict:
        """Registers live on entry to each block (by block id), where a plain copy `Mov d <- s` reads `s` only
        if `d` is live after it. Loop-carried leftovers of the register allocator (`r1 = r22` at every
        `continue`, `r22 = r1` at the header, both overwritten before anyone reads them) are not reads."""
        key = (len(self.cfg.blocks), sum(len(b.instructions) for b in self.cfg.blocks))
        cached = getattr(self, "_live_cache", None)

        if cached is not None and cached[0] == key:
            return cached[1]

        def reads_of(instruction) -> set[int]:
            entry = getattr(instruction, "entry", None)
            args = getattr(entry, "args", "") or ""

            if args:
                operands = [int(m) for m in OPERAND_REGISTER_RE.findall(args)]

                if instruction.dest_reg is not None and operands and operands[0] == instruction.dest_reg:
                    operands = operands[1:]

                found = set(operands)
            else:
                found = set()

            # A name inside an inlined value reads that register too (a call's arguments sit in consecutive
            # registers its operands do not list): more reads only ever make a register live.
            if True:
                for node in (instruction.value, instruction.statement,
                             getattr(instruction.terminator, "condition", None),
                             getattr(instruction.terminator, "value", None)):
                    if isinstance(node, Node):
                        for n in node.walk():
                            if isinstance(n, Identifier) and re.fullmatch(r"r\d+", n.name):
                                found.add(int(n.name[1:]))

            return found

        plan = {}

        for block in self.cfg.blocks:
            steps = []

            for instruction in block.instructions:
                entry = getattr(instruction, "entry", None)
                is_copy = (
                        getattr(entry, "opcode", None) in ("Mov", "MovLong") and instruction.terminator is None
                        and instruction.dest_reg is not None and len(reads_of(instruction)) == 1
                )
                steps.append((instruction.dest_reg if instruction.terminator is None else None,
                              reads_of(instruction), is_copy))

            plan[block.id] = steps

        live_in: dict = {b.id: set() for b in self.cfg.blocks}
        changed = True

        while changed:
            changed = False

            for block in reversed(self.cfg.blocks):
                live = set()

                for successor in block.successors:
                    live |= live_in.get(successor.id, set())

                for dest, reads, is_copy in reversed(plan[block.id]):
                    was_live = dest in live

                    if dest is not None:
                        live.discard(dest)

                    if not is_copy or was_live:
                        live |= reads

                if live != live_in[block.id]:
                    live_in[block.id] = live
                    changed = True

        self._live_cache = (key, live_in)

        return live_in

    def _copy_dead_by_liveness(self, copy_instruction, exits: list) -> bool:
        live = self._live_in()

        return all(copy_instruction.dest_reg not in live.get(b.id, {copy_instruction.dest_reg}) for b in exits)

    def _dead_for_fold(self, block: BasicBlock, register: int, visited: set) -> bool:
        """`_dead_on_entry`, or - when a path only copies the register into registers nobody reads - dead by liveness."""
        if is_dead_on_entry(block, register, visited):
            return True

        return register not in self._live_in().get(block.id, {register})

    @staticmethod
    def _is_inlined_setup_block(block: BasicBlock) -> bool:
        """Only constants the test already inlined, plus its own branch."""
        for instr in block.instructions:
            if instr.terminator is not None:
                continue

            if not (instr.definition_used and isinstance(instr.value, TRIVIAL_NODE_TYPES)):
                return False

        return True

    def _arm_of(self, block, branch) -> BasicBlock:
        return next(s for s in block.successors if s.address == branch.target)

    @classmethod
    def _setup_feeds_a_join(cls, successor: BasicBlock, arm: BasicBlock, ignore=frozenset()) -> bool:
        """True if `arm` (the other way out of the pair) writes a register the
        removed setup writes and then flows straight into the exit. The two
        writes are the arms of one join (`r14 = r20` / `r14 = null`, then
        `r14` is read): deleting one with the block leaves the readers on
        the wrong value."""
        written = {i.dest_reg for i in successor.instructions if i.dest_reg is not None} - set(ignore)

        if not written or len(arm.successors) != 1:
            return False

        end_block = next((s for s in successor.successors if s is not arm), None)

        if end_block is not None:
            # Only a register the exit goes on to read is a join.
            written = {r for r in written if not is_dead_on_entry(end_block, r, set())}

        return (
                end_block is not None
                and arm.successors[0] is end_block
                and any(i.dest_reg in written for i in arm.instructions)
        )

    def _rewire_crossed(self, block, successor, branch, merged, end_block=None, edge=None) -> None:
        if end_block is None:
            end_block = next(s for s in successor.successors if s.address == merged.target)

        a_block = next(s for s in block.successors if s.address == branch.target)

        block.terminator = merged

        for instr in block.instructions:
            if instr.terminator is branch:
                instr.terminator = merged
                break

        successor.instructions.clear()

        for target in (end_block, a_block):
            if successor in target.predecessors:
                target.predecessors.remove(successor)

        block.successors = []
        self._connect(block, edge if edge is not None else end_block)
        self._connect(block, a_block)

        self._drop_block(successor)

    @staticmethod
    def _fallthrough(block: BasicBlock) -> BasicBlock | None:
        """Return the successor reached when `block`'s condition is false.

        I.e., the one that isn't the branch target.
        """

        branch = block.terminator

        if not isinstance(branch, TerminatorConditionalBranch):
            return None

        candidates = [s for s in block.successors if s.address != branch.target]

        if len(candidates) != 1:
            return None

        return candidates[0]

    @staticmethod
    def _compared_constant(condition) -> Any:
        """`x` of `x === <literal>` / `x !== <literal>` (either side), else None."""
        if not (
                isinstance(condition, BinaryExpression)
                and condition.operator in (BinaryOperator.STRICT_EQUAL, BinaryOperator.STRICT_NOT_EQUAL)
        ):
            return None

        if isinstance(condition.right, Literal | UndefinedLiteral):
            return condition.left

        if isinstance(condition.left, Literal | UndefinedLiteral):
            return condition.right

        return None

    def _falls_into(self, block: BasicBlock, address: int) -> bool:
        following = self._fallthrough(block)

        return following is not None and following.address == address

    def _case_chain_has_another_body(self, block, successor, target: int) -> bool:
        """Does the `case` chain these two tests belong to jump anywhere else?

        `if (a === undefined) goto R; if (a === null) goto R;` is one body with two labels:
        no `switch` comes out of it, so it is one condition (`a === undefined || a === null`).
        With a third test going elsewhere it is a `switch` and the tests stay apart.
        """
        subject = self._compared_constant(block.terminator.condition)

        def same_subject(candidate) -> bool:
            branch = candidate.terminator

            if not isinstance(branch, TerminatorConditionalBranch):
                return False

            other = self._compared_constant(branch.condition)

            return other is not None and subject is not None and other.structurally_equal(subject)

        current = successor
        seen = {block, successor}

        while True:
            following = self._fallthrough(current)

            if following is None or following in seen:
                break

            seen.add(following)

            if not same_subject(following):
                break

            # A test that falls into the body (`15 !== t` jumping to END) is the end of this `||`, not another body.
            if cast(Any, following.terminator).target != target and not self._falls_into(following, target):
                return True

            current = following

        current = block

        while len(current.predecessors) == 1:
            previous = next(iter(current.predecessors))

            if previous in seen or not same_subject(previous) or self._fallthrough(previous) is not current:
                break

            seen.add(previous)

            if previous.terminator.target != target:
                return True

            current = previous

        return False

    @classmethod
    def _reloads_the_subject(cls, block: BasicBlock, condition) -> bool:
        """Does `block` write a register the compared value of `condition` is read through?"""
        subject = cls._compared_constant(condition)

        return subject is not None and any(
            i.terminator is None and i.dest_reg is not None and mentions_register(subject, f"r{i.dest_reg}")
            for i in block.instructions
        )

    @classmethod
    def _is_case_test(cls, condition, previous) -> bool:
        """A link of a `case` chain: the same value compared with a constant again."""
        subject = cls._compared_constant(condition)

        return subject is not None and cls._compared_constant(previous) is not None \
            and subject.structurally_equal(cls._compared_constant(previous))

    @staticmethod
    def _is_pure_test_block(block: BasicBlock) -> bool:
        """Return True if `block` contains nothing but its own terminator.

        I.e., it exists solely to evaluate one more condition and
        branch, with no other observable side effects that would be
        lost if folded into the preceding block's condition.

        This is also what keeps this pass disjoint from
        BooleanChainRegionPass: any block that assigns a value (the
        pattern that pass folds) has more than one instruction here
        and is correctly rejected. See the class docstring's "Not
        responsible for value-producing &&/||" section before
        loosening this check.
        """

        return len(block.instructions) <= 1

    def _merge(
            self,
            block: BasicBlock,
            successor: BasicBlock,
            next_branch: TerminatorConditionalBranch,
            second=None,
            rematerialize=(),
    ) -> None:

        branch = block.terminator
        if not isinstance(branch, TerminatorConditionalBranch):
            raise StructurerInvariantError(
                f"ShortCircuitConditionCfgPass expected block {block.id!r} to "
                f"end in a TerminatorConditionalBranch, got {type(branch).__name__}"
            )

        combined_condition = BinaryExpression(
            left=branch.condition,
            operator=LogicalOperator.OR,
            right=second if second is not None else next_branch.condition,
        )

        merged_terminator = TerminatorConditionalBranch(
            condition=combined_condition,
            target=branch.target,
        )

        block.terminator = merged_terminator

        # Printer walks block.instructions (a list of OpcodeResult),
        # rendering each entry's own .terminator - not
        # block.terminator. CFGBuilder points both at the same object
        # when the block is first built, but they're independent
        # references from here on: updating only block.terminator
        # (above) fixes CFG/IfStructurer analysis but leaves the
        # printed text showing the stale, unmerged condition. Find
        # that instruction and update it too.
        for instr in block.instructions:
            if instr.terminator is branch:
                instr.terminator = merged_terminator
                break

        # successor had exactly one instruction (its own terminator
        # entry, per _is_pure_test_block) - drop it, it's now folded
        # into block.terminator.
        copies = []

        for instruction in rematerialize:
            copies.append(clone_instruction(instruction, statement=False))

        successor.instructions.clear()

        new_fallthrough = self._fallthrough(successor)

        if copies and new_fallthrough is not None:
            new_fallthrough.instructions[0:0] = copies

        # -------------------------------------------------------------
        # Rewire edges: block -> {target_block, new_fallthrough},
        # bypassing successor entirely.
        # -------------------------------------------------------------

        target_block = None
        for s in block.successors:
            if s.address == branch.target:
                target_block = s
                break

        block.successors = []

        if target_block is not None:
            self._connect(block, target_block)
            if successor in target_block.predecessors:
                target_block.predecessors.remove(successor)

        if new_fallthrough is not None:
            self._connect(block, new_fallthrough)
            if successor in new_fallthrough.predecessors:
                new_fallthrough.predecessors.remove(successor)

        self._drop_block(successor)

    def _drop_block(self, block: BasicBlock) -> None:
        """Remove a merged-away block, and its mark as predecessor of anything it still names
        (a private return copy kept it: 96/7449, a stale edge broke the dominators). Whatever
        only it reached is dead then and goes with it."""
        pending = [block]

        while pending:
            dead = pending.pop()

            for target in dead.successors:
                if dead in target.predecessors:
                    target.predecessors.remove(dead)

                # Without handlers an entry-less block is unreachable, and would print as a stray loop.
                if (
                        not target.predecessors
                        and target is not self.cfg.entry
                        and not self.cfg.exception_handlers
                        and target in self.cfg.blocks
                ):
                    pending.append(target)

            if dead in self.cfg.blocks:
                self.cfg.blocks.remove(dead)

            for handler in self.cfg.exception_handlers:
                if dead in handler["try_blocks"]:
                    handler["try_blocks"].remove(dead)

    @staticmethod
    def _connect(source: BasicBlock, target: BasicBlock) -> None:

        if target not in source.successors:
            source.successors.append(target)

        if source not in target.predecessors:
            target.predecessors.append(source)
