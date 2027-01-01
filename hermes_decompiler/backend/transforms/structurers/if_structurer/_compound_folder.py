from __future__ import annotations

from typing import Any, cast

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import (
    IfRegion,
    LoopRegion,
    Region,
    SequenceRegion,
    TryRegion,
)
from hermes_decompiler.backend.transforms.shared import negate_condition, is_loop_guard_shaped, prints_definition
from hermes_decompiler.core.Exceptions import StructurerInvariantError
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.Operators import LogicalOperator
from hermes_decompiler.ir.expressions import BinaryExpression, Identifier, UndefinedLiteral
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch, TerminatorReturn, TerminatorThrow
from ._predicates import (
    is_backward_branch,
    is_constant_comparison,
    is_empty_body,
    is_negation,
    same_case_subject,
    make_logical_and,
    make_logical_or,
    single_if_child,
    unwrap_negation,
)

logger = get_logger(__name__)


class _CompoundConditionFolder:
    """Second pass of `IfStructurer`: folds Hermes short-circuit idioms.

    Walks every SequenceRegion built by `_DominanceIfBuilder` and
    collapses the common `&&`/`||` patterns Hermes emits::

        if (C1) {
            if (C2) { BODY }
        }
                               -> if (C1 && C2) { BODY }

        if (C1) {
        } else {
            if (C2) { BODY }
        }
                               -> if (C1 || C2) { BODY }

    Empty then/else bodies holding only a single conditional jump to
    the merge point are also absorbed, eliminating the residual
    `if (x) goto label_N` that would otherwise survive into the
    printed source.

    Purely a rewrite pass - it never turns a raw BasicBlock into a new
    IfRegion from scratch (that's `_DominanceIfBuilder`'s job, which
    always runs first - see `IfStructurer.run`). It does not extend
    `RegionStructurer` because it doesn't introduce a new region kind,
    only reshapes IfRegions that already exist.
    """

    def __init__(self, graph, cfg) -> None:
        self.graph = graph
        self.cfg = cfg
        self._in_built_arm = False
        self._address_to_block = {block.address: block for block in cfg.blocks}
        # _post_dominator_tree no longer needed here - see
        # _absorb_residual_conditional's updated safety check.

    def _resolve_target_block(self, address: int) -> BasicBlock | None:
        return self._address_to_block.get(address)

    def run(self, root) -> None:
        self._fold_all(root, exclude=frozenset())
        self._prune_empty_blocks(root)

        # -------------------------------------------------------------
        # Fold: post-order walk
        # -------------------------------------------------------------

    def _fold_all(self, region, exclude: frozenset) -> None:
        """Post-order walk: fold children first so nested `||`/`&&` are
        already collapsed before a parent cascade tries to match against
        them.

        `exclude` carries loop-guard header blocks that must not be
        touched here - LoopConditionRegionPass still needs their
        ConditionalBranch intact. Mirrors _DominanceIfBuilder's own
        exclude threading; a block only ever needs to stay excluded
        within the SequenceRegion it directly sits in, so exclude is
        reset to empty for every region we recurse into except the
        one immediately below a LoopRegion.
        """
        if isinstance(region, SequenceRegion):
            # Children first.
            for child in list(region.children):
                self._fold_all(child, frozenset())
            # Then fold this sequence to a fixed point.
            changed = True
            while changed:
                changed = self._fold_compound_conditions(region, exclude)
            return

        if isinstance(region, IfRegion):
            self._fold_all(region.then_body, frozenset())
            if region.else_body:
                self._fold_all(region.else_body, frozenset())
            # Try the cascade directly on this IfRegion after its
            # bodies are folded (covers inverted a&&b even when not a
            # root child).
            self._try_fold_and_or_cascade(region)
            return

        if isinstance(region, LoopRegion):
            # Same guard-shape check _DominanceIfBuilder uses to decide
            # whether the header's own branch is the loop's condition
            # test (and must therefore be left alone for
            # LoopConditionRegionPass) rather than ordinary in-body
            # control flow. Reusing the exact same predicate - instead
            # of a second, potentially diverging copy - is required:
            # the two passes must agree on which shape a header has,
            # or one can strip what the other was relying on staying
            # intact.

            new_exclude = (
                frozenset({region.header_block})
                if is_loop_guard_shaped(region.header_block, region)
                else frozenset()
            )
            self._fold_all(region.body, new_exclude)
            return

        if isinstance(region, TryRegion):
            self._fold_all(region.try_body, frozenset())
            region_catch = region.catch
            if region_catch:
                self._fold_all(region_catch.body, frozenset())
            region_finally_ = region.finally_
            if region_finally_:
                self._fold_all(region_finally_.body, frozenset())
            return

        if hasattr(region, "body"):
            self._fold_all(region.body, frozenset())

    def _fold_compound_conditions(self, region: SequenceRegion, exclude: frozenset) -> bool:
        """Run one sweep over region.children; return True if changed.

        Caller re-runs until a fixed point is reached. Patterns
        recognized (Hermes short-circuit lowering):

        1. Nested AND - `if (C1) { if (C2) { BODY } }` (no else on
           either) -> `if (C1 && C2) { BODY }`.
        2. Nested OR - `if (C1) {} else { if (C2) { BODY } }` ->
           `if (C1 || C2) { BODY }`.
        3. OR with an inverted outer test - `if (!C1) { if (C2) { BODY } }`
           -> `if (C1 || C2) { BODY }` (after negation cleanup).
        4. Residual short-circuit jump - `if (C) goto MERGE; BODY` ->
           `if (!C) { BODY }`.
        5. High-level `a && b` recovery from the inverted form Hermes
           emits for `if (a && b) ... else if (a || b) ... else ...`
           (see `_try_fold_and_or_cascade`).

        `exclude` holds blocks (currently: a guard-shaped loop header)
        that pattern 4 (residual conditional absorption) must never
        touch, since their ConditionalBranch is reserved for
        LoopConditionRegionPass to consume as the loop's own
        condition - not a leftover `&&`/`||` residual.
        """

        changed = False
        i = 0
        while i < len(region.children):
            child = region.children[i]
            if not isinstance(child, IfRegion):
                # --- pattern 4: residual conditional block ---
                if (
                        isinstance(child, BasicBlock)
                        and child not in exclude
                        and child not in self.cfg.kept_exits
                        and isinstance(child.terminator, TerminatorConditionalBranch)
                        and not is_backward_branch(child)
                ):
                    if self._absorb_residual_conditional(region, i):
                        changed = True
                        continue
                i += 1
                continue

            # --- pattern 5: inverted a&&b / a||b cascade ---
            if self._try_fold_and_or_cascade(child):
                changed = True
                continue

            # --- pattern 1: AND (then contains a single IfRegion, no else) ---
            inner = single_if_child(child.then_body)
            if inner is not None and child.else_body is None and inner.else_body is None:
                child.condition = make_logical_and(child.condition, inner.condition)
                # Splice inner's then_body in at inner's OWN position,
                # preserving any sibling that `single_if_child` treated
                # as "inert" for classification purposes only. - That
                # check exists to look past no-op clutter when deciding
                # whether an IfRegion is the sole meaningful content,
                # not to license discarding real statements alongside
                # it. A plain reassignment of then_body would silently
                # drop those statements instead.
                seq = child.then_body
                idx = seq.children.index(inner)
                replacement = inner.then_body.children
                seq.children[idx:idx + 1] = replacement
                for c in replacement:
                    if isinstance(c, Region):
                        c.parent = seq
                seq.invalidate_coverage()
                changed = True
                continue

            # --- pattern 2 / 3: OR (empty then + single IfRegion in else) ---
            if (is_empty_body(child.then_body)
                    and child.else_body is not None):
                inner = single_if_child(child.else_body)
                if inner is not None and inner.else_body is None:
                    # Hermes often emits `if (!a) { if (b) ... }` for
                    # `a || b`; prefer the positive form when the outer
                    # condition is already a negation.
                    outer_cond = child.condition
                    if is_negation(outer_cond):
                        # if (!C1) { if (C2) BODY } -> if (C1 || C2)
                        positive = unwrap_negation(outer_cond)
                        child.condition = make_logical_or(positive, inner.condition)
                    else:
                        # if (C1) {} else { if (C2) BODY } -> if (C1 || C2)
                        child.condition = make_logical_or(
                            outer_cond, inner.condition
                        )
                    child.then_body = inner.then_body
                    child.then_body.parent = child
                    child.else_body = None
                    changed = True
                    continue

            # --- then empty, else non-empty: invert & swap ---
            # (helps later AND/OR folding and produces cleaner source)
            if (is_empty_body(child.then_body)
                    and child.condition is not None
                    and child.else_body is not None
                    and not is_empty_body(child.else_body)):
                child.condition = negate_condition(child.condition)
                child.then_body, child.else_body = child.else_body, child.then_body
                # then_body may still be empty after the swap; leave it.
                if is_empty_body(child.else_body):
                    child.else_body = None
                changed = True
                continue

            i += 1

        return changed

    # -------------------------------------------------------------
    # Residual conditional absorption & a&&b cascade recovery
    # -------------------------------------------------------------

    def _absorb_residual_conditional(self, region: SequenceRegion, index: int) -> bool:
        """Fold a leftover `if (C) goto T; FALLTHROUGH...` block.

        Converts it into `if (!C) { FALLTHROUGH... }`. This is exactly the
        residual Hermes leaves in the else-arm of `a && b`, and also the
        shape a sparse switch's shared-case-body test compiles to (see
        `_ComparisonChainSwitchBuilder`'s "Shared-body and inverted-
        residual recovery" - that pass specifically expects this fold to
        have already happened, then re-attaches T's constant to whichever
        case shares T's body).

        Safety check: only fold when T (`target_block`) remains reachable
        through some edge OTHER than this one - i.e., it has at least one
        other predecessor. If `block` is T's ONLY way in, folding away
        this edge would silently strand T as unreachable dead code. And
        any real content it holds (a `return`, a distinct case body with
        no other path to it, ...) would simply vanish from the printed
        source - exactly what happened before this check existed, for a
        genuine early-return inside a loop whose only entry was the
        residual branch being absorbed.

        This is a reachability check, not a "is T the merge point"
        check: T naturally has multiple predecessors either when it's the
        region's own fall-through merge (reached both by this branch and
        by FALLTHROUGH's own completion) or when it's a sibling case body
        also reached by its own, separate test elsewhere - both are safe
        to fold away here, since T stays reachable via the other edge
        either way.
        """
        block, branch = self._residual_block_and_branch(region, index)

        if index + 1 >= len(region.children):
            return False

        target_block = self._resolve_target_block(branch.target)

        if target_block is not None and self._strands_or_loses_the_target(block, target_block):
            return False

        # Dropping the jump means "after the rest, continue where the region
        # continues". When T already sits in the SIBLING arm of an enclosing
        # `if`, that is not where the jump went (`if (c) { return null } else
        # { if (x < 0) goto <that return>; return x }`): the jump must stay.
        left_to_the_switch = (
                target_block is not None
                and is_constant_comparison(branch.condition)
                and self._case_test_beside(region, index)
                and self._case_chain_has_two_bodies(region, index, branch)
        )

        if (
                target_block is not None
                and not left_to_the_switch
                and self._fold_into_sibling_condition(region, index, block, branch, target_block)
        ):
            return True

        if target_block is not None and self._jump_must_stay(region, target_block, left_to_the_switch):
            return False

        case_like = is_constant_comparison(branch.condition) and self._case_test_beside(region, index)

        stop = self._arm_end(region, index, target_block)

        if stop is None:
            return False

        if self._in_built_arm and not (
                self._arm_has_one_entry(region, index, stop)
                and self._arm_ends_in_an_exit(region, stop)
        ):
            return False

        rest = self.graph.splice_out(region, index + 1, stop)
        if not rest:
            return False

        then_body = self._replace_with_negated_if(region, index, block, branch, rest)
        if_region = region.children[index + (1 if block.instructions else 0)]

        if left_to_the_switch and self._sits_in_sibling_arm(region, target_block):
            self._remember_dropped_case_jump(if_region, block, branch, target_block)

        self._fold_inside_built_arm(then_body, case_like)

        return True

    @staticmethod
    def _residual_block_and_branch(region: SequenceRegion, index: int) -> tuple[BasicBlock, TerminatorConditionalBranch]:
        """`region.children[index]` and its conditional branch; anything else is a bug of the caller."""
        block = region.children[index]
        if not isinstance(block, BasicBlock):
            raise StructurerInvariantError(
                f"expected region.children[{index}] to be a BasicBlock, "
                f"got {type(block).__name__}"
            )
        branch = block.terminator
        if not isinstance(branch, TerminatorConditionalBranch):
            raise StructurerInvariantError(
                f"expected block {block.id} to end in TerminatorConditionalBranch, "
                f"got {type(branch).__name__}"
            )

        return block, branch

    def _replace_with_negated_if(self, region, index: int, block, branch, rest) -> SequenceRegion:
        """Replaces the residual block by `if (!C) { rest }` (the block's own instructions stay in front of it);
        returns the new arm."""

        # Remove the residual block itself.
        self.graph.splice_out(region, index, index + 1)

        if block.instructions and block.instructions[-1].terminator is branch:
            block.instructions.pop()
        block.terminator = None

        then_body = SequenceRegion()
        self.graph.transfer(list(rest), then_body)

        if_region = IfRegion()
        if_region.condition = negate_condition(branch.condition)
        if_region.then_body = then_body
        if_region.else_body = None
        then_body.parent = if_region

        insert_at = index
        if block.instructions:
            self.graph.insert_at(region, insert_at, block)
            insert_at += 1
        self.graph.insert_at(region, insert_at, if_region)

        return then_body

    def _fold_inside_built_arm(self, then_body: SequenceRegion, case_like: bool) -> None:
        # The arm just built holds residual tests of its own (`if (r2) { r9 = r2; if (typeof r9 === "function")
        # goto T; throw }`): the post-order walk has passed it already.
        # A `case` test's arm is left alone: folding its tests now would break the chain `SwitchStructurer`
        # still has to read (98/2211: `if ("left" !== x && "right" !== x) { switch ... }`).
        if case_like:
            return

        saved, self._in_built_arm = self._in_built_arm, True
        try:
            self._fold_all(then_body, frozenset())
        finally:
            self._in_built_arm = saved

    def _strands_or_loses_the_target(self, block, target_block) -> bool:
        """True when dropping `block`'s jump to `target_block` would strand the target or lose a loop exit."""
        # The goto target has to stay reachable some other way.
        other_predecessors = [
            p for p in target_block.predecessors if p is not block
        ]
        if not other_predecessors:
            # `block` is target_block's ONLY way in - folding would
            # silently strand it as unreachable. Leave the branch
            # unconverted rather than guess.
            return True

        # A jump out of a loop to code that cannot come back (a `return` after
        # it) is not "continue where the region continues": that is the next
        # iteration. Dropping it loses the exit (`do { next(); if (done) goto
        # RETURN_TRUE; ... } while (c)` became a body guarded by `!done`).
        return (
                isinstance(target_block.terminator, TerminatorReturn)
                and self._reaches(block, block)
                and not self._reaches(target_block, block)
        )

    def _jump_must_stay(self, region, target_block, left_to_the_switch: bool) -> bool:
        """True when the jump to `target_block` cannot be dropped because it does not mean "continue after the rest"."""
        if (
                # A `case` test's shared target is `SwitchStructurer`'s business -
                # when it sits next to another `case` test. A lone comparison is an `if`.
                not left_to_the_switch
                and self._sits_in_sibling_arm(region, target_block)
                # Falling off the end IS `return undefined`: a register nothing ever sets to
                # anything else returns the same thing there (96/7599 `getStateFromPath`).
                # A value set on the way (`r0 = null; if (...) goto <return r0>`) would be lost
                # (98/7358 `collectSpans`).
                and not self._returns_only_undefined(target_block)
        ):
            return True

        if self._goes_round_the_rest_of_the_body(region, target_block):
            return True

        # An arm built just now: dropping its jump means "continue after the arm", which is only the
        # jump's target when that is the code behind the enclosing `if`s (98/2202: `if (isNaN(x)) goto
        # RETURN_UNDEFINED` inside an arm that goes on into a `switch`).
        return self._in_built_arm and not self._target_follows_the_region(region, target_block)

    def _goes_round_the_rest_of_the_body(self, region, target_block) -> bool:
        """Is `target_block` the latch of a loop, with statements of the body between it and the end of this arm
        (F-443)? Without the jump the arm would run them."""
        node = region

        while node is not None and not isinstance(node, LoopRegion):
            node = node.parent

        if node is None or target_block not in node.latches:
            return False

        node = region

        while getattr(node, "parent", None) is not None:
            parent = node.parent

            if isinstance(parent, SequenceRegion):
                index = parent.children.index(node)

                if index + 1 < len(parent.children):
                    follower = parent.children[index + 1]
                    blocks = {follower} if isinstance(follower, BasicBlock) else follower.covered_blocks
                    return target_block not in blocks and any(
                        0 <= b.address < target_block.address and any(i.value is not None for i in b.instructions)
                        for b in blocks
                    )
            elif not isinstance(parent, IfRegion):
                return False

            node = parent

        return False

    @staticmethod
    def _arm_end(region, index: int, target_block) -> int | None:
        """The child index where the arm of `if (C) goto T; A; T: B` stops (`A` only), None when `A` is empty."""
        # Taking `T` and `B` in as well would skip them when
        # `C` holds (98/2693: `if (x !== y) { throw ...; <T> }` printed code after a `throw`).
        stop = len(region.children)

        if target_block is not None:
            for position in range(index + 1, len(region.children)):
                item = region.children[position]
                blocks = {item} if isinstance(item, BasicBlock) else item.covered_blocks
                addresses = [b.address for b in blocks if b.address >= 0]

                if target_block in blocks and addresses and min(addresses) == target_block.address:
                    stop = position
                    break

            if stop == index + 1:
                return None

        return stop

    def _remember_dropped_case_jump(self, if_region, block, branch, target_block) -> None:
        # The jump into the sibling arm was dropped on the promise that `SwitchStructurer` builds a
        # `switch` out of the chain (F-179). When it does not, `restore_dropped_case_jumps` puts it back.
        dropped = getattr(self.cfg, "dropped_case_jumps", None)

        if dropped is None:
            dropped = self.cfg.dropped_case_jumps = []

        dropped.append((if_region, block if block.instructions else None, branch.condition, target_block))

    def _fold_into_sibling_condition(self, region, index: int, block, branch, target_block) -> bool:
        """`if (A) { X } else { if (C) goto X; REST }` is `if (A || C) { X } else { REST }`.

        The residual test is the first thing of the else arm and jumps to the ENTRY of the then arm: both tests
        lead to `X`, and `C` is only evaluated when `A` failed. Only unprinted set-up may stand in front of it
        (98/7633 `resolveTransition`: `if (param1) {X} else { if (typeof param2 !== "number") goto X; ... }`)."""
        outer = getattr(region, "parent", None)

        if (
                not isinstance(outer, IfRegion)
                or outer.else_body is not region
                or outer.condition is None
                or outer.then_body is None
                or target_block not in outer.then_body.covered_blocks
                or index + 1 >= len(cast(Any, region).children)
        ):
            return False

        entries = [b.address for b in outer.then_body.covered_blocks if b.address >= 0]

        if not entries or min(entries) != target_block.address:
            return False

        # A definition that prints (`r2 = r1.length`) is a statement too: the test would run before it.
        if any(i.statement is not None or prints_definition(i) for i in block.instructions[:-1]) or any(
                not isinstance(item, BasicBlock)
                or any(i.statement is not None or i.terminator is not None or prints_definition(i)
                       for i in item.instructions)
                for item in cast(Any, region).children[:index]
        ):
            return False

        if not branch.condition.structurally_equal(outer.condition):
            outer.condition = BinaryExpression(left=outer.condition, operator=LogicalOperator.OR,
                                               right=branch.condition)

        if block.instructions and block.instructions[-1].terminator is branch:
            block.instructions.pop()

        block.terminator = None

        if not block.instructions:
            self.graph.splice_out(region, index, index + 1)
            self.graph.block_owner.pop(block, None)

        return True

    @staticmethod
    def _reaches(start: BasicBlock, goal: BasicBlock) -> bool:
        """True if `goal` can be reached from `start` over one or more CFG edges."""
        seen: set = set()
        stack = list(start.successors)

        while stack:
            current = stack.pop()

            if current is goal:
                return True

            if current in seen:
                continue

            seen.add(current)
            stack.extend(current.successors)

        return False

    @staticmethod
    def _case_test_beside(region, index: int) -> bool:
        """Is the neighbouring item (before or after) another `case` test, on the same value?"""
        parent = getattr(region, "parent", None)
        mine = getattr(getattr(region.children[index], "terminator", None), "condition", None)

        # The chain's earlier tests are the `if`s this region is the else of.
        if isinstance(parent, IfRegion) and parent.condition is not None and same_case_subject(parent.condition, mine):
            return True

        for neighbour in (index - 1, index + 1):
            if not 0 <= neighbour < len(region.children):
                continue

            item = region.children[neighbour]
            condition = (
                getattr(item, "condition", None) if isinstance(item, IfRegion)
                else getattr(getattr(item, "terminator", None), "condition", None)
            )

            if condition is not None and same_case_subject(condition, mine):
                return True

        return False

    @staticmethod
    def _case_chain_has_two_bodies(region, index: int, branch) -> bool:
        """Would the chain around this test become a `switch`?

        `SwitchStructurer` needs two distinct bodies: `if (a === undefined) goto R;
        if (a === null) goto R;` is one body shared by two labels, so it stays `if`s
        and folding the second test away drops `R` (`null` fell off the end).
        """

        def entry(body) -> Any:
            blocks = [b for b in getattr(body, "covered_blocks", ()) if b.address >= 0]
            return min(b.address for b in blocks) if blocks else None

        bodies = {branch.target}

        node = region

        while True:
            parent = getattr(node, "parent", None)

            if (
                    isinstance(parent, IfRegion)
                    and parent.condition is not None
                    and is_constant_comparison(parent.condition)
                    and same_case_subject(parent.condition, branch.condition)
                    and node is parent.else_body
            ):
                address = entry(parent.then_body)

                if address is not None:
                    bodies.add(address)

                node = getattr(parent, "parent", None)

                if node is None:
                    break

                continue

            break

        for item in region.children[index + 1:]:
            if isinstance(item, IfRegion):
                condition, address = item.condition, entry(item.then_body)
            else:
                terminator = getattr(item, "terminator", None)
                condition = getattr(terminator, "condition", None)
                address = getattr(terminator, "target", None)

            # A test on ANOTHER value is not a label of this chain (98/7358 `collectSpans`:
            # `length === 0` after `a === undefined` / `a === null` made two "bodies").
            if (
                    condition is not None and is_constant_comparison(condition) and address is not None
                    and same_case_subject(condition, branch.condition)
            ):
                bodies.add(address)

        return len(bodies) >= 2

    def _returns_only_undefined(self, block) -> bool:
        """Does this `return` give back a register that is never set to anything but `undefined`?"""
        terminator = block.terminator
        if not isinstance(terminator, TerminatorReturn):
            return False

        value = terminator.value
        if isinstance(value, UndefinedLiteral):
            return True
        if not isinstance(value, Identifier):
            return False

        found_definition = False
        for other in self._address_to_block.values():
            for i in other.instructions:
                if i.dest_reg is None or f"r{i.dest_reg}" != value.name:
                    continue
                if not isinstance(i.value, UndefinedLiteral):
                    return False
                found_definition = True

        # no definition at all = a parameter or an unknown: not provably `undefined`
        return found_definition

    @staticmethod
    def _arm_ends_in_an_exit(region, stop: int) -> bool:
        """Does the code an arm is about to take in end in a `throw`/`return`?

        Then nothing of it falls out, and dropping the jump (`if (C) goto T; ...; throw` -> `if (!C) { ...;
        throw }`) is exact whatever else the region does. Arms that fall out are left to the first fold: moving
        their tail around changed the shape of loops (98/2515, 98/9878) without a way to check it."""
        last = region.children[stop - 1]

        return isinstance(last, BasicBlock) and isinstance(last.terminator, (TerminatorThrow, TerminatorReturn))

    @staticmethod
    def _arm_has_one_entry(region, index: int, stop: int) -> bool:
        """Does nothing outside `children[index:stop]` jump into the code an arm is about to take in?

        A block the later code of the region reaches by its own jump (98/2693: the code after a `throw`) would
        be printed inside an arm its jumper does not run."""
        inside: set[Any] = set()

        for item in region.children[index:stop]:
            inside.update({item} if isinstance(item, BasicBlock) else item.covered_blocks)

        for item in region.children[index + 1:stop]:
            for block in ({item} if isinstance(item, BasicBlock) else item.covered_blocks):
                if any(p not in inside for p in block.predecessors):
                    return False

        return True

    def _target_follows_the_region(self, region, target_block) -> bool:
        """Does the code behind `region` (past every enclosing `if` that ends with it) start at `target_block`?

        True for a block that goes on (its own test became an `if`) and lies between the enclosing arm and the
        code after it; an exit block (a `return`) is printed where it is, not "behind" anything."""
        if not target_block.successors:
            # an exit (`return`, `throw`) is printed where it is, not "behind" anything
            return False

        node = region

        while getattr(node, "parent", None) is not None:
            parent = node.parent

            if isinstance(parent, SequenceRegion):
                index = parent.children.index(node)

                if index + 1 < len(parent.children):
                    def addresses(item) -> Any:
                        blocks = {item} if isinstance(item, BasicBlock) else item.covered_blocks
                        return [b.address for b in blocks if b.address >= 0]

                    following = addresses(parent.children[index + 1])
                    own = addresses(node)

                    return bool(following and own) and max(own) < target_block.address <= min(following)

            elif not isinstance(parent, IfRegion):
                return False

            node = parent

        return False

    @staticmethod
    def _sits_in_sibling_arm(region, target_block) -> bool:
        """Is `target_block` inside the other arm of an `if` that encloses `region`?"""
        node = region

        while node is not None and getattr(node, "parent", None) is not None:
            parent = node.parent

            if isinstance(parent, IfRegion):
                other = parent.else_body if node is parent.then_body else parent.then_body

                if other is not None and node is not other and target_block in other.covered_blocks:
                    return True

            node = parent

        return False

    def _try_fold_and_or_cascade(self, outer: IfRegion) -> bool:
        """Recover the `a && b` / `a || b` / `else` cascade in place.

        Recognizes the classic Hermes lowering of:

        ```text
        if (a && b) { BOTH }
        else if (a || b) { EITHER }
        else { NEITHER }
        ```

        The classic lowering appears after structuring and residual
        absorption as:

        ```text
        if (!a) {
            if (a || b) { EITHER } else { NEITHER }
        } else {
            if (!b) { BOTH } # residual was absorbed
        }
        ```

        Or still with a raw residual jump. Rewrites in place to the
        source-level cascade with positive polarity.
        """

        if not is_negation(outer.condition):
            return False
        if outer.else_body is None:
            return False

        # The then side must be a single if shaped like (a || b) / either-neither.
        inner = single_if_child(outer.then_body)
        if inner is None:
            return False

        a = unwrap_negation(outer.condition)

        both_body, b = self._both_body_and_second_conjunct(outer)

        if both_body is None or b is None:
            return False

        self._rewrite_as_cascade(outer, inner, a, b, both_body)
        return True

    def _both_body_and_second_conjunct(self, outer: IfRegion) -> tuple[Any, Any]:
        """The `BOTH` body and the second conjunct `b` of the else side of `outer`; `(None, None)` when it has
        neither shape (or its residual jump goes into the other arm)."""

        both_body = None
        b = None

        else_body = outer.else_body

        # Case A: else is a single IfRegion - if (!b) { BOTH } or if (b) { BOTH }.
        else_if = else_body if isinstance(else_body, IfRegion) else single_if_child(else_body)

        if isinstance(else_if, IfRegion) and else_if.else_body is None:
            both_body = else_if.then_body
            cond = else_if.condition
            # Residual absorption produced if (!b) { BOTH } because the
            # original jump was "if (b) goto merge" - unwrap to recover
            # the positive conjunct b.
            if is_negation(cond):
                b = unwrap_negation(cond)
            else:
                b = cond

        # Case B: else is a SequenceRegion starting with a residual BasicBlock.
        elif isinstance(else_body, SequenceRegion) and else_body.children:
            first = else_body.children[0]
            if (isinstance(first, BasicBlock)
                    and isinstance(first.terminator, TerminatorConditionalBranch)):
                branch = first.terminator
                rest = else_body.children[1:]

                # The jump is the cascade's `merge` only when it leaves the whole
                # `if`; one into the other arm is a real branch the fold would lose.
                target = self._resolve_target_block(branch.target)
                if target is not None and target in outer.then_body.covered_blocks:
                    return None, None

                if rest:
                    new_seq = SequenceRegion()
                    self.graph.transfer(list(rest), new_seq)
                    # Original: if (b) goto merge; BOTH -> b is the condition.
                    b = branch.condition
                    both_body = new_seq
                    if first.instructions and first.instructions[-1].terminator is branch:
                        first.instructions.pop()
                    first.terminator = None
            elif isinstance(first, IfRegion) and first.else_body is None:
                both_body = first.then_body
                cond = first.condition
                if is_negation(cond):
                    b = unwrap_negation(cond)
                else:
                    b = cond

        return both_body, b

    def _rewrite_as_cascade(self, outer: IfRegion, inner: IfRegion, a, b, both_body) -> None:
        """Rewrites `outer` in place into `if (a && b) { BOTH } else if (a || b) { EITHER } else { NEITHER }`."""

        and_cond = make_logical_and(a, b)

        either_body = inner.then_body
        neither_body = inner.else_body

        outer.condition = and_cond
        outer.then_body = both_body
        both_body.parent = outer

        # Keep a sensible || condition for the else-if arm.
        or_cond = inner.condition
        is_or = isinstance(or_cond, BinaryExpression) and or_cond.operator == LogicalOperator.OR
        if not is_or:
            or_cond = make_logical_or(a, b)

        else_if_region = IfRegion()
        else_if_region.condition = or_cond
        else_if_region.then_body = either_body
        else_if_region.else_body = neither_body
        if either_body is not None:
            either_body.parent = else_if_region
        if neither_body is not None:
            neither_body.parent = else_if_region

        else_seq = SequenceRegion()
        else_seq.children.append(else_if_region)
        else_if_region.parent = else_seq
        outer.else_body = else_seq
        else_seq.parent = outer

    # -------------------------------------------------------------
    # Post-fold cleanup
    # -------------------------------------------------------------

    def _prune_empty_blocks(self, region) -> None:
        """Remove BasicBlocks with no instructions or terminator.

        Leftover empty blocks only clutter else-if detection.
        """
        if isinstance(region, SequenceRegion):
            region.children = [
                c for c in region.children
                if not (isinstance(c, BasicBlock)
                        and not c.instructions
                        and c.terminator is None)
            ]
            for child in region.children:
                self._prune_empty_blocks(child)
            return
        if isinstance(region, IfRegion):
            self._prune_empty_blocks(region.then_body)
            if region.else_body:
                self._prune_empty_blocks(region.else_body)
            return
        if isinstance(region, LoopRegion):
            self._prune_empty_blocks(region.body)
            return
        if isinstance(region, TryRegion):
            self._prune_empty_blocks(region.try_body)
            region_catch = region.catch
            if region_catch:
                self._prune_empty_blocks(region_catch.body)
            region_finally_ = region.finally_
            if region_finally_:
                self._prune_empty_blocks(region_finally_.body)
            return
        if hasattr(region, "body"):
            self._prune_empty_blocks(region.body)


