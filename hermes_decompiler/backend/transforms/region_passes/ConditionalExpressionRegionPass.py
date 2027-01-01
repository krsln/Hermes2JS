from __future__ import annotations

from typing import Any, cast

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import RegionVisitor, IfRegion, SequenceRegion
from hermes_decompiler.backend.transforms.shared import (
    negate_condition, has_side_effects, repoint_references, reclaim_definition, is_unfolded_literal_definition,
    absorb_arm_definitions, substitute_register,
)
from hermes_decompiler.backend.transforms.shared._repoint import _reads_register_by_name, repoint_node
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.expressions import ConditionalExpression, Expression, Identifier
from ._base import RegionPass

logger = get_logger(__name__)


def _mentions_register(node, register: int) -> bool:
    if isinstance(node, Identifier) and node.name == f"r{register}":
        return True

    return any(_mentions_register(child, register) for child in node.children if isinstance(child, Node))


class ConditionalExpressionRegionPass(RegionPass, RegionVisitor):
    """Folds a value-producing ternary (c ? a : b) into a ConditionalExpression.

    Runs once IfStructurer has already built an IfRegion with an
    else_body.

    Sibling to BooleanChainRegionPass, not a replacement: that pass
    explicitly declines whenever `if_region.else_body is not None`
    (see its `_try_fold`) - this pass exists specifically to cover
    that declined case. The two are disjointed on that one condition, so
    both can run in the same stage without overlap.

    Must run after BooleanChainRegionPass in the pass ordering: a
    then/else arm's own condition may itself be an &&/|| chain that
    needs folding first, so this pass reads clean conditions rather
    than needing to fold sub-chains itself.

    Traversal is inherited from RegionVisitor - see
    BooleanChainRegionPass's docstring for why a hand-rolled `_visit`
    of this shape would silently skip SwitchRegion bodies.
    """

    # A copy of the ternary a reader may keep when the register is read by name anyway: a short one (a defaulted
    # parameter, `p.x != null ? p.x : ""`) reads better than the register; a long one is repeated verbatim.
    _COPY_LIMIT = 12

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in node.children:
            self.visit(child)
        self._fold_sequence(node)

    def _fold_sequence(self, region: SequenceRegion) -> None:
        region.children = [
            c for c in region.children
            if not (isinstance(c, BasicBlock) and not c.instructions)
        ]

        index = 0
        while index < len(region.children) - 1:
            block = region.children[index]
            if_region = region.children[index + 1]
            if self._try_fold(block, if_region):
                del region.children[index + 1]
                continue
            index += 1

    def _try_fold(self, block, if_region) -> bool:
        if not isinstance(block, BasicBlock) or not isinstance(if_region, IfRegion):
            return False
        if not block.instructions:
            return False

        condition = if_region.condition
        if condition is None:
            return False

        if if_region.else_body is not None:
            # A two-armed if/else is a genuinely different shape from
            # the no-else case below, and isn't handled by it: the
            # no-else logic treats then_body as a single value-
            # producing arm to merge against a "default" expression in
            # block - meaningless once there's a real else_body too
            # (two full arms, each possibly holding real, order-
            # sensitive statements like a console.log call, which must
            # stay as statements rather than be absorbed into a
            # ConditionalExpression operand). Bail explicitly;
            # two-armed folding isn't implemented here.
            return False

        # No-else case: don't assume block.instructions[-1] is the
        # default value - it may instead be the branch-condition-
        # computing instruction itself (e.g. `r4 = param1 > 100`
        # immediately preceding the terminator), with the real default
        # sitting earlier in the block (e.g. `r3 = 100`). Try each
        # dest_reg-bearing instruction from last to first, using the
        # first one whose register also has a matching arm - not
        # positional order.
        #
        # A register's default is its LAST write in the block. Once that
        # write has been considered (and, below, possibly rejected), an
        # earlier write to the same register is dead code and must not be
        # promoted to "the default" in its place.
        considered: set[int] = set()

        for position in range(len(block.instructions) - 1, -1, -1):
            last = block.instructions[position]
            if last.dest_reg is None or not isinstance(last.value, Expression):
                continue
            if last.dest_reg in considered:
                continue
            considered.add(last.dest_reg)
            # Decided BEFORE the arm is absorbed (absorbing deletes its
            # definitions, which an abandoned fold could not give back).
            if self._arm_would_read_stale(block, if_region, condition, last):
                continue

            then_arm = self._single_result(if_region.then_body, last.dest_reg)
            if then_arm is None:
                continue
            if self._fold_into_ternary(block, if_region, condition, position, last, then_arm):
                return True

        return False

    def _fold_into_ternary(self, block, if_region, condition, position, last, then_arm) -> bool:
        """Folds `then_arm` into `last` (the default write at `position`) as `cond ? default : arm`; False leaves the merge as it was."""

        arm_block, arm_result, arm_value = then_arm
        default_expr = last.value
        arm_expr = arm_result.value

        # A ternary that PRINTS is written where `last` stands, so its test
        # and the arm's value are read THERE. A register the block
        # (re)defines after `last` holds something else at that point
        # (`r1 = closure; ...; r4 = r4.IS_WEB; if (!r4) r1 = other` would
        # print `r1 = !r4 ? ...` above the line that sets `r4`,
        # `useScrollOffset` 96/11152). Checked below, once it is known
        # whether the statement prints: a ternary folded into its reader
        # is read where the reader stands.
        moved = self._redefined_after(block, position, condition, arm_value)
        was_used = last.definition_used

        # `dest = default; if (cond) dest = arm` runs `default`
        # unconditionally and BEFORE `cond`. As `cond ? arm : default`
        # it would run only when `cond` is false, and after `cond`: a
        # call in `default` (`r1 = f(x); if (!r1) ...`) would become
        # conditional. Only a `default` that cannot have an effect may
        # move.
        if has_side_effects(default_expr):
            return False

        # `if (r8 === undefined) r8 = "anon"` tests the very register it
        # defaults, and that read means the default's value. Folded as-is
        # the test would still name `r8` while its defining statement
        # moved inside the ternary, so `r8` would be read before anything
        # sets it. The default is pure (checked above): name it directly.
        test = negate_condition(condition)

        if _mentions_register(test, last.dest_reg):
            test = substitute_register(test, f"r{last.dest_reg}", default_expr)

        new_expr = ConditionalExpression(
            test=test,
            consequent=default_expr,
            alternate=arm_value,
        )
        last.value = new_expr

        # Something after the merge still names the register (`return r1`
        # after a defaulted parameter): the ternary's own statement must
        # keep printing, or that bare read dangles. (The readers that were
        # already handed the arm's value keep a copy of the ternary: it is
        # pure, and repointing them to the register is only sound where
        # nothing reassigned it in between.)
        named_later = _reads_register_by_name(
            self.cfg, last.dest_reg, max(last.entry.address, arm_result.entry.address), root=self.graph.root,
        )

        # A copy of the ternary handed to a reader that stands after its
        # test's register was redefined would test the wrong value, and the
        # register itself is only a safe stand-in where the ternary's own
        # statement runs on every path to the reader, or the register already
        # held a value on every path (a default). Otherwise leave the merge unfolded (98/6784: `r5`
        # is set on one path only).
        branch = block.instructions[-1]

        reclaim_definition(
            self.cfg, self.graph.root, last, default_expr, arm_result,
            ignore_blocks={arm_block}, ignore_regions={if_region},
        )

        if moved and (named_later or not last.definition_used):
            last.value = default_expr
            last.definition_used = was_used
            return False

        stale_readers: list = []
        reader_value = self._reader_value_for(
            last, test, branch, new_expr, stale_readers, block, arm_result,
            repeat=named_later and len(list(new_expr.walk())) > self._COPY_LIMIT,
        )

        repoint_references(
            self.cfg, self.graph.root, arm_expr, new_expr,
            min_block_id=arm_block.id, exclude={arm_result, last}, reader_value=reader_value, reached_from=arm_block,
            register=last.dest_reg,
        )

        if named_later or stale_readers:
            last.definition_used = False

        return True

    def _arm_would_read_stale(self, block, if_region, condition, last) -> bool:
        """True when folding `last` with the arm of `if_region` would leave a stale reader in the arm's value."""
        peeked = self._peek_arm_result(if_region.then_body, last.dest_reg)

        if peeked is None or has_side_effects(last.value):
            return False

        peek_test = negate_condition(condition)

        if _mentions_register(peek_test, last.dest_reg):
            peek_test = substitute_register(peek_test, f"r{last.dest_reg}", last.value)

        return self._has_stale_reader(peeked.value, peek_test, block.instructions[-1], peeked, last, block)

    def _reader_value_for(self, last, test, branch, new_expr, stale_readers, block, arm_result, repeat: bool) -> Any:
        """The `reader_value` callback of `repoint_references`: the ternary or, where it is safe, the register.

        A reader that is handed the register is appended to `stale_readers` (the ternary's statement then keeps
        printing)."""

        def reader_value(reader) -> Any:
            # A PRINTED redefinition makes the copy test the wrong value.
            if self._redefined_between(test, branch, reader, last):
                stale_readers.append(reader)
                return Identifier(name=f"r{last.dest_reg}")

            # A write folded into its readers prints nowhere, so the copy
            # still reads right; the register is the tidier read wherever
            # it provably holds the merge (98/9485: `console.log(200, r6, r5)`).
            if (
                    self._redefined_between(test, branch, reader, last, folded=True)
                    and self._register_holds_merge(last, arm_result, branch, reader, block)
            ):
                stale_readers.append(reader)
                return Identifier(name=f"r{last.dest_reg}")

            # The statement prints anyway (a later bare read names the register) and holds the merge at
            # the reader: a second copy of the ternary would repeat it (96/12626 `removeParams`: the
            # call argument printed the whole `!("params" in p) || ... ? undefined : p.params` again).
            if repeat and self._register_holds_merge(last, arm_result, branch, reader, block):
                stale_readers.append(reader)
                return Identifier(name=f"r{last.dest_reg}")

            return new_expr

        return reader_value

    @staticmethod
    def _peek_arm_result(body: SequenceRegion, dest_reg: int) -> Any:
        """The instruction `_single_result` would treat as the arm's value,
        found without touching the arm."""
        children = [c for c in body.children if not (isinstance(c, BasicBlock) and not c.instructions)]

        if not children or not all(isinstance(c, BasicBlock) for c in children) or not cast(BasicBlock, children[-1]).instructions:
            return None

        result = cast(BasicBlock, children[-1]).instructions[-1]

        if result.dest_reg != dest_reg or not isinstance(result.value, Expression) or not result.definition_used:
            return None

        return result

    def _has_stale_reader(self, arm_expr, test, branch, arm_result, last, block) -> bool:
        marker = Identifier(name="__stale_probe__")

        for reader_block in self.cfg.blocks:
            for i in reader_block.instructions:
                if i is arm_result or i is last or i.address <= arm_result.address:
                    continue

                if not any(
                        repoint_node(tree, arm_expr, marker)[1]
                        for tree in (i.value, i.statement) if tree is not None
                ) or not self._redefined_between(test, branch, i, last):
                    continue

                if not self._register_holds_merge(last, arm_result, branch, i, block, reader_block):
                    return True

        return False

    def _register_holds_merge(self, last, arm_result, branch, reader, block, reader_block=None) -> bool:
        """May `reader` read the register the ternary assigns instead of a copy?

        The fold's own statement runs before the reader on every path (the
        reader stands in the sequence that holds the fold) or the register
        already held a printed value on every path (a default), and nothing
        assigned it in between."""
        from hermes_decompiler.backend.analysis.dominance.DominatorTree import DominatorTree

        if reader_block is None:
            reader_block = next(b for b in self.cfg.blocks if reader in b.instructions)

        if self._redefined_between(None, last, reader, last, registers={last.dest_reg}, ignore=arm_result):
            return False

        owner = self.graph.owner(block)

        if owner is not None and reader_block in owner.covered_blocks:
            return True

        # The CFG's edges do not change while this pass runs, so one tree serves every call
        # (98/2619 `beginWork`: a tree per call took minutes, F-143).
        dominators = getattr(self, "_dominators", None)

        if dominators is None:
            dominators = DominatorTree(self.cfg)
            dominators.compute()
            self._dominators = dominators

        return any(
            w is not arm_result and w is not last
            and not w.definition_used
            and dominators.dominates(wb, reader_block) and w.address < branch.address
            for w, wb in self._writers_of(last.dest_reg)
        )

    def _instruction_owner(self) -> dict:
        """Instruction -> its block. Rebuilt when an instruction was added or removed since."""
        size = sum(len(blk.instructions) for blk in self.cfg.blocks)
        cached = getattr(self, "_owner_cache", None)

        if cached is None or cached[0] != size:
            cached = (size, {i: blk for blk in self.cfg.blocks for i in blk.instructions})
            self._owner_cache = cached

        return cached[1]

    def _reach(self, origin, forward: bool) -> set:
        """The blocks reachable from `origin` along the successors (`forward`) or the predecessors."""
        cache = self.__dict__.setdefault("_reach_cache", {})
        key = (origin, forward)

        if key not in cache:
            seen, todo = {origin}, [origin]

            while todo:
                block = todo.pop()

                for nxt in (block.successors if forward else block.predecessors):
                    if nxt not in seen:
                        seen.add(nxt)
                        todo.append(nxt)

            cache[key] = seen

        return cache[key]

    def _writers_of(self, register) -> list:
        """(instruction, block) of every instruction that defines `register`; rebuilt like the owner map."""
        size = sum(len(blk.instructions) for blk in self.cfg.blocks)
        cached = getattr(self, "_writer_cache", None)

        if cached is None or cached[0] != size:
            index: dict = {}

            for wb in self.cfg.blocks:
                for w in wb.instructions:
                    index.setdefault(w.dest_reg, []).append((w, wb))

            cached = (size, index)
            self._writer_cache = cached

        return cached[1].get(register, [])

    def _redefined_between(self, test, branch, reader, last, registers=None, ignore=None, folded=False) -> bool:
        """Does an instruction between the branch (where `test` is read) and
        `reader` define a register `test` names (or one of `registers`)?"""
        if registers is None:
            registers = {
                int(n.name[1:]) for n in test.walk()
                if isinstance(n, Identifier) and n.name[0] == "r" and n.name[1:].isdigit()
            }

        if not registers:
            return False

        # Only a definition that can run between the two matters: its block is
        # reachable from the branch and reaches the reader.
        owner = self._instruction_owner()
        start, end = owner.get(branch), owner.get(reader)

        if start is None or end is None:
            return False

        # The CFG's edges do not change while this pass runs: a block's reach is the same on every call
        # (98/2619 `beginWork`: 180 000 calls rebuilt it, two thirds of the render time).
        forward = self._reach(start, forward=True)
        backward = self._reach(end, forward=False)

        for blk in forward & backward:
            for i in blk.instructions:
                # (the reader reads before it writes)
                if i is last or i is ignore or i is reader or i.dest_reg not in registers:
                    continue
                # A write folded into its readers (never printed) leaves the
                # register as it was, as far as the text is concerned.
                if not folded and (
                        i.definition_used and i.statement is None and not has_side_effects(i.value)
                        and not is_unfolded_literal_definition(i)
                ):
                    continue
                if blk is start and blk is not end and i.address < branch.address:
                    continue
                if blk is end and blk is not start and i.address > reader.address:
                    continue
                if blk is start and blk is end and not branch.address < i.address < reader.address:
                    continue
                return True

        return False

    @staticmethod
    def _redefined_after(block, position: int, *expressions) -> bool:
        """True if an instruction after `block.instructions[position]` defines a
        register that one of `expressions` reads by name."""
        for later in block.instructions[position + 1:]:
            if later.dest_reg is None:
                continue

            if any(_mentions_register(expression, later.dest_reg) for expression in expressions):
                return True

        return False

    def _single_result(self, body: SequenceRegion, dest_reg: int) -> Any:
        children = [
            c for c in body.children
            if not (isinstance(c, BasicBlock) and not c.instructions)
        ]
        if not children or not all(isinstance(c, BasicBlock) for c in children):
            return None  # only handle flat all-BasicBlock arms for now

        last_block = cast(BasicBlock, children[-1])
        if not last_block.instructions:
            return None

        result = last_block.instructions[-1]
        if result.dest_reg != dest_reg or not isinstance(result.value, Expression):
            return None
        if not result.definition_used:
            return None

        # Every instruction across the whole arm except this final
        # merge write must be non-observable as its own statement.
        # `.statement is not None` alone isn't sufficient: an
        # instruction can be independently observable (a call's side
        # effect, an assignment's mutation) without yet having been
        # promoted to its own .statement node at this point in the
        # pipeline - the Printer falls back to printing such
        # instructions as bare expression statements from .value
        # directly. Also reject by expression type, same as
        # BooleanChainRegionPass._is_pure, so a call sitting earlier
        # in the arm can't be silently absorbed into the folded
        # ConditionalExpression's operand tree.
        for blk in cast(list[BasicBlock], children):
            for instr in blk.instructions:
                if instr is result:
                    continue
                # Another write of the arm that a reader behind the `if` already holds (`t = x + 10; u = y` with
                # both read after): the ternary stands for one register only, so deleting the arm would leave
                # that reader with the arm's value on every path (F-471).
                if instr.join_read_address > result.address and instr.definition_used and instr.dest_reg != result.dest_reg:
                    return None
                if instr.statement is not None:
                    return None
                if has_side_effects(instr.value):
                    return None
                # A printed array/object literal definition is pure, but the
                # merge write usually reads it by name (`r7[r2]`): absorbing
                # the arm would delete the only statement that builds it
                # (see `is_unfolded_literal_definition`).
                if is_unfolded_literal_definition(instr):
                    return None

        # Any other PRINTED definition is deleted with the arm too, and
        # whatever read its register by name would be left dangling: fold it
        # into the arm's value (`(r7 - 0.1379) / 7.787`) or refuse.
        absorbed = absorb_arm_definitions(
            self.cfg, [i for blk in cast(list[BasicBlock], children) for i in blk.instructions], result,
        )

        if absorbed is None:
            return None

        return last_block, result, absorbed
