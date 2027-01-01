from __future__ import annotations

from typing import Any

import re
from types import SimpleNamespace

from hermes_decompiler.backend.analysis.RegionLiveness import RegionLiveness, registers_in
from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import (
    IfRegion,
    RegionVisitor,
    LoopKind,
    LoopRegion,
    SequenceRegion,
    SwitchRegion,
    TryRegion,
)
from hermes_decompiler.backend.transforms.cfg_passes._instruction_clone import clone_instruction
from hermes_decompiler.backend.transforms.shared._repoint import _reads_register_by_name
from hermes_decompiler.backend.transforms.shared import structural_key
from hermes_decompiler.backend.transforms.shared import resolve_identifier as _shared_resolve_identifier
from hermes_decompiler.backend.transforms.shared import is_bare_register, mentions_register, reads_operand
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import Expression
from hermes_decompiler.ir.Operators import BinaryOperator, UnaryOperator
from hermes_decompiler.ir.expressions import (
    ArrayExpression, AssignmentExpression, BinaryExpression, BooleanLiteral, CallExpression, Identifier, MemberExpression,
    NumericLiteral, StringLiteral, UnaryExpression, UndefinedLiteral,
)
from hermes_decompiler.ir.expressions import NullLiteral
from hermes_decompiler.ir.expressions.Collections import SpreadElement
from hermes_decompiler.ir.statements import BreakStatement, ContinueStatement
from hermes_decompiler.ir.terminators import TerminatorReturn, TerminatorThrow
from ._base import RegionPass

logger = get_logger(__name__)


def _is_plain_register_copy(instr) -> bool:
    """True for a `Mov`-shaped instruction: `dst = rN` with no other effect.

    Used only to recognize Hermes' own for-of/for-in register
    bookkeeping around the `.next()` call (see `_match_header_call`,
    `_strip_next_call_scaffold`) - never to justify removing a Mov
    anywhere else, where it could easily carry real meaning (e.g.
    aliasing a parameter for later use).
    """
    value = instr.value

    # The iterable may already be named when the priming copy is read (`r4 = param2; ... r8 = r4`, 98/5425
    # `matchAgainstConfigs`: the copy folded into `r8 = param2`).
    return value is not None and (
            is_bare_register(value)
            or (isinstance(value, Identifier) and re.fullmatch(r"param\d+", value.name) is not None)
    )


def _is_carried_constant(instr) -> bool:
    """`rN = true;` (a literal, no statement): a loop variable the body sets, re-primed at the top of a `for-in`
    header (96/2321 `recomputePluginOrdering`). It stays in the loop."""
    return instr.statement is None and isinstance(instr.value, (BooleanLiteral, NumericLiteral, StringLiteral, NullLiteral, UndefinedLiteral))


def _is_carried_copy(instr) -> bool:
    """A `Mov` whose source was folded into a member read (`r11 = r8.bubblingEventTypes;`, 98/2140
    `getNativeComponentAttributes`): a loop variable re-primed at the top of a `for-in` header from a register that
    already holds the value. It stays in the loop, like the other carried copies."""
    return instr.handler == "Mov" and instr.value is not None


def _prints_nothing(item) -> bool:
    """A block with no statement and no value: only its jump is left."""
    return isinstance(item, BasicBlock) and all(i.statement is None and i.value is None for i in item.instructions)


