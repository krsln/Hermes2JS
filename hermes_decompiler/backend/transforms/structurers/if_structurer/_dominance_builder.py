from __future__ import annotations

from typing import Any, cast

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import (
    IfRegion,
    LoopRegion,
    SequenceRegion,
    TryRegion,
)
from hermes_decompiler.backend.transforms.shared import negate_condition, is_loop_guard_shaped
from hermes_decompiler.backend.transforms.structurers import RegionStructurer
from hermes_decompiler.core.Exceptions import StructurerInvariantError
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.statements import BreakStatement
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch, TerminatorJump, TerminatorReturn
from ._predicates import (
    is_backward_branch, is_constant_comparison, is_typeof_test, representative_block, same_case_subject,
    same_constant_test,
)

logger = get_logger(__name__)


class _DominanceIfBuilder(RegionStructurer):
    """Converts BasicBlocks ending in a ConditionalBranch into IfRegions.

    Two CFG shapes are recognized:

    1. No else::

           if (C) goto MERGE;
           THEN
           MERGE:

       becomes::

           if (!C) { THEN }

    2. If/else::

           if (C) goto ELSE;
           THEN
           goto MERGE;
           ELSE:
               ELSE_BODY
           MERGE:

       becomes::

           if (C) { ELSE_BODY } else { THEN }

    Loop header blocks are excluded - their ConditionalBranch is
    consumed later by LoopConditionExtractor when building
    while/do-while regions.

    then/else membership is decided by dominance (see `_convert`), not
    by position in `region.children`, so else-if chains and any block
    layout the compiler chose are handled without special-casing.

    Purely structural: only decides which blocks become then/else of a
    new IfRegion and splices the tree accordingly. Condition-shape
    rewrites (`&&`/`||` folding, cascade recovery) are
    `_CompoundConditionFolder`'s job and always run after this builder
    (see `IfStructurer.run`).
    """

    def __init__(self, graph, cfg) -> None:
        super().__init__(graph, cfg)

        self._address_to_block: dict[int, BasicBlock] = {}

        for block in cfg.blocks:
            known = self._address_to_block.get(block.address)

            # A bare `break` split off a loop block carries that block's address (LoopBreakStructurer,
            # shape D): a jump to the address means the block, never the break (98/14187 `onStart`).
            if known is None or not self._is_bare_break(block):
                self._address_to_block[block.address] = block

    @staticmethod
    def _is_bare_break(block: BasicBlock) -> bool:
        return (
                len(block.instructions) == 1
                and isinstance(getattr(block.instructions[0], "statement", None), BreakStatement)
        )

    # -------------------------------------------------------------

    def run(self) -> None:
        """Structure the tree, then re-sweep for residual branches.

        A second sweep (not a fixed-point loop) is required: the first
        pass can leave a freshly created else-arm's own residual
        branch unconverted, since that branch didn't exist yet when
        the sweep reached it. One extra sweep always catches it, since
        at most one new residual is introduced per level of `&&`/`||`
        nesting; deeper nesting is folded afterward by
        `_CompoundConditionFolder`, not built fresh here.
        """
        self._visit(self.graph.root, exclude=frozenset())
        self._visit(self.graph.root, exclude=frozenset())
        self.dump_region_tree_if_debug(type(self).__name__)

    # -------------------------------------------------------------
    # Tree traversal
    # -------------------------------------------------------------

    def _visit(self, region, exclude: frozenset) -> None:
        """Recursively structure conditional blocks throughout region."""

        if isinstance(region, SequenceRegion):
            self._structure_sequence(region, exclude)

            for child in region.children:
                self._visit(child, frozenset())

            return

        if isinstance(region, LoopRegion):
            exclude = (
                frozenset({region.header_block})
                if is_loop_guard_shaped(region.header_block, region)
                else frozenset()
            )
            self._visit(region.body, exclude)
            return

        if isinstance(region, IfRegion):
            self._visit(region.then_body, frozenset())

            if region.else_body:
                self._visit(region.else_body, frozenset())

            return

        if isinstance(region, TryRegion):
            self._visit(region.try_body, frozenset())

            region_catch = region.catch
            if region_catch is not None:
                self._visit(region_catch.body, frozenset())

            region_finally = region.finally_
            if region_finally is not None:
                self._visit(region_finally.body, frozenset())

            return

        if hasattr(region, "body"):
            self._visit(region.body, frozenset())

    # -------------------------------------------------------------
    # Sequence conversion
    # -------------------------------------------------------------

    def _structure_sequence(self, region: SequenceRegion, exclude: frozenset) -> None:
        """Convert eligible conditional blocks in region.children.

        Repeatedly converts the leftmost eligible block, restarting
        after each conversion since the list is mutated in place.
        Blocks where `_convert` bails out are tracked in `failed` and
        never retried, since `_convert` leaves them unchanged and the
        next search would otherwise find the same candidate forever.
        """

        failed: set = set()

        while True:

            block = self._find_candidate(region, exclude | failed, self.cfg.kept_exits)

            if block is None:
                return

            if not self._convert(region, block):
                failed.add(block)

    # -------------------------------------------------------------

    @staticmethod
    def _find_candidate(region: SequenceRegion, exclude: frozenset, kept: dict) -> BasicBlock | None:
        """Return the first convertible conditional block, or None."""

        for item in region.children:

            if not isinstance(item, BasicBlock):
                continue

            if item in exclude:
                continue

            if item in kept:
                continue

            if not isinstance(item.terminator, TerminatorConditionalBranch):
                continue

            if is_backward_branch(item):
                # Loop machinery (guard/continue test), never a
                # genuine forward if/goto-merge residual. Must stay
                # untouched here so LoopConditionExtractor (runs later,
                # in region_passes) can recognize it as the loop guard.
                continue

            return item

        return None

    # -------------------------------------------------------------

    @staticmethod
    def _is_break_stub(block: BasicBlock) -> bool:
        """The block `LoopBreakStructurer` made for an `if (c) break;`: it keeps its branch block's address but is
        no node of the dominator tree, so it follows the item before it like an address-less block."""
        return (
            len(block.instructions) == 1
            and getattr(block.instructions[0].entry, "bytecode", "") == "<synthetic>: BreakStatement"
        )

    def _convert(self, region: SequenceRegion, block: BasicBlock) -> bool:
        """Try to convert `block` into an IfRegion; return success.

        Classifies every item after `block` by dominance rather than
        list position: an item is "then" iff dominated by the
        fallthrough block, and "else" iff dominated by the branch
        target - regardless of how the compiler interleaved the two
        arms in the flat sequence, or where `merge_block` sits. This
        also subsumes the single-entry check: an item with a
        predecessor outside its claimed side simply fails the
        `dominates()` test below and the candidate correctly bails.
        """

        branch = block.terminator
        if not isinstance(branch, TerminatorConditionalBranch):
            raise StructurerInvariantError(
                f"expected block {block.id} to end in TerminatorConditionalBranch, "
                f"got {type(branch).__name__}"
            )

        if self.cfg.dominator_tree is None:
            # Dominator tree must be precomputed by the caller before
            # structuring runs; nothing can be safely classified without it.
            return False

        if block.instructions[-1].terminator is None:
            # Something trails the branch in its block (the placeholder of a line the parser could not read):
            # the branch is not the block's last instruction, so no `if` can take its place.
            return False

        block_index = region.children.index(block)
        then_start = block_index + 1

        if then_start >= len(region.children):
            # No fallthrough successor - can't structure safely.
            return False

        then_root = region.children[then_start]
        then_entry = representative_block(then_root)

        if then_entry is None:
            return False

        goto_block = self._address_to_block.get(branch.target)

        found = self._find_merge_block(region, block, branch, then_start, then_root, then_entry, goto_block)

        if found is None:
            return False

        merge_block = found[0]

        has_else = goto_block is not merge_block and goto_block is not None

        resolved = self._resolve_else(region, block, then_root, then_entry, goto_block, merge_block, has_else)

        if resolved is None:
            return False

        else_entry, merge_block, has_else = resolved

        # -------------------------------------------------------------
        # Classify region.children[then_start:] by dominance until the
        # merge point (or end of region) is reached.
        # -------------------------------------------------------------

        then_items, else_items, boundary = self._classify_by_dominance(
            region, then_start, then_entry, else_entry, has_else, merge_block
        )

        if has_else and not else_items:
            # else_root dominates itself and must have been classified
            # above; empty here means something upstream is
            # inconsistent. Bail rather than build a broken else.
            return False

        # A trailing unconditional jump to merge_block is the
        # compiled-away "goto past the if/else" and would otherwise
        # print as a confusing literal `goto label_N;`. Only a jump to
        # *this* merge_block, on the branch's last block, is stripped;
        # jumps elsewhere (genuine tail-merged code) are left alone -
        # that's labeled break/continue support, not handled here.
        if merge_block is not None:
            self._strip_trailing_jump_to(then_items, merge_block)
            if has_else:
                self._strip_trailing_jump_to(else_items, merge_block)

        if self._an_arm_jumps_over_what_follows(region, boundary, then_items + else_items):
            # The tree runs what follows on every path: count it, so the retries with private copies get a try.
            self.cfg.skipped_joins += 1

        self._replace_branch_with_if(region, block, branch, then_start, boundary, then_items, else_items, has_else)

        return True

    @staticmethod
    def _an_arm_jumps_over_what_follows(region, boundary: int, arms: list) -> bool:
        """Does a block of the arms jump past the statements the tree runs right behind them?

        A `case` that falls into the next one (F-435): the block they share follows the `if`, while the way of an
        unmatched value jumps round it. A jump the tree keeps as a `return` or a `break` reads the same here, so
        this only says that the copy of `copy_fallen_into_tails` is worth a try."""
        if boundary >= len(region.children):
            return False

        follower = representative_block(region.children[boundary])

        if follower is None or follower.address < 0 or all(i.value is None for i in follower.instructions):
            return False

        return any(
            successor.address > follower.address
            for item in arms
            for block in ([item] if isinstance(item, BasicBlock) else item.covered_blocks)
            for successor in block.successors
        )

    def _find_merge_block(
            self, region, block: BasicBlock, branch, then_start, then_root, then_entry,
            goto_block: BasicBlock | None,
    ) -> Any:
        """`(merge_block,)` of the branch (the block may be None), or None when the branch must stay as it is."""
        merge_block: BasicBlock | None = None

        if self.cfg.post_dominator_tree is not None:
            merge_block = self.cfg.post_dominator_tree.immediate_post_dominator(block)

        if goto_block is not None and merge_block is goto_block and self._leaves_its_loop(block, goto_block):
            # `if (x < 0) goto RET; ...rest` in a loop body, RET behind the loop: as
            # `if (!(x < 0)) { rest }` the body would simply end and the loop go on.
            # `LoopBreakStructurer` takes such an exit when it owns the target; a shared
            # `return` it does not own (96/4123: `if (n < 0 || n > 255) return null`)
            # stays a branch, and the attempt with private return copies has it.
            return None

        if merge_block is None and goto_block is not None and not isinstance(then_root, BasicBlock):
            # Post-dominance can legitimately come back empty when the
            # fallthrough side contains its own internal dead-end with
            # no CFG successor - most commonly a raw, not-yet-structured
            # `throw` inside a loop (IfStructurer runs before
            # TryStructurer, so a try/catch nested in the loop hasn't
            # been recognized yet - see
            # tryCatchInsideLoopTest/section_15085's own zero-trip loop
            # guard: "if (!(0 < items.length)) { skip } else { for
            # (...) { try { ...; if (x<0) throw ...; } catch {...} } }").
            # That dead-end being unreachable from the exit doesn't
            # mean goto_block ISN'T still the genuine shared
            # continuation for every path that DOESN'T hit it - check
            # plain forward reachability instead, which only needs ONE
            # path to confirm the connection, unlike post-dominance
            # (which correctly, for its own stricter purpose, requires
            # EVERY path to agree).
            #
            # Deliberately restricted to `then_root` already being a
            # structured Region (a LoopRegion here, but any Region
            # qualifies), NOT a bare BasicBlock: a raw block's own
            # pending conditional branch can ALSO directly reach
            # `goto_block` via its OWN alternate arm - reachable, but
            # not because it's a shared merge point, only because it's
            # one option among several a still-unstructured comparison
            # chain could take (see switchTest/section_15056's `case 3:
            # case 4:` fallthrough chain, whose own cascading
            # `if (3!==x) { if (4!==x) {...} }` shape relies on
            # `has_else=True` at EVERY link for SwitchStructurer to
            # recognize it afterward - this fallback firing there
            # collapses that chain into a differently-shaped, still
            # correct but no-longer-recognizable nested if/else).
            # `representative_block`'s own single-block value is what
            # would get reached via `then_root.terminator`, not some
            # separate, already-resolved "the region eventually exits
            # here" edge the way a Region's own back-edge/break
            # machinery provides - so the same reachability check
            # means something entirely different (and unreliable) for
            # it.
            if self._is_reachable(then_entry, goto_block):
                merge_block = goto_block

        if self._arm_joins_the_target(
                region, then_start, then_root, then_entry, goto_block, merge_block, block, branch
        ):
            # The fallthrough arm itself flows into the branch target, so
            # the target is the join, not an `else` arm. The post-dominator
            # can miss it when another path of the arm leaves the region
            # (`if (a) { if (b) break; } x();` with `x` the loop latch).
            # Gated on such a carved-out exit: a plain case-fallthrough
            # chain (`switchTest`) needs `has_else` at every link.
            merge_block = goto_block

        if merge_block is None and self._is_entered_from_outside_its_handler(block, goto_block):
            # Code of a `catch` that something outside the handler jumps into is the code after the
            # `try`, not an `else` arm of the catch's own test (98/6705: the `if (!(e instanceof Error))`
            # guard falls out of the catch into what the `try` body also jumps to).
            merge_block = goto_block

        if merge_block is None and goto_block is not None:
            merge_block = self._join_of_both_arms(block, then_entry, goto_block)

        if merge_block is not goto_block and goto_block is not None and self._joins_but_for_kept_exits(then_entry, goto_block):
            merge_block = goto_block

        return (merge_block,)

    def _joins_but_for_kept_exits(self, then_entry: BasicBlock, goto_block: BasicBlock) -> bool:
        """Does the fall-through arm run into the branch target on every way but a labelled exit that goes past it?

        `skip: { if (a !== null) { for (...) { if (c) break skip; } } x = n + 10; }`: the exit keeps the
        post-dominator behind the block, so the target read as an `else` arm and the code behind the loop ran on the
        `a === null` way only (F-472)."""
        kept = self.cfg.kept_exits

        if not kept:
            return False

        dominators = self.cfg.dominator_tree
        seen = {then_entry}
        todo = [then_entry]
        joins = skips = False

        while todo:
            current = todo.pop()

            if not dominators.dominates(then_entry, current):
                return False

            for successor in current.successors:
                if successor is goto_block:
                    joins = True
                elif kept.get(current) is successor:
                    skips = True
                elif successor not in seen:
                    seen.add(successor)
                    todo.append(successor)

        return joins and skips

    def _resolve_else(self, region, block, then_root, then_entry, goto_block, merge_block, has_else) -> Any:
        """`(else_entry, merge_block, has_else)` once the branch target is placed, None when it cannot be."""
        else_entry = None

        if has_else and goto_block is not None:

            else_root = self.graph.find_covering_item(region, goto_block)

            if (
                    else_root is None
                    # Nothing of REST jumps to T itself (those jumps would stay `goto`s next to the `if`).
                    and not any(
                pred is not block and self.cfg.dominator_tree.dominates(then_entry, pred)
                for pred in goto_block.predecessors
            )
                    and self._finishing_the_arm_reaches(region, goto_block)
            ):
                # `if (c) goto T; REST` at the end of an arm whose finish runs T next: the target is no
                # sibling here, it is what follows the enclosing `if`s, so the branch only skips REST
                # (98/2186 `splitGradients`, 98/3265 `dispatchEvent`). No `else`: `if (!c) { REST }`.
                merge_block = goto_block
                has_else = False
            elif else_root is None or else_root is then_root:
                # goto target isn't a distinct sibling in this region -
                # bail rather than guess.
                return None
            else:
                else_entry = representative_block(else_root)

        return else_entry, merge_block, has_else

    def _replace_branch_with_if(self, region, block, branch, then_start, boundary, then_items, else_items, has_else) -> None:
        """Moves the classified items into an `IfRegion` that takes the place of `block`'s branch."""
        # Prefer RegionGraph mutation APIs so covered_blocks stays in sync.
        self.graph.splice_out(region, then_start, boundary)

        then_body = SequenceRegion()
        else_body = SequenceRegion() if has_else else None

        if has_else and else_body is not None:

            self.graph.transfer(then_items, else_body)
            self.graph.transfer(else_items, then_body)

            condition = branch.condition

        else:

            self.graph.transfer(then_items, then_body)

            condition = negate_condition(branch.condition)

        if_region = IfRegion()
        if_region.condition = condition
        if_region.source_block = block
        if_region.then_body = then_body
        if_region.else_body = else_body

        # The ConditionalBranch is now represented by the IfRegion.
        if block.instructions[-1].terminator is None:
            raise StructurerInvariantError(
                f"block {block.id}'s last instruction lost its terminator "
                "before the IfRegion could replace it"
            )
        block.instructions.pop()
        block.terminator = None

        insert_at = region.children.index(block) + 1
        self.graph.insert_at(region, insert_at, if_region)

    # -------------------------------------------------------------
    # Reachability fallback (see `_convert`'s own comment)
    # -------------------------------------------------------------

    def _classify_by_dominance(self, region, then_start, then_entry, else_entry, has_else, merge_block) -> Any:
        """Sort `region.children[then_start:]` into the fall-through arm and the branch-target arm by dominance,
        up to the merge point (or the end of the region): `(then_items, else_items, boundary)`."""
        dominators = self.cfg.dominator_tree

        then_items: list = []
        else_items: list = []

        index = then_start
        boundary = len(region.children)
        last_side: list | None = None

        while index < len(region.children):

            item = region.children[index]

            if item is merge_block:
                boundary = index
                break

            rep = representative_block(item)

            if rep is not None and last_side is not None and (rep.address < 0 or self._is_break_stub(rep)):
                # A region made only of synthetic blocks (`if (c) break;`
                # after the loop structurers ran) has no node in the
                # dominator tree. It stays with the item it follows:
                # that item's conditional branch is what it replaced.
                last_side.append(item)

            elif dominators.dominates(then_entry, rep):
                then_items.append(item)
                last_side = then_items

            elif has_else and dominators.dominates(else_entry, rep):
                else_items.append(item)
                last_side = else_items

            else:
                # Neither side dominates - this is the true merge
                # point. `merge_block` is only a heuristic shortcut for
                # finding it in advance and can legitimately differ,
                # e.g., when a break (or other loop-exit edge) already
                # carved out into its own region bypasses the merge on
                # the raw CFG. Safe to stop here regardless, since
                # `then_root` always self-dominates and is guaranteed
                # to already be in `then_items` by this point.
                boundary = index
                break

            index += 1

        return then_items, else_items, boundary

    def _is_entered_from_outside_its_handler(self, block: BasicBlock, goto_block: BasicBlock | None) -> bool:
        """Is the target of a `catch`'s own test also jumped into from outside the handler? Then it is the code
        after the `try`, not an `else` arm of the test (98/6705)."""
        if goto_block is None or not goto_block.successors:
            return False

        dominators = self.cfg.dominator_tree

        return (
            not dominators.dominates(block, goto_block)
            and any(not dominators.dominates(block, pred) for pred in goto_block.predecessors if pred is not block)
            and self._in_handler(block)
        )

    def _arm_joins_the_target(self, region, then_start, then_root, then_entry, goto_block, merge_block, block,
                              branch) -> bool:
        """Is the branch target the join of the fall-through arm (so no `else` arm, and `merge_block` becomes it)?

        True when the arm itself runs into the target although post-dominance does not name it: one clause for each
        shape the compiler gives such a join (an arm that leaves the region, an arm test that jumps to the target, a
        loop that ends into it, a returning target, ...), each explained where it stands.
        """
        return (
                goto_block is not None
                and goto_block is not merge_block
                and (
                self._arm_joins_by_its_own_exit(region, then_start, then_root, then_entry, goto_block, merge_block, block, branch)
                or self._arm_joins_a_returning_target(region, then_start, then_root, then_entry, goto_block, merge_block, block, branch)
                or self._arm_joins_after_private_returns(region, then_start, then_root, then_entry, goto_block, merge_block, block, branch)
                or self._arm_joins_the_latch(region, goto_block, merge_block)
                or self._arm_joins_the_rest_of_the_body(region, then_entry, goto_block, merge_block, block, branch)
        )
                and any(
            pred is not block and self.cfg.dominator_tree.dominates(then_entry, pred)
            for pred in goto_block.predecessors
        )
        )

    def _arm_joins_the_latch(self, region, goto_block, merge_block) -> bool:
        """`for (...) { if (a) continue; if (b) return x; rest }`: the branch skips to the latch of the loop, and the
        `return` leaves no post-dominator to name it. As an `else` arm the latch would run on the branch's own path
        only, and the rest of the body would lose it (F-441). A latch that is a bare jump back has nothing to lose.
        With a `break` in place of the `return` the post-dominator lies behind the loop, which names it no better
        (F-464)."""
        if len(goto_block.instructions) < 2:
            return False

        loop = region.parent

        while loop is not None and not isinstance(loop, LoopRegion):
            loop = loop.parent

        return (
            loop is not None
            and goto_block in loop.latches
            and (merge_block is None or (merge_block not in loop.covered_blocks and not self._is_left_two_ways(loop, merge_block)))
            and (
                any(child is goto_block for child in region.children)
                or self._finishing_the_arm_reaches(region, goto_block)
            )
        )

    @staticmethod
    def _is_left_two_ways(loop, merge_block) -> bool:
        """Does the loop reach `merge_block` both by a plain test and through an exit block of its own (99/2859: the
        flag of a `return true`)? With the latch inside an arm one of the two ways is dropped."""
        return any(e is not merge_block and e.successors == [merge_block] for e in loop.exits) and any(
            isinstance(block.terminator, TerminatorConditionalBranch)
            and block not in loop.latches
            and merge_block in block.successors
            for block in loop.covered_blocks
        )

    def _arm_joins_the_rest_of_the_body(self, region, then_entry, goto_block, merge_block, block, branch) -> bool:
        """`for (...) { if (a) { if (b) continue; if (c) return x; } rest }`: the arm falls into `rest`, and its
        other exits leave no post-dominator to name it. As an `else` arm `rest` would run on the branch's own path
        only (F-443)."""
        if merge_block is not None or not goto_block.successors or is_constant_comparison(branch.condition):
            return False

        loop = region.parent

        while loop is not None and not isinstance(loop, LoopRegion):
            loop = loop.parent

        if (
                loop is None
                or goto_block is loop.header_block
                or goto_block in loop.latches
                or not any(child is goto_block for child in region.children)
                or not self._arm_falls_into(then_entry, goto_block, block)
        ):
            return False

        dominators = self.cfg.dominator_tree
        arm = [b for b in self.cfg.blocks if dominators.dominates(then_entry, b)]

        # The arm is all in front of `rest` (an exit may lie behind it) and leaves only for `rest`, for a latch or
        # for an exit: a jump anywhere else would be dropped as if it meant "go on behind the `if`" (96/7583).
        return all(
            (b.address < goto_block.address or not b.successors)
            and all(
                successor in arm or successor is goto_block or successor in loop.latches or not successor.successors
                for successor in b.successors
            )
            for b in arm
        )

    def _arm_joins_by_its_own_exit(self, region, then_start, then_root, then_entry, goto_block, merge_block, block, branch) -> bool:
        """The arm leaves the region, or its test jumps to the target (the first four shapes)."""
        return (
                self._arm_leaves_the_region(region, then_start, goto_block)
                or (
                    # Only once shared returns were given private copies:
                    # until then the arm's own exit can still be the block
                    # the else side owns, and a join would drop it silently.
                    getattr(self.cfg, "duplicated_returns", False)
                    and merge_block is None
                    and self._arm_tests_into(then_entry, goto_block)
                )
                or (
                    # `if (a) { if (b) return x; else goto tail } tail`: the arm's
                    # own test jumps to the code the outer branch skips to, and
                    # that code goes on (no exit block): it is the join.
                    merge_block is None
                    and goto_block.successors
                    and not self._reaches_itself(then_entry)
                    and (
                            self._arm_tests_into(then_entry, goto_block)
                            or self._arm_runs_into(then_entry, goto_block, block)
                    )
                )
                or (
                    # The stubs of a loop body were laid out behind the arm's tests (the `loop_stubs` rung): a
                    # test of the arm that jumps to the branch target says the target follows the `if`, the
                    # arm's other paths all `continue` (98/8045). Without that layout a loop body is always on a
                    # cycle and this reading is left to the clauses above.
                    getattr(self.cfg, "loop_stubs", False)
                    and merge_block is None
                    and goto_block.successors
                    and any(
                        pred is not block
                        and isinstance(pred.terminator, TerminatorConditionalBranch)
                        and pred.terminator.target == goto_block.address
                        and self.cfg.dominator_tree.dominates(then_entry, pred)
                        for pred in goto_block.predecessors
                    )
                )
                or (
                    # The arm is one such stub: it only jumps back to the loop header, so the branch target
                    # follows the `if` however many other tests enter it.
                    getattr(self.cfg, "loop_stubs", False)
                    and merge_block is None
                    and len(then_entry.successors) == 1
                    and isinstance(then_entry.terminator, TerminatorJump)
                    and then_entry.successors[0].address <= then_entry.address
                    and then_entry.predecessors == [block]
                )
        )

    def _arm_joins_a_returning_target(self, region, then_start, then_root, then_entry, goto_block, merge_block, block, branch) -> bool:
        """The target is a `return` the arm runs or tests into, or a loop ends into it."""
        return (
                (
                    # `if (a) { ...; x(); } return null` where the branch skips to a
                    # shared `return` and the arm's last block runs on into it: the
                    # `return` follows the `if`; as an `else` arm it would leave the
                    # arm's end without it.
                    merge_block is None
                    and not goto_block.successors
                    and isinstance(goto_block.terminator, TerminatorReturn)
                    and self._arm_runs_into(then_entry, goto_block, block, outside_loops=True)
                )
                or (
                    # `if (a) { ...; if (!ok) throw e; } return body`: the arm's own test jumps to
                    # a `return` that is a whole body (98/9633: the object built after the
                    # `signal` check), and the arm ends in a `throw` otherwise. The body follows
                    # the `if`; as an `else` arm it would be reached by a `goto` from the test.
                    merge_block is None
                    and not goto_block.successors
                    and isinstance(goto_block.terminator, TerminatorReturn)
                    and len(goto_block.instructions) > 2
                    and not self._reaches_itself(then_entry)
                    and self._arm_tests_into(then_entry, goto_block)
                )
                or (
                    # `if (n > 0) { for (...) { ... } } tail`: the loop the guard
                    # skips ends into the very code the guard jumps to (its exit
                    # edge is the one of `tail`), so `tail` follows the `if`.
                    # Other exits of the loop (a `return`, a `break` elsewhere)
                    # make the post-dominator a later block, which hides it.
                    isinstance(then_root, LoopRegion)
                    and goto_block.successors
                    and self._arm_runs_into_after_loop(then_entry, goto_block, block)
                )
                or (
                    # `if (a) goto T; ...; if (b) goto T; return x; T: <body>; return y`: the arm's
                    # last test jumps to the branch target and falls into a lone `return`; the
                    # body follows the `if` (96/8976: the `typeof r === "number"` re-test).
                    merge_block is None
                    and isinstance(goto_block.terminator, TerminatorReturn)
                    and goto_block.instructions
                    and self._arm_tests_into_past_a_return(then_entry, goto_block, branch.condition)
                )
        )

    def _arm_joins_after_private_returns(self, region, then_start, then_root, then_entry, goto_block, merge_block, block, branch) -> bool:
        """The arm falls into the target once the returns have private copies, or its guard falls into it."""
        return (
                (
                            # Only once the shared returns were copied (a retry): the arm's other exits
                            # are real `return`s then, so an arm that runs on into the branch target
                            # leaves the target after the `if`, not in an `else` arm that would print it
                            # on the branch's own path only (98/10128, 96/11046: the loop tail entered by
                            # the `is()` test and fallen into by the last check).
                            (
                                    not is_constant_comparison(branch.condition)
                                    or self._arm_retests_constant(then_entry, goto_block, branch.condition)
                                    or self._arm_falls_into_after_private_returns(then_entry, goto_block, block)
                            )
                            and goto_block.successors
                            and self._arm_falls_into(
                        then_entry, goto_block, block,
                        exits_must_return=not getattr(self.cfg, "duplicated_returns", False),
                    )
                )
                or (
                    # `if (a) { if (b) return x; } tail`: the arm's guard
                    # falls through into the very code the outer branch
                    # jumps to, which only ends the function, so no
                    # post-dominator exists to say it is a join.
                    merge_block is None
                    and self._arm_guard_falls_into(region, then_entry, goto_block, block)
                )
        )

    def _finishing_the_arm_reaches(self, region: SequenceRegion, target: BasicBlock) -> bool:
        """True when finishing `region` (an arm, or the body of an `if`) runs `target` next: up the
        enclosing `if`s while the region is the last thing of its sequence, then the first block of the item that
        follows. Only `if` arms count; a loop body, a `try` or a `switch` finish elsewhere."""
        sequence = region

        while True:
            parent = getattr(sequence, "parent", None)

            if not isinstance(parent, IfRegion):
                return False

            holder = getattr(parent, "parent", None)

            if not isinstance(holder, SequenceRegion) or not any(c is parent for c in holder.children):
                return False

            index = next(i for i, c in enumerate(holder.children) if c is parent)

            if index + 1 < len(holder.children):
                return representative_block(holder.children[index + 1]) is target

            sequence = holder

    def _arm_tests_into(self, then_entry: BasicBlock, goto_block: BasicBlock) -> bool:
        """True if a conditional branch inside the fallthrough arm jumps to
        `goto_block` (`a || b` shape: both tests share the target)."""
        dominators = self.cfg.dominator_tree
        return any(
            isinstance(pred.terminator, TerminatorConditionalBranch)
            and pred.terminator.target == goto_block.address
            and dominators.dominates(then_entry, pred)
            and not is_constant_comparison(pred.terminator.condition)
            for pred in goto_block.predecessors
        )

    def _arm_retests_constant(self, then_entry: BasicBlock, goto_block: BasicBlock, condition) -> bool:
        """True if a test inside the fallthrough arm compares the same value with the SAME constant as
        `condition` and falls into `goto_block` (`if (0 !== r6) goto T; ...; r6 = f(); if (0 === r6) ...; T:`), or
        if `condition` is a `typeof` test and the arm's test is of anything else."""
        dominators = self.cfg.dominator_tree

        return any(
            isinstance(pred.terminator, TerminatorConditionalBranch)
            and pred.terminator.target != goto_block.address
            and dominators.dominates(then_entry, pred)
            and (
                    same_constant_test(condition, pred.terminator.condition)
                    # `typeof x !== "object"` is a kind test, never a `case` label: any other test of the arm
                    # that falls into the target makes the target the join (98/4239 `keyExtractor`).
                    or (is_typeof_test(condition) and not same_case_subject(condition, pred.terminator.condition))
                    # The `typeof` kept in a register that the target tests again (`r5 !== "object"` here,
                    # `r5 !== "number"` at the target: 96/1139 `processColor`).
                    or (
                            is_constant_comparison(condition)
                            and isinstance(goto_block.terminator, TerminatorConditionalBranch)
                            and same_case_subject(condition, goto_block.terminator.condition)
                            and not same_case_subject(condition, pred.terminator.condition)
                            and not same_constant_test(condition, goto_block.terminator.condition)
                    )
            )
            for pred in goto_block.predecessors
        )

    def _arm_tests_into_past_a_return(self, then_entry: BasicBlock, goto_block: BasicBlock, condition) -> bool:
        """True if a test inside the fallthrough arm jumps to `goto_block` and falls into a lone `return`."""
        dominators = self.cfg.dominator_tree

        return any(
            isinstance(pred.terminator, TerminatorConditionalBranch)
            and pred.terminator.target == goto_block.address
            and dominators.dominates(then_entry, pred)
            # Two tests of ONE subject against constants are the labels of a `switch`.
            and not same_case_subject(condition, pred.terminator.condition)
            and any(
                s is not goto_block and self._is_lone_return(s.address)
                for s in pred.successors
            )
            for pred in goto_block.predecessors
        )

    def _arm_falls_into(self, then_entry: BasicBlock, goto_block: BasicBlock, block: BasicBlock,
                        exits_must_return: bool = False) -> bool:
        """True if a block of the fallthrough arm falls through into `goto_block` (a plain block, or a
        test whose taken edge goes elsewhere).

        `exits_must_return`: without copied returns, only a test whose taken edge is a lone `return`
        counts, and only the arm's first block (96/890: `if (a) goto T; r0 = f(); if (r0 != null) return r0; T: ...`)."""
        dominators = self.cfg.dominator_tree
        return any(
            pred is not block
            and (
                    (pred.terminator is None and not exits_must_return)
                    # A guard `LoopBreakStructurer` already took out of the block (`if (r11) return r2;` in
                    # the loop body): its branch is gone but the edges to the lone `return` and on into the
                    # target stay (96/12510 `sortRoutes`, once `A && B` is one test).
                    or (
                            pred.terminator is None
                            and exits_must_return
                            and pred is then_entry
                            and len(pred.successors) == 2
                            and goto_block in pred.successors
                            and any(
                        self._is_lone_return(x.address)
                        for x in pred.successors if x is not goto_block
                    )
                    )
                    or (
                            isinstance(pred.terminator, TerminatorConditionalBranch)
                            and pred.terminator.target != goto_block.address
                            and (
                                    not exits_must_return
                                    or (
                                            (pred is then_entry or self._returns_privately(pred, then_entry,
                                                                                           goto_block))
                                            and (
                                                    (
                                                            self._is_lone_return(pred.terminator.target)
                                                            and min(x.address for x in pred.successors)
                                                            == goto_block.address
                                                    )
                                                    or self._is_closed_returning_region(pred, goto_block)
                                            )
                                    )
                            )
                    )
            )
            and goto_block.address > pred.address
            and dominators.dominates(then_entry, pred)
            for pred in goto_block.predecessors
        )

    def _arm_falls_into_after_private_returns(self, then_entry: BasicBlock, goto_block: BasicBlock,
                                              block: BasicBlock) -> bool:
        """The arm leaves only through `return`s of its own and runs on into `goto_block` (98/13851: the
        `r6 !== undefined` test skips to the code the arm's last guard falls into). Such a test cannot be a
        case-chain link: nothing of the arm is another branch to the target."""
        return not getattr(self.cfg, "duplicated_returns", False) and self._arm_falls_into(
            then_entry, goto_block, block, exits_must_return=True,
        )

    def _join_of_both_arms(self, block: BasicBlock, then_entry: BasicBlock, goto_block: BasicBlock) -> Any:
        """The block both arms of the test run on into, when the post-dominator cannot name it because an arm
        also leaves through a `throw` / `return` of its own (98/8536: the `then` arm throws if `some(...)`, the
        `else` arm computes the same register: both go on to `if (r12)`).

        It is entered directly from `block`'s dominance only: its immediate dominator is `block`, one
        predecessor lies in each arm and no predecessor lies outside them."""
        dominators = self.cfg.dominator_tree
        candidates = []

        for candidate in self.cfg.blocks:
            if (
                    candidate is block or candidate is then_entry or candidate is goto_block
                    or dominators.immediate_dominator(candidate) is not block
                    or candidate.address < goto_block.address and candidate.address < then_entry.address
            ):
                continue

            in_then = [p for p in candidate.predecessors if dominators.dominates(then_entry, p)]
            in_goto = [p for p in candidate.predecessors if dominators.dominates(goto_block, p)]

            if in_then and in_goto and len(in_then) + len(in_goto) == len(candidate.predecessors):
                candidates.append(candidate)

        return min(candidates, key=lambda c: c.address) if len(candidates) >= 1 else None

    def _is_closed_returning_region(self, pred: BasicBlock, goto_block: BasicBlock) -> bool:
        """The test's taken edge enters code only it reaches, which ends in `return`s / `throw`s and never gets to
        `goto_block` (98/10919: `if (result !== null) { <the rest of the function> }` after the arm that falls
        into `goto_block`): the region is the body of the test and the arm runs on into `goto_block` after it."""
        target = next((b for b in self.cfg.blocks if b.address == cast(Any, pred.terminator).target), None)

        if target is None or list(target.predecessors) != [pred]:
            return False

        region = {target}
        pending = [target]

        while pending:
            for successor in pending.pop().successors:
                if successor is goto_block or successor is pred:
                    return False

                if successor not in region:
                    region.add(successor)
                    pending.append(successor)

        # Entered only through the test: every predecessor of a block of the region is in it (or is the test).
        return all(p is pred or p in region for block in region for p in block.predecessors)

    def _returns_privately(self, pred: BasicBlock, then_entry: BasicBlock, goto_block: BasicBlock) -> bool:
        """The test's taken edge goes to a `return` nothing else reaches, and it is the ONLY way out of the
        arm besides `goto_block` (96/5301: `x?.key != null` is three blocks into the arm, its `return x.key` is
        its own).

        An arm with more exits (96/4144: three returns, one at the arm's first block) is left to the retries
        that copy the returns: the arm then took in the code after `goto_block` and the tail merge moved the
        `return` of its first exit away, so the code ran on."""
        dominators = self.cfg.dominator_tree
        target = next((b for b in self.cfg.blocks if b.address == cast(Any, pred.terminator).target), None)

        if target is None or list(target.predecessors) != [pred]:
            return False

        for block in self.cfg.blocks:
            if block.address >= goto_block.address or not dominators.dominates(then_entry, block):
                continue

            for successor in block.successors:
                if successor is goto_block or successor is target:
                    continue

                if dominators.dominates(then_entry, successor) and not self._is_lone_return(successor.address):
                    continue

                # Another exit of the arm that is its own, too (`beside-icon` -> `return true`, `below-icon`
                # -> `return false`: 96/13262): the tail merge keeps a `return` a test jumps to (F-210).
                if self._is_lone_return(successor.address) and list(successor.predecessors) == [block]:
                    continue

                return False

        return True

    def _in_handler(self, block: BasicBlock) -> bool:
        """True if `block` is reached from an exception handler's entry (a block with no predecessor)."""
        for entry in self.cfg.exception_handlers:
            handler = entry["handler_block"]

            if handler is not None and (handler is block or self._is_reachable(handler, block)):
                return True

        return False

    def _is_lone_return(self, address: int) -> bool:
        target = next((b for b in self.cfg.blocks if b.address == address), None)

        return (
                target is not None
                and not target.successors
                and isinstance(target.terminator, TerminatorReturn)
        )

    def _arm_runs_into(self, then_entry: BasicBlock, goto_block: BasicBlock, block: BasicBlock,
                       outside_loops: bool = False) -> bool:
        """True if a plain block of the fallthrough arm runs on into `goto_block`
        (`if (a) { ...; if (b) return; ...<runs into T> } T` with `a` jumping to `T`).

        `outside_loops`: only blocks that are in no loop count (a loop's exits to a shared
        `return` stay exits)."""
        dominators = self.cfg.dominator_tree
        loop_analysis = self.cfg.loop_analysis if outside_loops else None
        loops = list(loop_analysis.loops.values()) if loop_analysis is not None else []
        return any(
            pred is not block
            and (
                    pred.terminator is None
                    # the arm's last block jumps over what follows it (`new SemVer(x); jmp T`, 98/8188)
                    or (isinstance(pred.terminator, TerminatorJump) and pred.terminator.target == goto_block.address)
            )
            and dominators.dominates(then_entry, pred)
            and not any(pred in loop.members for loop in loops)
            for pred in goto_block.predecessors
        )

    def _leaves_its_loop(self, block: BasicBlock, target: BasicBlock) -> bool:
        """Is `block` inside a loop (not its header test) and `target` outside it?"""
        loop_analysis = self.cfg.loop_analysis

        if loop_analysis is None:
            return False

        return any(
            block in loop.members
            and block is not loop.header
            and target is not loop.header
            and target not in loop.members
            for loop in loop_analysis.loops.values()
        )

    def _arm_runs_into_after_loop(self, then_entry: BasicBlock, goto_block: BasicBlock, block: BasicBlock) -> bool:
        """True if a block of the loop arm (its exit test) falls through into `goto_block`,
        the code the guard `block` jumps over the loop to."""
        dominators = self.cfg.dominator_tree
        return any(
            pred is not block
            and isinstance(pred.terminator, TerminatorConditionalBranch)
            and pred.terminator.target != goto_block.address
            and dominators.dominates(then_entry, pred)
            for pred in goto_block.predecessors
        )

    def _arm_guard_falls_into(self, region, then_entry: BasicBlock, goto_block: BasicBlock, region_block=None) -> bool:
        """True if `goto_block` ends the function and a conditional branch
        inside the fallthrough arm reaches it by falling through (its taken
        edge goes elsewhere)."""
        if goto_block.successors:
            return False

        # A loop's own exits and back edges are not guards (the exit would be
        # taken for the loop's join): leave those to the loop structurers.
        if self._reaches_itself(then_entry):
            return False

        dominators = self.cfg.dominator_tree

        # No code of the arm may be laid out after the join: it would be left
        # outside the `if` (the arm's own code resumes behind the exit block).
        children = region.children

        if goto_block in children:
            for item in children[children.index(goto_block) + 1:]:
                rep = representative_block(item)

                if (
                        rep is not None
                        and rep.address >= 0
                        and dominators.dominates(then_entry, rep)
                        # a lone exit block is a guard's target, which
                        # `GuardExitRegionPass` moves into its `if` afterwards
                        and not (isinstance(item, BasicBlock) and not item.successors)
                ):
                    return False

        return any(
            (
                # a guard whose taken edge goes elsewhere, or a plain block that
                # runs on into the exit (`if (r5) return a; set(); <exit>`)
                    (
                            isinstance(pred.terminator, TerminatorConditionalBranch)
                            and pred.terminator.target != goto_block.address
                    )
                    or (
                            pred.terminator is None
                            and pred is not region_block
                            and isinstance(goto_block.terminator, TerminatorReturn)
                    )
            )
            and dominators.dominates(then_entry, pred)
            for pred in goto_block.predecessors
        )

    @staticmethod
    def _reaches_itself(block: BasicBlock) -> bool:
        """True if `block` lies on a CFG cycle (it is part of a loop)."""
        seen: set = set()
        stack = list(block.successors)

        while stack:
            current = stack.pop()

            if current is block:
                return True

            if current in seen:
                continue

            seen.add(current)
            stack.extend(current.successors)

        return False

    @staticmethod
    def _arm_leaves_the_region(region, then_start: int, goto_block) -> bool:
        """True if a loop-exit marker (a synthetic `break`/`continue`
        block) sits between the branch and `goto_block` in the sequence."""
        for item in region.children[then_start:]:
            if item is goto_block:
                return False
            rep = representative_block(item)
            if rep is not None and rep.address < 0:
                return True
        return False

    @staticmethod
    def _is_reachable(start: BasicBlock, target: BasicBlock) -> bool:
        """Plain forward reachability via `.successors`, ignoring
        anything structural (Regions) - a raw graph-edges BFS.

        Used only as a fallback signal when post-dominance itself came
        back `None` (see `_convert`) - deliberately weaker than
        post-dominance (only needs ONE path to connect, not every
        path), which is exactly the property needed there: a dead-end
        on some OTHER path (e.g. an unstructured `throw`) doesn't
        invalidate the genuine connection this path provides.
        """
        seen = {start}
        stack = [start]

        while stack:
            current = stack.pop()

            if current is target:
                return True

            for successor in current.successors:
                if successor not in seen:
                    seen.add(successor)
                    stack.append(successor)

        return False

    # -------------------------------------------------------------
    # Trailing-jump cleanup
    # -------------------------------------------------------------

    @staticmethod
    def _strip_trailing_jump_to(items: list, merge_block: BasicBlock) -> None:
        """Remove a trailing jump/branch to merge_block from items.

        Handles both an unconditional jump straight to `merge_block`,
        and a ConditionalBranch whose true edge targets merge_block
        (empty then-body) - dropping the terminator lets the later
        compound-condition pass fold the surrounding IfRegion cleanly.
        """
        if not items:
            return

        last = items[-1]
        if not isinstance(last, BasicBlock):
            return

        terminator = last.terminator

        # Unconditional jump to merge.
        if isinstance(terminator, TerminatorJump):
            if terminator.target != merge_block.address:
                return
            if last.instructions and last.instructions[-1].terminator is terminator:
                last.instructions.pop()
            last.terminator = None
            return

        # Conditional whose true edge is the merge (empty then).
        if isinstance(terminator, TerminatorConditionalBranch):
            if terminator.target != merge_block.address:
                return
            if any(succ is not merge_block for succ in last.successors):
                # The false edge does not reach the merge either: it enters
                # a block outside this arm (a tail shared with the sibling
                # arm). Dropping the test would drop that path silently.
                return
            # The false edge falls through; after stripping, the block
            # becomes a pure condition holder that higher-level folding
            # can turn into part of a compound expression.
            if last.instructions and last.instructions[-1].terminator is terminator:
                last.instructions.pop()
            last.terminator = None
