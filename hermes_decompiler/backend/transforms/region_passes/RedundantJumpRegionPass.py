from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions.LoopKind import LoopKind
from hermes_decompiler.backend.regions import IfRegion, RegionVisitor, LoopRegion, SequenceRegion, SwitchRegion, \
    TryRegion
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.terminators import TerminatorJump
from ._base import RegionPass

logger = get_logger(__name__)

_SAVE_GENERATOR_HANDLERS = ("SaveGenerator", "SaveGeneratorLong")


class RedundantJumpRegionPass(RegionPass, RegionVisitor):
    """Drops a bare unconditional-Jmp block whose target is simply the
    next sibling block that already executes right after it, AND a
    loop's own trailing back-edge jump to its header.

    Upstream structurers (LoopBreakStructurer,
    LoopLabeledExitStructurer, ...) sometimes leave one of these
    behind as a byproduct of matching a loop's natural-completion
    address through it. - See
    `LoopLabeledExitStructurer._chase_trampoline_address`, which walks
    straight through a block exactly like this one to find the real
    merge address an escaping edge needs to compare against, but never
    revisits the trampoline block itself once that comparison
    succeeds. The escape edge it was chased through gets consumed and
    converted; the trampoline, still sitting harmlessly in sequence
    with nothing left pointing at it except plain fallthrough, is
    not. Left-alone it prints as a pointless `goto label_N`
    immediately followed by the very code label_N points to.

    Deliberately narrow: only handles the case where the jump's target
    address is the address of the VERY NEXT sibling BasicBlock in the
    same SequenceRegion - i.e., removing the jump changes nothing
    about control flow, since falling off the end of the previous
    statement already reaches the same place. Any other shape (target
    is a LoopRegion's/IfRegion's/SwitchRegion's first block rather
    than a bare sibling BasicBlock, target is further away, etc.) is
    left as an explicit goto rather than guessed at - resolving \"the
    first address a compound sibling region would execute\" would
    require walking region-kind-specific internals (LoopRegion.body,
    IfRegion.then_body, SwitchRegion.cases, ...) this pass has no need
    to become coupled to for the one narrow shape actually observed in
    practice.

    That "removing the jump changes nothing" reasoning holds
    regardless of what else is in `block` - a block that runs real
    statements and only then falls into a redundant jump to its own
    next sibling (e.g. a labeled `continue`'s target loop iteration
    falling through past dead code into the loop's own back edge; see
    LabeledTests/labeledContinueTest) is exactly as redundant as the
    pure single-instruction trampoline case above, just with real
    code ahead of the jump instead of nothing. Only the jump
    *instruction itself* is dropped in that case (same
    terminator-only-vs-whole-instruction treatment as
    `_strip_back_edge_jumps` below); the block is only removed
    entirely when nothing besides that jump instruction is left in it
    - the original pure-trampoline shape.

    A second, related shape this pass also drops: a LOOP's own trailing
    back-edge jump (from one of `loop.latches`) straight to
    `loop.header_block`. Unlike the sibling-trampoline case above, this
    one has NOTHING analogous for `while (...)`/`for (...)` to fall
    through into - the `for`/`while` construct itself already implies
    "go back to the top", so printing the underlying `goto label_N;`
    is pure noise for a shape every structured loop already expresses
    without it (see forOfTest/section_15092, whose loop body used to
    end with a redundant `goto label_35;` pointing right back at its
    own header). Only removed when the latch's OWN terminator is still
    a bare `Jmp` (top-tested `while`/`for-of`/`for-in` loops, where the
    condition lives at the header and the latch carries nothing but
    the back-edge) - a bottom-tested loop's latch instead carries the
    loop's real guard, already consumed into `loop.condition` by
    `LoopConditionRegionPass` (leaving `latch.terminator` as `None` by
    the time this pass runs), so this never fires for that shape.

    A third shape, the TryRegion analogue of the sibling-trampoline
    case: `try_body`'s (or `catch.body`'s) own trailing jump past
    whatever else the TryRegion prints (the catch handler, the finally
    block) straight to the address that already follows the whole
    `try {} catch {} finally {}` statement in its parent SequenceRegion
    - Hermes bytecode needs this Jmp to physically skip over the catch
    handler's own bytecode range on the normal-completion path, but the
    printed JS's own try/catch/finally semantics already imply exactly
    that "fall through to what comes after" once try (or catch)
    completes normally, so it's exactly as redundant as the sibling
    case above; see ExceptionTests/tryCatchInsideLoopTest, whose try
    block used to end with a redundant `goto label_158;` right past its
    own catch handler.

    Matched the same way as the loop back-edge case - by comparing the
    jump's target against a BasicBlock's `.address`, not the address of
    whatever instruction happens to still be first in it. The two can
    differ: `_FinallyAttacher` (see try_structurer/) already recognizes
    a finally block Hermes duplicated inline for the normal-completion
    path as equivalent to the one canonical `finally_.body` printed
    once, and drops the now-redundant duplicate's instructions from
    the block that follows the TryRegion - but that block's `.address`
    stays what it was before the duplicate was stripped from it (the
    original bytecode offset the duplicate itself started at, which is
    exactly what the try_body's own Jmp still targets). Comparing
    against `.address` rather than the surviving first instruction's
    own address is what makes the match succeed regardless.

    A fourth shape, the SwitchRegion analogue of the third: a case's
    (or `default:`'s) own trailing `break`-equivalent jump straight to
    wherever control resumes once the whole switch statement finishes
    - implied by the switch construct itself exactly the way a loop's
    back edge is implied by `for`/`while`, so it's dropped the same
    way. Unlike the loop and TryRegion cases, though, a SwitchRegion
    built from a comparison chain (see _comparison_chain_builder.py -
    the shape Hermes emits for a small/sparse set of case values,
    where IfStructurer's own `else`-chain folding already got there
    first) has no `header`/`latches` of its own to inspect: whichever
    case IfStructurer's chain happened to fold most directly already
    lost its trailing jump as an ordinary same-SequenceRegion sibling
    match (the first, sibling-trampoline shape above) purely as a side
    effect of chain-folding order - not because it's structurally any
    different from a case IfStructurer's folding left an explicit jump
    in, most often whichever case ends up as `default:`, the chain's
    innermost/last alternative with no further sibling of its own to
    match against (see ExceptionTests/switchInsideTryTest, whose
    `default:` case used to end with a redundant `goto label_115;`).

    Resolving that target takes one more step than the third shape:
    `default:`'s own body sits inside a SwitchRegion that itself has no
    next sibling of its own (it's the last - often only - statement in
    whatever contains it, e.g. a TryRegion's try_body in
    switchInsideTryTest), so there's no sibling BasicBlock to compare
    against at the SwitchRegion's own level at all. `_strip_switch_exit_jumps`
    doesn't special-case that - it calls the same walk-up-through-
    parents-with-no-sibling-of-their-own helper `_strip_try_exit_jumps`
    above already uses (`_next_fallthrough_address`), which keeps
    climbing past a childless SequenceRegion into whatever wraps it
    (the switch's own enclosing TryRegion, here) until it finds an
    actual sibling BasicBlock to compare against - exactly the address
    `_strip_try_exit_jumps` would independently compute for that same
    enclosing TryRegion.

    Pipeline placement
    -------------------
    Safe to run any time after all structurers have finished producing
    the final SequenceRegion shape - it only ever removes a block or a
    terminator, never rewrites a ``condition`` or ``register``, so it
    has no data dependency on LoopConditionRegionPass /
    LoopInductionAliasPass / ForEachRegionPass, though it DOES rely on
    LoopConditionRegionPass having already run (see the previous
    paragraph on why a bottom-tested loop's latch is naturally exempt
    only once its own terminator has already been consumed) and, for
    the third shape above, on TryStructurer's `_FinallyAttacher` having
    already stripped any duplicated-inline-finally instructions from
    the block a try_body/catch_body Jmp targets (see that shape's own
    paragraph on why `.address` rather than the first surviving
    instruction's address is what this pass compares against - that
    only holds once the duplicate has actually been stripped).
    TryStructurer already runs well before this pass in
    StructuralAnalyzer.build(), so this is naturally satisfied. Grouped
    alongside LoopContinueRegionPass in StructuralAnalyzer.build()
    since both clean up residual TerminatorJump-only blocks, though
    neither depends on the other's output - ordering between the two
    doesn't matter.
    """

    def run(self) -> None:
        self.visit(self.graph.root)

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in node.children:
            self.visit(child)
        self._strip_redundant_jumps(node)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self.visit(node.body)
        self._strip_back_edge_jumps(node)

    def visit_TryRegion(self, node: TryRegion) -> None:
        self.visit(node.try_body)

        if node.catch is not None:
            self.visit(node.catch.body)

        if node.finally_ is not None:
            self.visit(node.finally_.body)

        self._strip_try_exit_jumps(node)

    def visit_IfRegion(self, node: IfRegion) -> None:
        self.visit(node.then_body)

        if node.else_body is not None:
            self.visit(node.else_body)

        self._strip_if_exit_jumps(node)

    def _strip_if_exit_jumps(self, node: IfRegion) -> None:
        """An arm's own trailing jump to the code that already follows the whole `if`.

        `if (a) { ...; goto J } else if (b) { ... return } J: ...`: the inner `if` has no merge of its
        own (its other arm returns), so the first arm kept the jump to the outer join; falling off
        the end of the arm reaches the same place (96/3847)."""
        exit_address = self._next_fallthrough_address(node)

        if exit_address is None:
            return

        for branch in (node.then_body, node.else_body):
            if branch is None:
                continue

            for block, owning_if in self._tail_blocks(branch):
                terminator = block.terminator

                if not isinstance(terminator, TerminatorJump) or not self._reaches_exit(terminator.target,
                                                                                        exit_address):
                    continue

                if self._clear_trailing_jump(block, terminator):
                    logger.debug(
                        "RedundantJumpRegionPass: dropped an if arm's own trailing jump in block %d (0x%x) - "
                        "implied by falling through to what already follows the whole if.",
                        block.id, block.address,
                    )

                    if owning_if is not None:
                        self._prune_empty_else(owning_if)

            if branch is node.else_body:
                self._prune_empty_else(node)

    def visit_SwitchRegion(self, node: SwitchRegion) -> None:
        for case in node.cases:
            self.visit(case.body)

        if node.default_body is not None:
            self.visit(node.default_body)

        self._strip_switch_exit_jumps(node)

    def _strip_redundant_jumps(self, region: SequenceRegion) -> None:
        children = region.children

        index = 0
        while index < len(children) - 1:
            block = children[index]
            next_sibling = children[index + 1]

            if (
                    isinstance(block, BasicBlock) and isinstance(next_sibling, BasicBlock)
                    and self._is_redundant_jump(block, next_sibling)
            ):
                assert isinstance(block.terminator, TerminatorJump)
                self._clear_trailing_jump(block, block.terminator)

                if block.instructions:
                    # Real statements remain ahead of the jump - keep
                    # the block, just without its now-redundant
                    # terminator; falling off its end already reaches
                    # next_sibling.
                    logger.debug(
                        "RedundantJumpRegionPass: dropped trailing "
                        "jump in block %d (0x%x) - target was already "
                        "the next statement.",
                        block.id, block.address,
                    )
                    index += 1
                    continue

                # Nothing left at all (the original pure
                # single-instruction trampoline shape) - drop the now
                # empty block from the region entirely.
                del children[index]
                logger.debug(
                    "RedundantJumpRegionPass: dropped bare jump block %d "
                    "(0x%x) - target was already the next statement.",
                    block.id, block.address,
                )
                continue

            index += 1

    @staticmethod
    def _is_redundant_jump(block: BasicBlock, next_sibling: BasicBlock) -> bool:
        if not isinstance(block.terminator, TerminatorJump):
            return False

        if not block.instructions or block.instructions[-1].terminator is not block.terminator:
            # The terminator isn't owned by this block's own last
            # instruction (unusual - bail rather than guess which
            # instruction actually carries it).
            return False

        return block.terminator.target == next_sibling.address

    def _strip_back_edge_jumps(self, loop: LoopRegion) -> None:
        header = loop.header_block

        if header is None:
            return

        for latch in loop.latches:
            terminator = latch.terminator

            if not isinstance(terminator, TerminatorJump):
                # Either not a plain back-edge jump, or (bottom-tested
                # loop) already consumed by LoopConditionRegionPass
                # into loop.condition - nothing to strip either way.
                continue

            if terminator.target != header.address:
                # An escape/break edge or something else this pass
                # doesn't recognize - leave it as an explicit goto.
                continue

            if self._clear_trailing_jump(latch, terminator):
                logger.debug(
                    "RedundantJumpRegionPass: dropped loop %d's own "
                    "back-edge jump in latch block %d (0x%x) - implied "
                    "by the loop construct itself.",
                    header.id, latch.id, latch.address,
                )

        # The last block of the body may be a COPY of a latch (a pass that gave a branch its own `continue`
        # block clones it; `loop.latches` still holds the original, 98/5425): a jump to the header that ends
        # the body is the back edge as well.
        last = loop.body.children[-1] if loop.body.children else None

        if (
                isinstance(last, BasicBlock)
                and isinstance(last.terminator, TerminatorJump)
                and last.terminator.target == header.address
                and last not in loop.latches
        ):
            self._clear_trailing_jump(last, last.terminator)

    def _strip_try_exit_jumps(self, node: TryRegion) -> None:
        exit_address = self._next_fallthrough_address(node)

        if exit_address is None:
            # No next sibling to fall through into anywhere up the
            # parent chain - nothing this pass can confirm a bare Jmp
            # here is redundant against.
            return

        candidates = [node.try_body]

        if node.catch is not None:
            candidates.append(node.catch.body)

        for body in candidates:
            # Tail position: the body's own last block, AND - when the last
            # child is an if/else - the last block of each branch (falling
            # off the end of either branch falls off the end of the body).
            # See `_tail_blocks`.
            for block, owning_if in self._tail_blocks(body):
                terminator = block.terminator

                if not isinstance(terminator, TerminatorJump):
                    continue

                if not self._reaches_exit(terminator.target, exit_address):
                    # Some other jump this pass doesn't recognize (an
                    # early return/break out of an enclosing construct,
                    # for instance) - leave it as an explicit goto.
                    continue

                if self._clear_trailing_jump(block, terminator):
                    logger.debug(
                        "RedundantJumpRegionPass: dropped a try/catch's own "
                        "trailing jump in block %d (0x%x) past its handler - "
                        "implied by falling through to what already follows "
                        "the whole try/catch/finally statement.",
                        block.id, block.address,
                    )

                    if owning_if is not None:
                        self._prune_empty_else(owning_if)

    @classmethod
    def _tail_blocks(cls, body: SequenceRegion) -> list[tuple[BasicBlock, IfRegion | None]]:
        """BasicBlocks sitting in tail position of `body`, each paired with
        the IfRegion whose branch directly holds it (None when the block is
        `body`'s own last child).

        A block is in tail position when nothing runs after it inside
        `body`: `body`'s last child if it is a BasicBlock, or - when the
        last child is an IfRegion - recursively the tail blocks of its
        then/else branches (a jump-to-after-the-try at the end of an
        `else { ... }` is redundant for the very same reason as one at the
        end of the body itself - e.g. asyncTryCatchTest, where
        `if (v === 1) throw ...;` is the last statement of the try body and
        its implicit else-branch carries the exit Jmp).
        """
        if not body.children:
            return []

        last = body.children[-1]

        if isinstance(last, BasicBlock):
            return [(last, None)]

        if isinstance(last, IfRegion):
            result: list[tuple[BasicBlock, IfRegion | None]] = []

            for branch in (last.then_body, last.else_body):
                if branch is None:
                    continue

                for block, owner in cls._tail_blocks(branch):
                    result.append((block, owner if owner is not None else last))

            return result

        return []

    @staticmethod
    def _prune_empty_else(region: IfRegion) -> None:
        """Drops `region.else_body` once its jump was stripped and nothing
        else is left in it, so it doesn't print as an empty `else {}`."""
        else_body = region.else_body

        if else_body is None:
            return

        for child in else_body.children:
            if not isinstance(child, BasicBlock) or child.instructions or child.terminator is not None:
                return

        region.else_body = None

    def _strip_switch_exit_jumps(self, node: SwitchRegion) -> None:
        exit_address = self._next_fallthrough_address(node)

        if exit_address is None:
            return

        candidates = [case.body for case in node.cases]

        if node.default_body is not None:
            candidates.append(node.default_body)

        self._strip_fall_through_jumps(node)

        for body in candidates:
            if not body.children or not isinstance(body.children[-1], BasicBlock):
                continue

            block = body.children[-1]
            terminator = block.terminator

            if not isinstance(terminator, TerminatorJump):
                continue

            if not self._reaches_exit(terminator.target, exit_address):
                # An early return/break out of an enclosing construct,
                # or (fallthrough to the NEXT case, no `break` in the
                # source) a jump this pass doesn't try to recognize -
                # leave it as an explicit goto either way.
                continue

            if self._clear_trailing_jump(block, terminator):
                logger.debug(
                    "RedundantJumpRegionPass: dropped a switch case's own "
                    "trailing break-jump in block %d (0x%x) - implied by "
                    "falling through to what already follows the whole "
                    "switch statement.",
                    block.id, block.address,
                )

    def _strip_fall_through_jumps(self, node: SwitchRegion) -> None:
        """A case printed right in front of the next case (or of `default:`) that ends in the jump to that
        case's entry: the jump is the fall-through itself (99/2738: `case 7: ...; default: ...`)."""
        entries = [case.entry_address for case in node.cases[1:]] + [node.default_entry_address]

        for case, entry in zip(node.cases, entries):
            body = case.body

            if not case.falls_through or entry is None or not body.children or not isinstance(body.children[-1],
                                                                                              BasicBlock):
                continue

            block = body.children[-1]
            terminator = block.terminator

            if isinstance(terminator, TerminatorJump) and terminator.target == entry:
                self._clear_trailing_jump(block, terminator)

    def _reaches_exit(self, target: int, exit_address: int) -> bool:
        """Is `target` the exit address, or an emptied block that only runs on into it?

        `_FinallyAttacher` strips the finally copy a `try` body jumps to; the block is left empty
        (and pruned from the tree), so the jump names an address no sibling has any more
        (96/4085: `jmp 0x42`, the copy, then `ret` at 0x46)."""
        if target == exit_address:
            return True

        # The finally copy the try body jumps into was stripped as a whole (98/2068: a branching
        # copy, whose test blocks still hold instructions, so the empty-block walk below cannot
        # follow it); control resumes at the block that is left behind.
        if target in getattr(self.cfg, "finally_copy_addresses",
                             ()) and exit_address not in self.cfg.finally_copy_addresses:
            return True

        # Two empty trampolines to the same place are the same exit (98/2204: the default arm jumped to one
        # `jmp loop-head`, the code behind the switch ended in another).
        destination = self._final_destination(target)

        if destination is not None and destination == self._final_destination(exit_address):
            return True

        by_address = {b.address: b for b in self.cfg.blocks}
        block = by_address.get(target)
        seen = set()

        while block is not None and block.address not in seen:
            seen.add(block.address)

            if any(i.value is not None or i.statement is not None for i in block.instructions):
                return False

            if block.terminator is not None or len(block.successors) != 1:
                return False

            block = block.successors[0]

            if block.address == exit_address:
                return True

        return False

    def _final_destination(self, address: int) -> int | None:
        """Where a chain of empty `jmp` blocks starting at `address` ends (None when it does not start with one)."""
        by_address = {b.address: b for b in self.cfg.blocks}
        block = by_address.get(address)
        seen: set[int] = set()
        moved = False

        while block is not None and block.address not in seen:
            seen.add(block.address)

            if any(i.value is not None or i.statement is not None for i in block.instructions):
                break

            if not isinstance(block.terminator, TerminatorJump):
                break

            nxt = by_address.get(block.terminator.target)

            if nxt is None:
                break

            block, moved = nxt, True

        return block.address if moved and block is not None else None

    def _leading_address(self, sibling) -> int | None:
        """Address of the first statement `sibling` runs.

        A block has its own. An `if` swallowed its test block into `condition`: that block is the one
        in the CFG no region holds, sits right before the `if`'s own blocks, has its terminator folded into the condition and branches into them
        (96/331: the `try` exit jumps to the `if (r0)` test after the nested ifs)."""
        if isinstance(sibling, BasicBlock):
            return sibling.address

        if isinstance(sibling, SwitchRegion):
            return self._switch_header_address(sibling)

        if not isinstance(sibling, IfRegion):
            return None

        inside = sibling.covered_blocks

        if not inside:
            return None

        if sibling.source_block is not None:
            # the test block the `if` was built from, when it kept one (98/2140: the next block up that
            # branches into the arms is the `else if`'s own test, not where the switch resumes)
            return sibling.source_block.address

        held = self.graph.root.covered_blocks
        # Synthetic blocks (a `break`/`continue` the structurers made, address -1) have no place in the CFG order.
        real = [b.address for b in inside if b.address >= 0]

        if not real:
            return None

        first = min(real)
        tests = [
            b for b in self.cfg.blocks
            if b not in held
               and b.address < first
               and any(x in inside for x in b.successors)
        ]

        return max(tests, key=lambda b: b.address).address if tests else None

    def _switch_header_address(self, switch: SwitchRegion) -> int | None:
        """Address of the block a `switch` was built from (its discriminant is all the region keeps of it).

        That block is outside the tree and its terminator is gone, but its edges still lead into the switch's
        own blocks: the one block above them that does is the header; None when that is not exactly one block
        (98/2636: `try { ...; goto <the switch> } catch {}`)."""
        inside = switch.covered_blocks

        if not inside:
            return None

        held = self.graph.root.covered_blocks
        first = min(b.address for b in inside)
        headers = [
            b for b in self.cfg.blocks
            if b not in held and b.address < first and any(x in inside for x in b.successors)
        ]

        return headers[0].address if len(headers) == 1 else None

    def _next_fallthrough_address(self, region) -> int | None:
        """Address where control resumes once `region` (a TryRegion or
        SwitchRegion, currently the only callers) finishes running
        normally.

        Walks up through parents with nothing of their own to fall
        into - a `default:` body that's the last thing in its
        SwitchRegion, itself the last thing in a TryRegion's try_body,
        for instance - until an actual next-sibling BasicBlock turns
        up. Bails (returns None) the moment a step can't be resolved
        cleanly rather than guess: an unrecognized parent kind, or a
        next sibling that isn't a bare BasicBlock (a compound region,
        whose own first address this pass has no need to become
        coupled to resolving - see the class docstring's stated
        reasoning for staying deliberately narrow).
        """
        node = region

        while node is not None:
            parent = node.parent

            if isinstance(parent, IfRegion) and node in (parent.then_body, parent.else_body):
                # An arm that is the last thing it holds resumes where the `if` does.
                node = parent
                continue

            if not isinstance(parent, SequenceRegion):
                return None

            try:
                index = parent.children.index(node)
            except ValueError:
                return None

            if index + 1 < len(parent.children):
                next_sibling = parent.children[index + 1]
                return self._leading_address(next_sibling)

            # `node` is the last child of its own SequenceRegion - that
            # SequenceRegion has no address of its own to fall into,
            # so keep climbing from whatever wraps it (the compound
            # region `parent` is itself a try_body/case-body/etc. slot
            # of).
            wrapper = parent.parent

            if isinstance(wrapper, LoopRegion) and wrapper.body is parent:
                # The end of a loop body runs into the next iteration: the loop's header (99/3538: `try { f() }
                # catch (e) {...}` last in a `for...of`, whose body jumped to the header through two empty blocks).
                # Only where the back edge is the header itself: a `for` with an update, or a `do...while` test,
                # sits in between.
                if (
                        wrapper.loop_kind in (LoopKind.FOR_OF, LoopKind.FOR_IN, LoopKind.WHILE, LoopKind.ENDLESS)
                        and wrapper.update_block is None
                        and wrapper.header_block is not None
                ):
                    return wrapper.header_block.address

                return None

            node = wrapper

        return None

    @staticmethod
    def _clear_trailing_jump(block: BasicBlock, terminator: TerminatorJump) -> bool:
        """Drops `terminator` from `block`, keeping any real statements
        ahead of it intact. Returns False (and changes nothing) if the
        invariant every caller relies on - `terminator` is owned by
        `block`'s own last instruction - doesn't hold, since that
        means this isn't the plain trailing-Jmp shape either caller
        expects and guessing which instruction to touch would be
        unsafe.
        """
        if not block.instructions or block.instructions[-1].terminator is not terminator:
            return False

        last = block.instructions[-1]

        if last.value is not None or last.statement is not None or last.handler in _SAVE_GENERATOR_HANDLERS:
            # This instruction does more than just carry the jump
            # (unusual for a bare Jmp, but don't guess) - only clear
            # the terminator, keep the instruction itself.
            #
            # `SaveGenerator` is such an instruction: its jump edge (to the
            # resume address) is only how the CFG sees it, the opcode itself is
            # the suspend point `GeneratorStateMachineRegionPass` anchors its
            # `yield`/`await` fold on. Popping it left the resume pair without
            # a suspend before it and the fold bailed out (96/6777).
            last.terminator = None
        else:
            block.instructions.pop()

        block.terminator = None
        return True