def restore_dropped_case_jumps(graph, cfg) -> int:
    """Put back the jump `_absorb_residual_conditional` dropped for a `case` test that became no `switch`.

    `if (A) { X } else { if (!C) { rest } }` with `C` jumping to `X` loses the path `C -> X`: the fold left
    it to `SwitchStructurer`, which needs two cases. A residual `if` that is still there after the switch
    pass is the sign it did not come. It becomes `if (A || C) { X } else { rest }` (F-179, 98/2633:
    `27 === t || 5 === t`). Only the plain shape, with nothing but unprinted set-up in front of the residual.
    """
    restored = 0

    for residual, setup, test, target in getattr(cfg, "dropped_case_jumps", ()):
        sequence = getattr(residual, "parent", None)

        if not isinstance(sequence, SequenceRegion) or residual not in sequence.children:
            continue

        outer = getattr(sequence, "parent", None)

        if (
                not isinstance(outer, IfRegion)
                or outer.else_body is not sequence
                or outer.condition is None
                or outer.then_body is None
                or target not in outer.then_body.covered_blocks
                or residual.else_body is not None
        ):
            continue

        # The jump went to the arm's ENTRY: from the middle of the arm it is not "the same arm again".
        entries = [b.address for b in outer.then_body.covered_blocks if b.address >= 0]

        if not entries or min(entries) != target.address:
            continue

        before = sequence.children[:sequence.children.index(residual)]

        if any(
                not isinstance(item, BasicBlock)
                or any(i.statement is not None or i.terminator is not None for i in item.instructions)
                for item in before
        ):
            continue

        # The same test twice (`x !== undefined` guarding one arm from two places) is one test.
        if not test.structurally_equal(outer.condition):
            outer.condition = BinaryExpression(left=outer.condition, operator=LogicalOperator.OR, right=test)

        rest = list(residual.then_body.children)
        graph.splice_out(sequence, sequence.children.index(residual), sequence.children.index(residual) + 1)
        graph.transfer(rest, sequence)
        restored += 1
        restored += _absorb_following_tests(graph, outer, sequence, target)

    return restored