class ForEachRegionPass(RegionPass, RegionVisitor):
    """Reclassifies a plain LoopRegion as FOR_OF or FOR_IN where it matches.

    Targets loops LoopStructurer / LoopConditionRegionPass leave as
    the default `loop_kind == LoopKind.WHILE`, when the header matches
    the fixed instruction sequence Hermes emits for those constructs:

        for-of:  IteratorBegin (before the loop) -> IteratorNext
                 (loop header's first instruction) -> optional
                 IteratorClose, folded by TryStructurer into an
                 enclosing TryRegion - as `.finally_` when the try
                 body has an inlined copy of it on some exit (a
                 `break`/`return` inside the loop), otherwise left as
                 the faithful `catch (e) { it.return(); throw e }` it
                 is on the wire (see `_close_scaffold`)
        for-in:  GetPNameList (before the loop) -> GetNextPName
                 (loop header's first instruction), no try/finally

    Must run after LoopStructurer, TryStructurer, and
    LoopConditionRegionPass:
      - LoopStructurer:          loop.header_block must exist
      - TryStructurer:           for-of's IteratorClose must already be
                                  folded into a real FinallyRegion or a
                                  close-and-rethrow CatchRegion, or
                                  there is nothing here to match against
      - LoopConditionRegionPass: header.terminator has already been
                                  consumed into loop.condition, so the
                                  header's first instruction is
                                  reliably the IteratorNext/GetNextPName
                                  call and nothing else

    Conservative by design: any pattern that doesn't match exactly
    (wrong callee, mismatched iterator identity, unexpected `finally`
    content) is left as a plain while loop rather than guessed at - a
    missed for-of is a readability regression, a wrongly claimed one
    is a correctness regression (silently drops real cleanup code).
    """

    def run(self) -> None:
        self._for_in_loops: list[LoopRegion] = []
        self._loops: list[LoopRegion] = []
        # the copies in front of each `for-in`'s `GetNextPName`, see `_run_header_copies_on_exhaustion`
        self._header_copies: list[tuple[LoopRegion, list]] = []
        self.visit(self.graph.root)

        # Last: a loop a `try` claims (close scaffold) must keep that route.
        for loop in self._loops:
            self._try_recognize_for_of_bare(loop)

        # After the walk: unwrapping replaces a region in its parent's child list.
        for loop in self._for_in_loops:
            self._unwrap_property_list_guard(loop)

        # After the unwrapping: the copies go behind the loop where it ends up.
        self._run_header_copies_on_exhaustion()

    # -----------------------------------------------------------------
    # Tree walk - only TryRegion and LoopRegion need pass-specific
    # ordering (recognize-then-descend / descend-then-recognize);
    # every other region kind uses RegionVisitor's default recursion
    # unchanged, which already reaches SwitchRegion case/default
    # bodies without any special-casing here.
    # -----------------------------------------------------------------

    def visit_TryRegion(self, node: TryRegion) -> None:
        self.visit(node.try_body)
        # Check for-of *after* descending, so a nested loop inside
        # try_body is already itself recognized/unwrapped if it's
        # for-of; `_try_recognize_for_of` only acts on a LoopRegion
        # that is a *direct* child of try_body.
        self._try_recognize_for_of(node)

        node_catch = node.catch
        if node_catch:
            self.visit(node_catch.body)

        node_finally = node.finally_
        if node_finally:
            self.visit(node_finally.body)

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        self._loops.append(node)
        self._try_recognize_for_in(node)
        self.visit(node.body)
        self._try_recognize_for_of_with_inner_try(node)

    # -----------------------------------------------------------------
    # for-of
    # -----------------------------------------------------------------

    def _try_recognize_for_of(self, try_region: TryRegion) -> None:

        loop = self._direct_loop_child(try_region.try_body)

        if loop is None or loop.loop_kind is not LoopKind.WHILE:
            return

        next_call, next_instr, header_block = self._match_header_call(loop, "next")

        if next_call is None:
            return

        raw_iterator_ref = next_call.callee.obj

        iterator_expr = self._resolve_identifier(raw_iterator_ref, next_instr, header_block)

        iterable = self._match_call(iterator_expr, "GetIterator")

        if iterable is None:
            return

        scaffold = self._close_scaffold(try_region)

        if scaffold is not None:
            if not self._close_body_matches(scaffold, raw_iterator_ref, iterator_expr):
                if try_region.finally_ is not None:
                    # Something else lives in this finally (or the
                    # iterator identity doesn't line up) - don't touch
                    # it, the cleanup code is real and must stay visible.
                    return

                # A catch that merely LOOKS like close-and-rethrow but
                # closes something else is the user's own catch: the
                # loop is still a for-of, the try stays.
                scaffold = None

        loop.loop_kind = LoopKind.FOR_OF
        loop.iterable = iterable
        loop.loop_binding = next_instr.dest_reg

        self._strip_next_call_scaffold(header_block, next_instr)

        if scaffold is not None:
            self._unwrap_try(try_region, loop)
            self._strip_inline_closes(loop, raw_iterator_ref)

        self._drop_iterator_setup(iterator_expr)
        self._drop_exit_test(loop)
        self._fold_binding_pattern(loop)

    def _try_recognize_for_of_bare(self, loop: LoopRegion) -> None:
        """for-of with no close scaffold at all (no exception handler covers the loop).

        `IteratorNext; Mov; JStrictEqual it undefined -> exit` heads the loop and `LoopConditionRegionPass`
        leaves the test as the `while` condition, so the unrecognized form tests a register the body only
        sets AFTER the test (one iteration too late). The loop is a `for (x of xs)`; there is no close
        to unwrap, only the copies in front of a `break`/`return`."""
        if loop.loop_kind is not LoopKind.WHILE:
            return

        condition = loop.condition

        # (or the test stayed in the body as `if (rN === undefined) continue outer;`, see `_drop_exit_test`)
        if not (
                isinstance(condition, UnaryExpression)
                and condition.operator == UnaryOperator.LOGICAL_NOT
                and isinstance(condition.operand, BinaryExpression)
                and condition.operand.operator == BinaryOperator.STRICT_EQUAL
                and isinstance(condition.operand.left, Identifier)
                and isinstance(condition.operand.right, UndefinedLiteral)
        ) and not (condition is None and self._exit_test(loop) is not None):
            return

        next_call, next_instr, header_block = self._match_header_call(loop, "next")

        if next_call is None:
            return

        raw_iterator_ref = next_call.callee.obj
        iterator_expr = self._resolve_identifier(raw_iterator_ref, next_instr, header_block)
        iterable = self._match_call(iterator_expr, "GetIterator")

        if iterable is None:
            return

        loop.loop_kind = LoopKind.FOR_OF
        loop.iterable = iterable
        loop.loop_binding = next_instr.dest_reg
        loop.condition = None

        self._strip_next_call_scaffold(header_block, next_instr)
        self._strip_inline_closes(loop, raw_iterator_ref)
        self._drop_iterator_setup(iterator_expr)
        self._drop_exit_test(loop)
        self._fold_binding_pattern(loop)

    def _try_recognize_for_of_with_inner_try(self, loop: LoopRegion) -> None:
        """for-of whose close scaffold sits INSIDE the loop body.

        Plain `for (x of xs) { ... }` has the loop inside the try. When the
        body starts by destructuring the element (`for (const [k, v] of m)`),
        the try covers only the body - after the `next()` header - and
        TryStructurer nests it in the loop: `while (...) { <next>; try {
        body } catch (e) { it.return(); throw e } }`. Same construct, same
        scaffold, one level down.
        """
        if loop.loop_kind is not LoopKind.WHILE:
            return

        try_region = next((c for c in loop.body.children if isinstance(c, TryRegion)), None)

        if try_region is None:
            return

        next_call, next_instr, header_block = self._match_header_call(loop, "next")

        if next_call is None:
            return

        raw_iterator_ref = next_call.callee.obj
        iterator_expr = self._resolve_identifier(raw_iterator_ref, next_instr, header_block)
        iterable = self._match_call(iterator_expr, "GetIterator")

        if iterable is None:
            return

        scaffold = self._close_scaffold(try_region)

        if scaffold is None or not self._close_body_matches(scaffold, raw_iterator_ref, iterator_expr):
            return

        loop.loop_kind = LoopKind.FOR_OF
        loop.iterable = iterable
        loop.loop_binding = next_instr.dest_reg

        self._strip_next_call_scaffold(header_block, next_instr)

        body = loop.body
        index = body.children.index(try_region)
        inner = list(try_region.try_body.children)

        body.children[index:index + 1] = inner

        for child in inner:
            if hasattr(child, "parent"):
                child.parent = body

        body.invalidate_coverage()
        self._strip_inline_closes(loop, raw_iterator_ref)

        self._drop_iterator_setup(iterator_expr)
        self._drop_exit_test(loop)
        self._fold_binding_pattern(loop)

    def _drop_exit_test(self, loop: LoopRegion, strict: bool = False) -> None:
        """`for (x of xs) { if (rN === undefined) continue outer; ... }` -> the `if` goes.

        When the loop is the last thing in the body of an enclosing loop, the iterator's done test jumps to that
        loop's latch, so it is printed as a labeled `continue`, not as the loop's own condition (96/10393 `dfs`,
        96/1303 `processColorStops`). A `for-of` ends by itself and falls into the same latch, so the test is
        noise (and reads a register the body sets only after it). Only when nothing follows the loop on the way
        up to that enclosing loop."""
        child = self._exit_test(loop, strict)

        if child is not None:
            loop.body.children.remove(child)
            loop.body.invalidate_coverage()

    def _exit_test(self, loop: LoopRegion, strict: bool = False) -> Any:
        """The `if (rN === undefined) continue outer;` among the first children of `loop`'s body, or None."""
        for child in loop.body.children[:3]:
            if not isinstance(child, IfRegion):
                continue

            condition = child.condition

            if not (
                    child.else_body is None
                    and isinstance(condition, BinaryExpression)
                    and condition.operator == BinaryOperator.STRICT_EQUAL
                    and isinstance(condition.left, Identifier)
                    and isinstance(condition.right, UndefinedLiteral)
                    and len(child.then_body.children) == 1
                    and isinstance(child.then_body.children[0], BasicBlock)
            ):
                return None

            statements = [i.statement for i in child.then_body.children[0].instructions if i.statement is not None]

            if not (len(statements) == 1 and isinstance(statements[0], ContinueStatement)):
                return None

            target = self._enclosing_loop_it_ends(loop, strict)

            if target is None or statements[0].label is None or statements[0].label.name != getattr(target.label, "name", target.label):
                return None

            return child

        return None

    @staticmethod
    def _enclosing_loop_it_ends(loop: LoopRegion, strict: bool = False) -> Any:
        """The loop whose body `loop` is the very last thing of (through `if`/`try` arms), else None."""
        node = loop

        while True:
            parent = getattr(node, "parent", None)

            if parent is None:
                return None

            if isinstance(parent, SequenceRegion):
                if node not in parent.children:
                    return None

                # (a trailing block that only jumps back to the header prints nothing)
                after = parent.children[parent.children.index(node) + 1:]
                owner = getattr(parent, "parent", None)

                # In the enclosing loop's own body, its latch is where the `continue` lands: what stands from the
                # latch on runs on the fall-through too (96/10225: `r1 = r7; r2 = r8;` before the loop test).
                if isinstance(owner, LoopRegion) and owner.body is parent:
                    latches = set(owner.latches)

                    for position, item in enumerate(after):
                        blocks = {item} if isinstance(item, BasicBlock) else set(getattr(item, "covered_blocks", ()))

                        if blocks & latches:
                            after = after[:position]
                            break

                if any(not _prints_nothing(item) for item in after):
                    return None
            elif isinstance(parent, LoopRegion):
                return parent if parent.body is node else None
            elif strict and isinstance(parent, IfRegion):
                # `if (guard) { <latch code>; continue; } else { for-in }`: the loop's exit lands on the latch code
                # the other arm prints, so the done test is not noise (96/1132 `processBoxShadow`).
                other = parent.else_body if parent.then_body is node else parent.then_body

                if other is not None and any(
                        not _prints_nothing(block) for block in getattr(other, "covered_blocks", ())
                ):
                    return None

            node = parent

    def _fold_binding_pattern(self, loop: LoopRegion) -> None:
        """`for (const x of xs) { [a, b] = x; ... }` -> `for (const [a, b] of xs)`.

        Hermes binds the element to a register and destructures it as the
        body's first statement (through one more copy, `Mov t <- x`). Folded
        only when nothing afterwards still names the element register or the
        copy.
        """
        element = loop.loop_binding

        if not isinstance(element, int) or not isinstance(loop.body, SequenceRegion):
            return

        found: list[Any] = []

        for child in loop.body.children:
            if not isinstance(child, BasicBlock):
                break

            found.extend((child, instr) for instr in child.instructions)

            if len(found) >= 2:
                break

        def is_pattern(instr, source: int) -> bool:
            value = instr.value

            return (
                    instr.dest_reg is None
                    and isinstance(value, AssignmentExpression)
                    and isinstance(value.left, ArrayExpression)
                    and isinstance(value.right, Identifier)
                    and value.right.name == f"r{source}"
            )

        doomed = []
        copy_reg = None

        if found and is_pattern(found[0][1], element):
            doomed = [found[0]]
            pattern_instr = found[0][1]
        elif (
                len(found) >= 2
                and found[0][1].dest_reg is not None
                and isinstance(found[0][1].value, Identifier)
                and found[0][1].value.name == f"r{element}"
                and is_pattern(found[1][1], found[0][1].dest_reg)
        ):
            copy_reg = found[0][1].dest_reg
            doomed = [found[0], found[1]]
            pattern_instr = found[1][1]
        else:
            return

        live = SimpleNamespace(blocks=[b for b in self.cfg.blocks if b in self.graph.root.covered_blocks])
        pattern = pattern_instr.value.left

        # Nothing after the two statements may still name either register.
        for register in (element, copy_reg):
            if register is not None and _reads_register_by_name(live, register, pattern_instr.address):
                return

        names = []

        for item in pattern.elements:
            if isinstance(item, SpreadElement):
                assert isinstance(item.argument, Identifier)
                names.append(f"...{item.argument.name}")
            elif isinstance(item, Identifier):
                names.append(item.name)
            else:
                return

        for block, instr in doomed:
            block.instructions.remove(instr)

        loop.loop_binding = f"[{', '.join(names)}]"

    def _printed_blocks(self) -> SimpleNamespace:
        """The blocks the region tree still prints, as a `cfg`-like view for `_reads_register_by_name`.

        A copy whose value was inlined into its uses prints nothing and is left out."""
        return SimpleNamespace(blocks=[
            SimpleNamespace(instructions=[
                i for i in b.instructions if not (i.handler == "Mov" and i.definition_used)
            ])
            for b in self.cfg.blocks if b in self.graph.root.covered_blocks
        ])

    def _drop_iterator_setup(self, iterator_expr) -> None:
        """Remove the `rN = GetIterator(src)` the for-of now stands for.

        `for (const x of src)` creates and advances the iterator itself;
        the IteratorBegin statement in front of the loop is left over, and
        printing it (`r3 = GetIterator(r2)`) shows an iterator nothing uses.
        Only when no later code still names that register.
        """
        # The unwrapped try's close/rethrow blocks still sit in `cfg.blocks`
        # (and still say `rN.return()`), but nothing prints them any more:
        # only blocks the region tree still covers can read the register. A copy of the iterator
        # (`Mov y <- it`) whose value was inlined into its uses prints nothing; the uses that carry the
        # name are visible on their own (98/4310: the loop header's done-check copy).
        live = self._printed_blocks()

        for block in self.cfg.blocks:
            for instr in block.instructions:
                if instr.value is not iterator_expr or instr.handler != "IteratorBegin" or instr.dest_reg is None:
                    continue

                if _reads_register_by_name(live, instr.dest_reg, instr.address):
                    return

                block.instructions.remove(instr)
                return

    # -----------------------------------------------------------------
    # for-in
    # -----------------------------------------------------------------

    def _try_recognize_for_in(self, loop: LoopRegion) -> None:

        if loop.loop_kind is not LoopKind.WHILE:
            return

        next_call, next_instr, header_block = self._match_header_call(loop, "next", max_copies=8)

        if next_call is None:
            return

        list_expr = self._resolve_identifier(next_call.callee.obj, next_instr, header_block)

        obj = self._match_call(list_expr, "HermesPropertyIterator")

        if obj is None:
            return

        # A header that copies a member read before the call (`_is_carried_copy`) is only a `for-in` when its done test
        # is the loop's own condition or can go: a `continue <outer>` test that stays would be dead in a `for-in`,
        # whose end runs what follows the loop instead (98/2140 `getNativeComponentAttributes`, the inner loop).
        index = header_block.instructions.index(next_instr)

        if (
                loop.condition is None
                and any(
                    _is_carried_copy(i) and not (_is_plain_register_copy(i) or _is_carried_constant(i))
                    for i in header_block.instructions[:index]
                )
                and self._exit_test(loop, strict=True) is None
        ):
            return

        loop.loop_kind = LoopKind.FOR_IN
        loop.iterable = obj
        loop.loop_binding = next_instr.dest_reg

        # More than the one priming copy: the others are the loop-carried variables of the body, and what code after
        # the loop reads from them cannot be told apart from scaffolding here, so none of them goes.
        carried = header_block.instructions.index(next_instr) > 1
        in_front = header_block.instructions[:header_block.instructions.index(next_instr)]

        self._strip_next_call_scaffold(
            header_block, next_instr, keep_read_copy=lambda copy: carried or self._copy_is_read(copy, loop))
        self._header_copies.append((loop, [i for i in in_front if any(i is kept for kept in header_block.instructions)]))
        self._for_in_loops.append(loop)
        self._drop_exit_test(loop, strict=True)

    def _run_header_copies_on_exhaustion(self) -> None:
        """`r9 = r1; r0 = r9;` in front of `GetNextPName` also run on the pass that finds no more names.

        As the first statements of a `for-in` body they miss that pass, and `return r0` behind the loop gave the
        value from before the last iteration (F-446). What the code behind the loop reads of them is printed once
        more on every way back to the header: at the end of the body and in front of each `continue`. A `break`
        jumps past the header and gets nothing."""
        candidates = [(loop, copies) for loop, copies in self._header_copies if copies]

        if not candidates:
            return

        liveness = RegionLiveness(self.graph.root, printed=True)
        # collected first: an inserted copy is a new read, which the liveness of the next loop must not see half done
        found = [
            (loop, self._exhaustion_copies(copies, liveness.live_after_loop(loop), self._written_in(loop, copies)))
            for loop, copies in candidates
        ]

        for loop, repeated in found:
            if not repeated or not isinstance(loop.body, SequenceRegion):
                continue

            for block, jump in list(self._continues_of(loop.body, loop.label)):
                index = next(i for i, instr in enumerate(block.instructions) if instr is jump)
                block.instructions[index:index] = self._cloned(repeated)

            if self._falls_through(loop.body):
                block = BasicBlock(self.cfg.allocate_block_id(), address=-1)
                block.instructions = self._cloned(repeated)
                self.graph.insert_at(loop.body, len(loop.body.children), block)

    @staticmethod
    def _cloned(instructions) -> list:
        return [clone_instruction(instr, terminator=None, statement=False) for instr in instructions]

    def _written_in(self, loop, copies) -> set:
        """The registers a pass through the loop can change, apart from through the header `copies` themselves."""
        nodes: list = [loop]
        written: set = set()

        while nodes:
            node = nodes.pop()

            if isinstance(node, BasicBlock):
                written.update(i.dest_reg for i in node.instructions if not any(i is copy for copy in copies))
            elif isinstance(node, LoopRegion):
                written.add(getattr(node, "loop_binding", None))
                nodes.append(node.body)
            else:
                nodes.extend(child for child in self._children_of(node) if child is not None)

        return written

    @staticmethod
    def _children_of(node) -> list:
        if isinstance(node, SequenceRegion):
            return list(node.children)

        if isinstance(node, IfRegion):
            return [node.then_body, node.else_body]

        if isinstance(node, SwitchRegion):
            return [case.body for case in node.cases] + [node.default_body]

        if isinstance(node, TryRegion):
            return [node.try_body] + [part.body for part in (node.catch, node.finally_) if part is not None]

        return []

    @staticmethod
    def _exhaustion_copies(copies, live, changed: set) -> list:
        """The header copies that code behind the loop depends on, or none when running them twice is not the same
        as running them once (one writes what an earlier one reads): the header runs them again after ours.

        A copy whose register and sources no pass changes (`r7 = true;`) would only repeat what is already there."""
        if live is None:
            return []

        changed = set(changed)

        for instr in copies:
            if registers_in(instr.value) & changed:
                changed.add(instr.dest_reg)

        needed = set(live) & changed
        repeated = []

        for instr in reversed(copies):
            if instr.dest_reg in needed and instr.statement is None and not instr.definition_used and (
                    isinstance(instr.value, Identifier) or _is_carried_constant(instr)
            ):
                repeated.append(instr)
                needed.discard(instr.dest_reg)
                needed |= registers_in(instr.value)

        repeated.reverse()
        written = {instr.dest_reg for instr in repeated}
        read: set = set()

        for instr in copies:
            read |= registers_in(instr.value)

            if instr.dest_reg in written and instr.dest_reg in read:
                return []

        return repeated

    @classmethod
    def _continues_of(cls, node, label, nested: bool = False):
        """(block, instruction) of each `continue` under `node` that goes on with the loop with this label
        (`nested`: inside a loop of its own, where only the label names the outer one)."""
        if isinstance(node, BasicBlock):
            for instr in node.instructions:
                statement = instr.statement

                if not isinstance(statement, ContinueStatement):
                    continue

                if statement.label is None:
                    if not nested:
                        yield node, instr
                elif label is not None and statement.label.name == getattr(label, "name", label):
                    yield node, instr

            return

        if isinstance(node, LoopRegion):
            children, nested = [node.body], True
        else:
            children = cls._children_of(node)

        for child in children:
            if child is not None:
                yield from cls._continues_of(child, label, nested)

    @classmethod
    def _falls_through(cls, node) -> bool:
        """Can control reach the end of `node`? `True` when unsure: an unreachable copy does no harm."""
        if isinstance(node, BasicBlock):
            return not isinstance(node.terminator, (TerminatorReturn, TerminatorThrow)) and not any(
                isinstance(instr.statement, (BreakStatement, ContinueStatement)) for instr in node.instructions
            )

        if isinstance(node, SequenceRegion):
            return all(cls._falls_through(child) for child in node.children)

        if isinstance(node, IfRegion):
            return node.else_body is None or cls._falls_through(node.then_body) or cls._falls_through(node.else_body)

        return True

    def _copy_is_read(self, copy, loop) -> bool:
        """A `Mov` in front of `GetNextPName` is not an iterator priming copy: the completion-value copy
        (`Mov r15, r1`) that the BODY reads again stays (96/5001 `r20 = r15`); reads after the loop do not count."""
        if copy.dest_reg is None:
            return False

        # The copies back into the source register (`Mov r1, r15` ends every iteration) are the same scaffolding.
        source = copy.value.name if isinstance(copy.value, Identifier) else None
        back = (lambda i: i.handler == "Mov" and i.dest_reg is not None and f"r{i.dest_reg}" == source
                and isinstance(i.value, Identifier) and i.value.name == f"r{copy.dest_reg}")

        return _reads_register_by_name(SimpleNamespace(blocks=[
            SimpleNamespace(instructions=[
                i for i in b.instructions if not (i.handler == "Mov" and i.definition_used) and not back(i)
            ])
            for b in self.cfg.blocks if b in loop.covered_blocks
        ]), copy.dest_reg, copy.address)

    def _unwrap_property_list_guard(self, loop: LoopRegion) -> None:
        """Drop `rN = HermesPropertyIterator(obj); if (rN !== undefined) { for ... }`.

        `GetPNameList` yields `undefined` for a null/undefined object and Hermes
        guards the loop with a `JmpUndefined` on it. `for (const k in obj)` over
        such an object runs zero times anyway, so once the loop is a for-in the
        guard and the list's own definition say nothing the loop does not.
        Only when the loop is the guard's whole `then` arm, the guard has no
        `else`, and no later code names the list register. When other code
        shares the arm, the guard stays but tests `obj != null` instead.
        """
        arm = loop.parent
        guard = getattr(arm, "parent", None)

        if isinstance(arm, SequenceRegion) and self._drop_continue_guard(loop, arm):
            return

        if not isinstance(arm, SequenceRegion) or not isinstance(guard, IfRegion):
            return

        if guard.else_body is arm:
            self._merge_inverted_guard(loop, guard)
            return

        if guard.then_body is not arm or guard.else_body is not None:
            return

        whole_arm = [c for c in arm.children if not (isinstance(c, BasicBlock) and not c.instructions)] == [loop]
        condition = guard.condition

        if not (
                isinstance(condition, BinaryExpression)
                and condition.operator == BinaryOperator.STRICT_NOT_EQUAL
                and isinstance(condition.left, Identifier)
                and isinstance(condition.right, UndefinedLiteral)
                and condition.left.name[0] == "r"
                and condition.left.name[1:].isdigit()
        ):
            return

        register = int(condition.left.name[1:])
        outer = guard.parent

        if whole_arm and (not isinstance(outer, SequenceRegion) or guard not in outer.children):
            return

        definition = None

        for block in self.cfg.blocks:
            for instr in block.instructions:
                if (
                        instr.dest_reg == register
                        and instr.handler == "GetPNameList"
                        and self._match_call(instr.value, "HermesPropertyIterator") is loop.iterable
                        and (definition is None or instr.address > definition[1].address)
                ):
                    definition = (block, instr)

        if definition is None:
            return

        block, instr = definition

        # Only blocks the region tree still covers can read the register; the
        # guard's own test is the one read this removes.
        live = SimpleNamespace(blocks=[b for b in self.cfg.blocks if b in self.graph.root.covered_blocks])

        guard.condition = None

        # A later for-of/for-in that binds the same register name re-writes it
        # at the start of every iteration, so reads inside it are of the
        # binding, not of the list.
        rebound = [
            b for other in self._loops
            if other is not loop
            and other.loop_binding == register
            and other.covered_blocks
            and min(b.address for b in other.covered_blocks) > instr.address
            for b in other.covered_blocks
        ]

        try:
            read_later = _reads_register_by_name(
                live, register, instr.address, root=self.graph.root, ignore_blocks=rebound
            )
        finally:
            guard.condition = condition

        if read_later:
            return

        if not whole_arm:
            # Code after the loop shares the guard's arm, so the guard still
            # decides whether that code runs: keep it, but test the object
            # itself (`GetPNameList` is `undefined` exactly for null/undefined).
            if not (isinstance(loop.iterable, Identifier)):
                return

            later = block.instructions[block.instructions.index(instr) + 1:]

            if any(i.dest_reg is not None and f"r{i.dest_reg}" == loop.iterable.name for i in later):
                return

            guard.condition = BinaryExpression(loop.iterable, BinaryOperator.NOT_EQUAL, NullLiteral())
            block.instructions.remove(instr)
            return

        if not isinstance(outer, SequenceRegion):
            return

        index = outer.children.index(guard)
        outer.children[index] = loop
        loop.parent = outer
        outer.invalidate_coverage()
        block.instructions.remove(instr)

    def _drop_continue_guard(self, loop: LoopRegion, sequence: SequenceRegion) -> bool:
        """`if (rN === undefined) { continue; } for (k in obj) { if (rK === undefined) continue outer; ... }`
        -> `for (k in obj) { ... }` (98/13551 `build`).

        The loop is the guard's next sibling and ends the enclosing loop, so both the guard (`GetPNameList` is
        `undefined` only for null/undefined, which loop zero times) and the exit test fall into the same latch."""
        children = [c for c in sequence.children if not (isinstance(c, BasicBlock) and not c.instructions)]

        if loop not in children or children.index(loop) == 0:
            return False

        guard = children[children.index(loop) - 1]
        condition = getattr(guard, "condition", None)

        if not (
                isinstance(guard, IfRegion)
                and guard.else_body is None
                and isinstance(condition, BinaryExpression)
                and condition.operator == BinaryOperator.STRICT_EQUAL
                and isinstance(condition.left, Identifier)
                and isinstance(condition.right, UndefinedLiteral)
                and condition.left.name[0] == "r"
                and condition.left.name[1:].isdigit()
                and isinstance(guard.then_body, SequenceRegion)
        ):
            return False

        then_blocks: Any = guard.then_body.children

        if not (
                all(isinstance(c, BasicBlock) for c in then_blocks)
                and [i for b in then_blocks for i in b.instructions if i.statement is not None or i.dest_reg is not None]
                and all(
                    i.dest_reg is None and (i.statement is None or isinstance(i.statement, ContinueStatement))
                    for b in then_blocks for i in b.instructions
                )
                and any(isinstance(i.statement, ContinueStatement) and i.statement.label is None
                        for b in then_blocks for i in b.instructions)
        ):
            return False

        exit_test = self._exit_test(loop)
        target = self._enclosing_loop_it_ends(loop)
        node: Any = guard

        while node is not None and not isinstance(node, LoopRegion):
            node = getattr(node, "parent", None)

        # (An exit test already dropped by `_drop_exit_test` proved the same thing: nothing follows the loop up to
        # the latch the guard's `continue` goes to.)
        if target is None or node is not target:
            return False

        register = int(condition.left.name[1:])
        definition = None

        for block in self.cfg.blocks:
            for instr in block.instructions:
                if (
                        instr.dest_reg == register
                        and instr.handler == "GetPNameList"
                        and self._match_call(instr.value, "HermesPropertyIterator") is loop.iterable
                        and (definition is None or instr.address > definition[1].address)
                ):
                    definition = (block, instr)

        if definition is None:
            return False

        block, instr = definition
        live = SimpleNamespace(blocks=[b for b in self.cfg.blocks if b in self.graph.root.covered_blocks])
        guard.condition = None

        try:
            read_later = _reads_register_by_name(live, register, instr.address, root=self.graph.root)
        finally:
            guard.condition = condition

        if read_later:
            return False

        if exit_test is not None:
            loop.body.children.remove(exit_test)
            loop.body.invalidate_coverage()

        sequence.children.remove(guard)
        sequence.invalidate_coverage()
        block.instructions.remove(instr)

        return True

    def _merge_inverted_guard(self, loop: LoopRegion, guard: IfRegion) -> None:
        """`if (rN === undefined) { A; continue; } else { for (k in obj) { if (rK === undefined) continue outer; ... } }`
        -> `for (k in obj) { ... } A;`

        `GetPNameList` is `undefined` for a null/undefined object and the loop then runs zero times, so both ways meet
        at the code after the loop, which the structurer printed in the guard's `then` arm and reached from the loop by
        a labeled `continue`: for an object with keys `A` never ran (96/1132 `processBoxShadow` lost its `push`).
        Only when the `then` arm is that one block of code ending in the plain `continue` of the loop the `for-in` ends,
        the loop's exit test is the `continue` to that same loop, and nothing reads the list register afterwards."""
        condition = guard.condition
        arm = loop.parent

        if not (
                isinstance(condition, BinaryExpression)
                and condition.operator == BinaryOperator.STRICT_EQUAL
                and isinstance(condition.left, Identifier)
                and isinstance(condition.right, UndefinedLiteral)
                and condition.left.name[0] == "r"
                and condition.left.name[1:].isdigit()
                and isinstance(arm, SequenceRegion)
                and [c for c in arm.children if not (isinstance(c, BasicBlock) and not c.instructions)] == [loop]
        ):
            return

        outer = guard.parent
        then_blocks: Any = guard.then_body.children if isinstance(guard.then_body, SequenceRegion) else None

        if not (
                isinstance(outer, SequenceRegion)
                and guard in outer.children
                and then_blocks
                and all(isinstance(c, BasicBlock) for c in then_blocks)
        ):
            return

        statements = [(b, i) for b in then_blocks for i in b.instructions if i.statement is not None]

        if not (
                len(statements) == 1
                and isinstance(statements[0][1].statement, ContinueStatement)
                and statements[0][1].statement.label is None
                and statements[0][0] is then_blocks[-1]
                and statements[0][1] is then_blocks[-1].instructions[-1]
        ):
            return

        exit_test = self._exit_test(loop)
        target = self._enclosing_loop_it_ends(loop)

        if exit_test is None or target is None:
            return

        # The `then` arm's bare `continue` must land on the same loop the exit test names.
        node: Any = guard

        while node is not None and not isinstance(node, LoopRegion):
            node = getattr(node, "parent", None)

        if node is not target:
            return

        register = int(condition.left.name[1:])
        definition = None

        for block in self.cfg.blocks:
            for instr in block.instructions:
                if (
                        instr.dest_reg == register
                        and instr.handler == "GetPNameList"
                        and self._match_call(instr.value, "HermesPropertyIterator") is loop.iterable
                        and (definition is None or instr.address > definition[1].address)
                ):
                    definition = (block, instr)

        if definition is None:
            return

        block, instr = definition
        live = SimpleNamespace(blocks=[b for b in self.cfg.blocks if b in self.graph.root.covered_blocks])
        guard.condition = None

        try:
            read_later = _reads_register_by_name(live, register, instr.address, root=self.graph.root)
        finally:
            guard.condition = condition

        if read_later:
            return

        statements[0][1].statement = None
        loop.body.children.remove(exit_test)
        loop.body.invalidate_coverage()

        index = outer.children.index(guard)
        outer.children[index:index + 1] = [loop, *then_blocks]
        loop.parent = outer

        for moved in then_blocks:
            moved.parent = outer

        outer.invalidate_coverage()
        block.instructions.remove(instr)

    def _resolve_identifier(self, expr: Expression, before_instr, before_block: BasicBlock) -> Any:
        """Resolve a possibly-still-bare register reference to its defining expression.

        Thin wrapper around `transforms.shared.resolve_identifier` - the
        actual CFG-walk logic now lives there (extracted so
        `_finally_matcher`/`_predicates` can reuse it for
        register-aware finally-copy matching). See that function's own
        docstring for the full rationale and algorithm.
        """
        return _shared_resolve_identifier(expr, before_instr, before_block)

    # -----------------------------------------------------------------
    # Shared matching helpers
    # -----------------------------------------------------------------

    @staticmethod
    def _direct_loop_child(sequence: SequenceRegion) -> LoopRegion | None:
        for child in sequence.children:
            if isinstance(child, LoopRegion):
                return child
        return None

    @staticmethod
    def _match_header_call(loop: LoopRegion, method_name: str, max_copies: int = 1) -> tuple[Any, Any, Any]:
        """Match the header against `<x>.method_name()`, tolerating one
        priming `Mov` immediately before it.

        `<x>.method_name()` (IteratorNext/GetNextPName's lowering - see
        Iterator.py / GetNextPName.py's own handlers) is the header's
        literal first instruction as far back as hbc96. From hbc98
        onward, Hermes instead re-primes a scratch register from the
        iterable/iterator with a plain `Mov` immediately before every
        `IteratorNext`/`GetNextPName` call (feeding that call's own
        third operand - internal bookkeeping for the VM's fast-path
        check, with no JS-visible meaning: the loop's actual iterator
        identity is still `<x>` itself, read directly off the call's
        own callee, entirely unaffected by this extra Mov). Skipping
        past it here - rather than requiring the call at position 0 -
        is what recognizes hbc98's for-of/for-in at all; see
        `_strip_next_call_scaffold` for removing it once recognized.

        Deliberately tolerates AT MOST `max_copies` such leading
        instructions (1 for for-of, up to 8 for for-in, whose header
        carries loop variables), and only when it's a plain register-to-register copy: scanning
        further, or accepting anything else there, risks matching a
        `.next()` call that isn't this scaffold at all - e.g. one that
        genuinely runs after real loop-body content on a prior
        iteration due to how the blocks happened to merge, which is
        not a shape this pass should claim.

        Returns (CallExpression, OpcodeResult, BasicBlock), or
        (None, None, None) if neither position matches.
        """
        header = loop.header_block
        instructions = header.instructions

        if not instructions:
            return None, None, None

        call = ForEachRegionPass._match_next_call_instr(instructions[0], method_name)
        if call is not None:
            return call, instructions[0], header

        # A `for-in` whose body assigns variables carries them through copies at the top of the header (`r23 = r6;
        # r22 = r5; r3 = r23; ...`, 96/1339 `parseDropShadow`): any run of plain copies up to `max_copies` before the
        # call. They stay in the loop (the body reads them); only the call's own scaffold is removed.
        for index in range(min(max_copies, len(instructions) - 1)):
            if not (
                    _is_plain_register_copy(instructions[index])
                    or _is_carried_constant(instructions[index])
                    or _is_carried_copy(instructions[index])
            ):
                break

            call = ForEachRegionPass._match_next_call_instr(instructions[index + 1], method_name)
            if call is not None:
                return call, instructions[index + 1], header

        return None, None, None

    @staticmethod
    def _match_next_call_instr(instr, method_name: str) -> Any:
        value = instr.value
        if not isinstance(value, CallExpression):
            return None

        callee = value.callee

        if not isinstance(callee, MemberExpression):
            return None

        prop = callee.prop

        if not isinstance(prop, Identifier) or prop.name != method_name:
            return None

        return value

    @staticmethod
    def _match_call(expr: Expression, callee_name: str) -> Any:
        """Return the single argument of `callee_name(arg)`, or None.

        Matches the exact pseudo-call shape produced by IteratorBegin
        / GetPNameList.
        """
        if (
                isinstance(expr, CallExpression)
                and isinstance(expr.callee, Identifier)
                and expr.callee.name == callee_name
                and len(expr.arguments) == 1
        ):
            return expr.arguments[0]
        return None

    @staticmethod
    def _close_scaffold(try_region: TryRegion) -> Any:
        """The body that carries this try's iterator-close, or None.

        Hermes lowers a for-of's IteratorClose as an exception handler
        whose body is the `.return()` call followed by a rethrow of the
        caught exception. TryStructurer presents that handler as:

        - `try_region.finally_` when it found the handler's body inlined
          in the try body (Hermes does that at a `break`/`return`), or
        - `try_region.catch`, exactly as compiled, when it found no such
          copy: `catch (e) { it.return(); throw e }`. TryStructurer does
          not turn that into a `finally` - the shape alone cannot tell it
          from a user `catch` that rethrows, and doing so on the success
          path would run the close code that was only ever meant for a
          throw.

        Only a catch of that exact shape - a single block ending in a
        rethrow of its own bound exception - is offered as a scaffold; the
        body itself is then checked by `_close_body_matches`.
        """
        if try_region.finally_ is not None:
            return try_region.finally_.body

        catch = try_region.catch

        if catch is None or len(catch.body.children) != 1:
            return None

        block = catch.body.children[0]

        if not isinstance(block, BasicBlock) or not isinstance(block.terminator, TerminatorThrow):
            return None

        thrown = block.terminator.value

        if not isinstance(thrown, Identifier):
            return None

        expected = f"r{catch.exception_reg}" if catch.exception_reg is not None else catch.exception

        return catch.body if thrown.name == expected else None

    def _close_body_matches(
            self, scaffold_body: SequenceRegion, raw_iterator_ref, iterator_expr
    ) -> bool:
        """Return True if the body is a single matching .return() call.

        (`scaffold_body` is a `finally` body, or a close-and-rethrow
        `catch` body - see `_close_scaffold`. A catch's trailing rethrow
        carries no value of interest and is not counted.)

        The `finally`/Catch block here is reached ONLY through Hermes'
        implicit exception dispatch (see CFGBuilder._connect_edges,
        whose own docstring lists "Exception edges" under "Not yet
        supported") - it is never linked to the try body via ordinary
        `BasicBlock.predecessors`/`.successors` edges the way a normal
        fallthrough or jump target would be. Any attempt to resolve a
        bare register reference FROM this block by walking predecessors
        (`_resolve_identifier`'s CFG walk) therefore starts from an
        empty predecessor list and can never reach the iterator's real
        definition, no matter how correct the walk itself is elsewhere.

        Working around that by walking OUT from the header instead
        isn't needed: Hermes registers are stable for the whole
        function body (never renamed per block), so IteratorNext's
        iterator operand and IteratorClose's `.return()` receiver are
        simply the SAME register number when they refer to the same
        iterator - comparing the two bare references by name is both
        correct and entirely independent of the missing exception
        edges. `_resolve_identifier`'s CFG-walk-based structural
        comparison is kept as a fallback only, for the case (unproven
        so far, but allowed for by this pass's own docstring) where
        one side is already an inlined expression rather than a bare
        register.

        Expression trees don't reliably define __eq__ (see
        `_structural_key`'s own docstring for the same problem), so
        identity is compared structurally, not with `==`, whenever the
        fallback path is used.
        """
        candidates = [
            (block, instr)
            for block in scaffold_body.covered_blocks
            for instr in block.instructions
            if instr.value is not None and not isinstance(instr.terminator, TerminatorThrow)
        ]

        if len(candidates) != 1:
            return False

        finally_block, instr = candidates[0]
        value = instr.value

        if not isinstance(value, CallExpression) or value.arguments:
            return False

        if not isinstance(value.callee, MemberExpression):
            return False

        prop = value.callee.prop

        if not isinstance(prop, Identifier) or prop.name != "return":
            return False

        close_ref = value.callee.obj

        # Fast, CFG-independent path: same bare register name.
        if (
                isinstance(close_ref, Identifier)
                and isinstance(raw_iterator_ref, Identifier)
                and close_ref.name == raw_iterator_ref.name
        ):
            return True

        # Fallback: CFG-walk resolution (only reachable if the finally
        # block happens to have real predecessor edges after all, or if
        # close_ref was already inlined to a non-Identifier expression).
        resolved = self._resolve_identifier(close_ref, instr, finally_block)
        return structural_key(resolved) == structural_key(iterator_expr)

    # -----------------------------------------------------------------
    # Mutation
    # -----------------------------------------------------------------

    @staticmethod
    def _is_close_call(instr, iterator_ref) -> bool:
        value = instr.value

        return (
                isinstance(value, CallExpression)
                and not value.arguments
                and isinstance(value.callee, MemberExpression)
                and isinstance(value.callee.prop, Identifier)
                and value.callee.prop.name == "return"
                and isinstance(value.callee.obj, Identifier)
                and isinstance(iterator_ref, Identifier)
                and value.callee.obj.name == iterator_ref.name
        )

    def _strip_inline_closes(self, loop: LoopRegion, iterator_ref) -> None:
        """Drop `it.return();` right before a `break`/`return` inside a recognized for-of.

        Hermes copies the iterator close onto every way out of the loop; `for (x of xs)` already closes
        on `break` and `return`, so the copy is scaffolding too. A close is dropped when the block ends in a `return` (the value may be computed after it)
        or when only the `break` follows it."""
        for block in loop.body.covered_blocks:
            instructions = block.instructions

            for index in range(len(instructions) - 1, -1, -1):
                instr = instructions[index]

                if not self._is_close_call(instr, iterator_ref):
                    continue

                rest = instructions[index + 1:]
                before_break = len(rest) == 1 and isinstance(rest[0].statement, BreakStatement)
                before_return = isinstance(block.terminator, TerminatorReturn)

                if before_break or before_return:
                    del instructions[index]

                    # `r4 = r5; r5.return(); break;`: the copy fed nothing but the close (98/5913), and
                    # left in place it keeps the iterator register looking read.
                    if index > 0:
                        copy = instructions[index - 1]

                        if (
                                _is_plain_register_copy(copy)
                                and isinstance(copy.value, Identifier)
                                and isinstance(iterator_ref, Identifier)
                                and copy.value.name == iterator_ref.name
                                and copy.dest_reg is not None
                                and not any(reads_operand(i, copy.dest_reg) for i in instructions[index:])
                                and not _reads_register_by_name(self._printed_blocks(), copy.dest_reg, copy.address)
                        ):
                            del instructions[index - 1]

                    continue

            # `r8 = r2; r8.return(); break;`: the close reads the iterator through a scratch copy (98/5425).
            for index in range(len(instructions) - 2, 0, -1):
                copy, close, rest = instructions[index - 1], instructions[index], instructions[index + 1:]

                if (
                        _is_plain_register_copy(copy)
                        and isinstance(copy.value, Identifier)
                        and isinstance(iterator_ref, Identifier)
                        and copy.value.name == iterator_ref.name
                        and copy.dest_reg is not None
                        and self._is_close_call(close, Identifier(name=f"r{copy.dest_reg}"))
                        and (
                                (len(rest) == 1 and isinstance(rest[0].statement, BreakStatement))
                                or isinstance(block.terminator, TerminatorReturn)
                        )
                ):
                    del instructions[index - 1:index + 1]

            # `r11 = r2; return r8;`: the copy is what is left of such a close once the close itself is gone
            # (98/13334 `findInMenu`). Nothing after it reads the scratch register.
            if isinstance(block.terminator, TerminatorReturn):
                for index in range(len(instructions) - 1, -1, -1):
                    copy = instructions[index]

                    if not (
                            _is_plain_register_copy(copy)
                            and isinstance(copy.value, Identifier)
                            and isinstance(iterator_ref, Identifier)
                            and copy.value.name == iterator_ref.name
                            and copy.dest_reg is not None
                    ):
                        continue

                    name = f"r{copy.dest_reg}"
                    later = instructions[index + 1:]

                    # `r8 = r1; r8 = false; return r8;`: the scratch register is written again before anything
                    # reads it, so the copy holds nothing (98/8004 `deepEqual`).
                    overwritten = False

                    for item in later:
                        if reads_operand(item, copy.dest_reg):
                            break

                        if item.dest_reg == copy.dest_reg:
                            overwritten = True
                            break

                    if not overwritten and (
                            any(reads_operand(i, copy.dest_reg) for i in later) or mentions_register(
                            getattr(block.terminator, "value", None), name)):
                        continue

                    del instructions[index]

    @staticmethod
    def _strip_instruction(block: BasicBlock, instr) -> None:
        if instr in block.instructions:
            block.instructions.remove(instr)

    @staticmethod
    def _strip_next_call_scaffold(header_block: BasicBlock, next_instr, keep_read_copy=None) -> None:
        """Remove `next_instr` plus its Mov-priming neighbor(s), if any.

        See `_match_header_call`'s own docstring for why a plain
        register-copy immediately BEFORE the matched call is safe to
        remove. The same reasoning applies to one immediately AFTER
        it: Hermes copies the call's own iterator-identity operand
        into another scratch register right after the call, purely to
        feed the loop's own done-check - and that check itself is
        never rendered once `loop_kind` is FOR_OF/FOR_IN (compare
        `forOfTest`'s hbc96 vs hbc98 golden fixtures: neither prints a
        condition), so the register that would-be copy fed is already
        dead the moment recognition succeeds, independent of whether
        the copy instruction itself stays or goes.

        Matches only immediately-adjacent instructions, by position at
        call time - never a wider scan - for the same reason
        `_match_header_call` only looks one instruction ahead: this
        must stay tied to the specific position Hermes' own lowering
        puts it in, not "some Mov somewhere nearby".
        """
        instructions = header_block.instructions

        if next_instr not in instructions:
            return

        idx = instructions.index(next_instr)

        doomed = [next_instr]

        if idx > 0 and _is_plain_register_copy(instructions[idx - 1]) and not (
                keep_read_copy is not None and keep_read_copy(instructions[idx - 1])
        ):
            doomed.append(instructions[idx - 1])

        if idx + 1 < len(instructions) and _is_plain_register_copy(instructions[idx + 1]):
            doomed.append(instructions[idx + 1])

        for instr in doomed:
            header_block.instructions.remove(instr)

    @staticmethod
    def _unwrap_try(try_region: TryRegion, loop: LoopRegion) -> None:
        """Replace try_region with loop directly in the parent SequenceRegion.

        `for (const x of arr) {}` implies the iterator close - once
        `loop.loop_kind` is FOR_OF, the wrapping try/finally is pure
        scaffolding left over from how Hermes lowers the construct,
        not something the source ever wrote.

        Deliberately not routed through RegionGraph's block-level
        primitives (move/append/etc) - those operate on BasicBlocks,
        and this splices one Region (LoopRegion) in for another
        (TryRegion) as siblings inside the same parent SequenceRegion.
        `covered_blocks` caching is kept correct by calling
        invalidate_coverage() explicitly, the same contract those
        primitives follow internally.
        """
        parent = try_region.parent

        if not isinstance(parent, SequenceRegion):
            # Shouldn't happen post-TryStructurer/IfStructurer, but
            # don't silently corrupt the tree if it ever does.
            return

        idx = parent.children.index(try_region)

        try_region.try_body.children.remove(loop)
        try_region.try_body.invalidate_coverage()

        parent.children[idx] = loop
        loop.parent = parent
        parent.invalidate_coverage()