def _absorb_following_tests(graph, outer, sequence, target) -> int:
    """`26 === t`, `27 === t`, `5 === t` into one body: the tests after the one just restored are still raw
    conditional jumps to the same arm entry in the else arm; each one joins the condition."""
    taken = 0

    while True:
        for index, item in enumerate(sequence.children):
            if not isinstance(item, BasicBlock):
                return taken

            branch = item.terminator

            if isinstance(branch, TerminatorConditionalBranch):
                break

            if branch is not None or any(
                    i.statement is not None or i.terminator is not None for i in item.instructions):
                return taken
        else:
            return taken

        if (
                branch.target != target.address
                or not is_constant_comparison(branch.condition)
                or any(i.statement is not None for i in item.instructions[:-1])
                or any(
            not isinstance(earlier, BasicBlock)
            or any(i.statement is not None or i.terminator is not None for i in earlier.instructions)
            for earlier in sequence.children[:index]
        )
        ):
            return taken

        if not branch.condition.structurally_equal(outer.condition):
            outer.condition = BinaryExpression(left=outer.condition, operator=LogicalOperator.OR,
                                               right=branch.condition)

        if item.instructions and item.instructions[-1].terminator is branch:
            item.instructions.pop()

        item.terminator = None

        if not item.instructions:
            graph.splice_out(sequence, index, index + 1)
            graph.block_owner.pop(item, None)

        taken += 1
