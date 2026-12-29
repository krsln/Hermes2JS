from __future__ import annotations

from typing import Any, cast

import dataclasses
import re
from collections import deque

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import CatchRegion, LoopRegion, RegionVisitor
from hermes_decompiler.backend.transforms.shared import (
    is_bare_register, may_alias, read_members, stored_member, structural_key,
)
from hermes_decompiler.ir.expressions import (
    ArrayExpression, AssignmentExpression, AwaitExpression, CallExpression, Expression, Identifier, Literal,
    ObjectExpression, YieldExpression,
)
from hermes_decompiler.ir.statements import ReturnStatement, ThrowStatement
from ._base import RegionPass


class _LoopHeaderWrites(RegionVisitor):
    """(register, block) pairs for what a `for` header writes: its `update` runs at the end of the update block, its
    initializer on the way into the header block. Those instructions left their blocks, so a walk over the blocks
    passes them by and folds an older value (`return r6` printed as `return 0`, F-439)."""

    def __init__(self) -> None:
        self.found: set[tuple[int, int]] = set()

    def visit_LoopRegion(self, node: LoopRegion) -> None:
        for part, block in ((node.update, node.update_block), (node.initializer, node.header_block)):
            if isinstance(part, AssignmentExpression) and is_bare_register(part.left) and block is not None:
                self.found.add((int(part.left.name[1:]), block.id))

        super().visit_LoopRegion(node)


class ReturnValueResolutionPass(RegionPass):
    """Safely folds a bare `return rN;` / `throw rN;` back into its
    defining expression, once real CFG information is available.

    `Ret`/`Throw`'s own opcode handlers deliberately keep their value
    symbolic (`Identifier(f"r{N}")`, never inlined) rather than calling
    `get_register_expression` - that method inlines whatever value was
    MOST RECENTLY seen for a register during a single linear,
    ADDRESS-ORDER scan of the bytecode, with no notion of control flow
    at all. A register written only CONDITIONALLY (e.g. inside a
    `catch` block, or on only some loop iterations) and never
    rewritten afterward in ADDRESS order would get that conditional
    write inlined as if it always executes - silently producing a
    WRONG return/thrown value whenever the actual runtime path never
    took that write. This is exactly the bug this pass fixes for real:
    see tryCatchInsideLoopTest/section_15085, where `Ret r0` was
    rendering as `return r2 + 1;` - a copy of the `failures` counter's
    `catch`-only increment - regardless of whether any exception was
    ever actually caught during that particular call.

    This pass runs AFTER structuring, so (unlike the opcode handler)
    it has real CFG predecessor edges to work with. For each bare
    `rN` argument, it walks backward from the Return/Throw's own
    instruction across every predecessor path (the same
    reaching-definition technique as
    `ForEachRegionPass._resolve_identifier` - see that pass for the
    fuller rationale), and only folds in a value when EVERY path that
    finds a definition agrees on the exact same one. Any disagreement,
    or no definition found at all, leaves the bare reference in place
    - a missed inlining is a readability regression, a wrong one is a
    correctness regression, and this pass - like the rest of this
    codebase's region passes - always prefers the former.
    """

    def __init__(self, graph, cfg, flow=None) -> None:
        super().__init__(graph, cfg)
        self.flow = flow

    def run(self) -> None:
        headers = _LoopHeaderWrites()
        headers.visit(self.graph.root)
        self._header_writes = headers.found

        for block in list(self.graph.blocks()):
            for instr in list(block.instructions):
                statement = instr.statement

                if not isinstance(statement, (ReturnStatement, ThrowStatement)):
                    continue

                argument = statement.argument

                register = self._bare_register(argument)

                if register is None:
                    continue

                resolved, definition_instr = self._resolve_register(register, instr, block)

                if resolved is None:
                    continue

                # A pinned definition has a bare `rN` reference elsewhere
                # in the output, so its own statement is printed and `rN`
                # already names its value. Substituting the definition's
                # expression here as well would evaluate it a second time
                # (`r0 = r0 + 1; return r0 + 1` instead of `return r0`).
                #
                # Constants are exempt: re-evaluating `undefined`/`3`/`"x"`
                # is free, and folding them is what lets a trailing
                # `return undefined` be dropped (otherwise every function
                # whose `undefined` register also appeared as a call
                # argument would end in a stray `return rN;`).
                if (
                        definition_instr is not None
                        and definition_instr.definition_pinned
                        and not isinstance(resolved, Literal)
                ):
                    continue

                new_statement = statement.__class__(argument=resolved)
                instr.statement = new_statement
                instr.value = resolved

                terminator = instr.terminator

                if terminator is not None and hasattr(terminator, "value"):
                    instr.terminator = dataclasses.replace(cast(Any, terminator), value=resolved)

                # Only NOW - having actually committed to substituting
                # `resolved` into the Return/Throw statement - mark the
                # instruction that produced it as consumed
                # (`RegionPrinter` skips printing an instruction's own
                # `rN = ...;` fallback statement when
                # `definition_used` is set, the same flag
                # `get_register_expression`'s own `mark_used()` sets on
                # a normal, successful inline).
                #
                # Marking this EARLIER - e.g. unconditionally in
                # `Ret.py`/`Throw.py` itself, before this pass even
                # runs and regardless of whether a safe definition is
                # ever actually found - was tried and reverted: it told
                # the printer "this value was consumed elsewhere" for
                # EVERY return, even the many cases (identity-sensitive
                # values, ambiguous/conditional definitions) this pass
                # deliberately leaves unresolved. The defining
                # instruction's own statement (e.g. `let r0 = {};`,
                # `r0 = HermesInternal.concat.call(...)`) would then
                # silently vanish from the printed function while the
                # return still only said `return r0;` - the
                # computation itself disappearing from the output
                # entirely. Marking only HERE, exactly when (and only
                # when) a fold genuinely happens, keeps the two in
                # lockstep.
                #
                # ...except for a PINNED definition (a bare `rN` reference to
                # it exists elsewhere in the output - only a constant can get
                # this far, see above): its statement must keep printing, or
                # that other reference dangles (`r5.return(r0)` with no
                # `r0 = undefined`).
                if definition_instr is not None and not definition_instr.definition_pinned:
                    definition_instr.definition_used = True

    # -----------------------------------------------------------------
    # Bare-register detection
    # -----------------------------------------------------------------

    @staticmethod
    def _bare_register(expr) -> int | None:
        if (
                isinstance(expr, Identifier)
                and expr.name.startswith("r")
                and expr.name[1:].isdigit()
        ):
            return int(expr.name[1:])
        return None

    # -----------------------------------------------------------------
    # Reaching-definition resolution (mirrors
    # ForEachRegionPass._resolve_identifier - see that pass for the
    # full rationale of each step; duplicated rather than imported per
    # this codebase's own established precedent of not sharing
    # extraction targets across unrelated passes, e.g.
    # LoopInductionAliasPass's `_repoint_node`).
    # -----------------------------------------------------------------

    def _resolve_register(self, reg: int, before_instr, before_block: BasicBlock) -> tuple[Expression | None, Any]:
        """Resolve `reg`'s value at the point of `before_instr` (inside
        `before_block`) via backward BFS across every predecessor path,
        requiring every path that finds a definition to agree.

        Also refuses to fold in an identity-sensitive expression
        (`ObjectExpression`/`ArrayExpression`/`CallExpression`) - the
        same rule `get_register_expression` itself applies - since
        substituting those changes the code's aliasing semantics
        rather than simply naming a value, and isn't a mechanical
        "same value" fold the way a literal or arithmetic expression
        is.

        Returns `(value, defining_instr)` on success, so the caller
        can mark the instruction that produced it as consumed (see
        `run`'s own comment on why that has to happen only upon an
        actual, committed fold). Returns `(None, None)` (leave the
        bare reference as-is) unless a single, safe, unambiguous
        definition is found.
        """
        found, found_instr = self._find_definition_in_instructions(
            before_block.instructions, reg, stop_before=before_instr
        )

        # Instructions that run between the definition and `before_instr`
        # (all of them on the paths the walk below crosses): a memory store
        # among them makes a memory read stale (`_stored_after_read`).
        between: list = []
        definition_instrs: list = [found_instr] if found is not None else []

        if found is not None:
            instructions = before_block.instructions
            between = instructions[instructions.index(found_instr) + 1:instructions.index(before_instr)]

        if found is None:
            between = list(before_block.instructions[:before_block.instructions.index(before_instr)])
            visited = {before_block}
            queue = deque(before_block.predecessors)
            found_values = []
            detached_path = False
            header_write = False

            while queue:
                block = queue.popleft()

                if block in visited:
                    continue
                visited.add(block)

                if (reg, block.id) in self._header_writes:
                    header_write = True
                    continue

                value, value_instr = self._find_definition_in_instructions(block.instructions, reg)

                if value is not None:
                    found_values.append((value, value_instr))
                    definition_instrs.append(value_instr)
                    between.extend(block.instructions[block.instructions.index(value_instr) + 1:])
                    continue

                between.extend(block.instructions)
                queue.extend(block.predecessors)

                # A path that ends at a block nothing enters (a handler: the
                # exceptional edge is not in the CFG) without a definition
                # comes from somewhere this walk cannot see. The definitions
                # found on the other paths are then not ALL of them.
                if not block.predecessors and block is not self.cfg.entry:
                    detached_path = True

            if header_write:
                # The bare `rN` stays: a constant that was folded away on the way here has to print again. Anything
                # else is left as it is, printing a call a second time would run it twice.
                for instr in definition_instrs:
                    if isinstance(instr.value, Literal):
                        instr.definition_pinned = True
                        instr.definition_used = False

                return None, None

            # A block the structurers cut off (the step block of a loop around a `for-of`) looks like a handler to
            # this walk. Constants found on the other paths only hold when the original flow says the same, or
            # `return r0` after the loop printed as `return 0` (F-449).
            if (
                    found_values
                    and detached_path
                    and self.flow is not None
                    and all(isinstance(v, Literal) for v, _ in found_values)
                    and self._resolve_from_flow(reg, before_instr)[0] is None
            ):
                for instr in definition_instrs:
                    instr.definition_pinned = True
                    instr.definition_used = False

                return None, None

            if found_values and detached_path and not all(isinstance(v, Literal) for v, _ in found_values):
                # Inside the handler of a `catch (e)` that bound this register
                # the unseen path is the one that delivered the exception: it
                # agrees with the definitions found only when they all copy `e`.
                parameter = self._catch_parameter(reg, before_block)

                if parameter is not None and all(
                        structural_key(value) == structural_key(parameter) for value, _ in found_values
                ):
                    found_values = found_values[:1]
                else:
                    # The bare `rN` stays, so what defined it has to print.
                    for instr in definition_instrs:
                        instr.definition_pinned = True
                        instr.definition_used = False

                    return None, None

            if not found_values:
                parameter = self._catch_parameter(reg, before_block)

                if parameter is not None or self.flow is None:
                    return parameter, None

                # The structurers detached this block (an if-tail that was
                # merged, a try whose body moved out), so the live CFG says
                # nothing about what reaches it; the original flow does.
                return self._resolve_from_flow(reg, before_instr)

            first, first_instr = found_values[0]

            for other, _ in found_values[1:]:
                if structural_key(other) != structural_key(first):
                    return None, None

            found, found_instr = first, first_instr

        if isinstance(found, (ObjectExpression, ArrayExpression, CallExpression, YieldExpression, AwaitExpression)):
            return None, None

        if self._stored_after_read(found, between):
            # The load was already folded into an earlier reader (its
            # statement suppressed); the bare `rN` this leaves behind needs
            # it printed, or it dangles.
            for instr in definition_instrs:
                instr.definition_pinned = True
                instr.definition_used = False
            return None, None

        return found, found_instr

    _MEMORY_STORE_RE = re.compile(r"(Put|Store|Del)")

    @classmethod
    def _stored_after_read(cls, value, between) -> bool:
        """`r0 = r3[25]; r3[25] = null; throw r0`: a value that reads memory
        no longer holds once a store that may alias it ran between the load
        and its use."""
        reads = read_members(value)
        if not reads:
            return False

        for instr in between:
            if not cls._MEMORY_STORE_RE.match(instr.entry.opcode):
                continue

            store = stored_member(instr.value)
            if store is not False and any(may_alias(read, store) for read in reads):
                return True

        return False

    def _resolve_from_flow(self, reg: int, before_instr) -> tuple[Expression | None, Any]:
        """Same reaching-definition walk, over the pre-structuring flow. A
        `Ret` that tail-merging made out of several arms' copies is resolved
        along every one of them, and all must agree."""
        table = getattr(self.cfg, "tail_origins", {})
        origins: list[Any] = []
        pending = [before_instr]

        # Tail merges nest (`if / else if / else`): follow the copies' own copies.
        while pending:
            instruction = pending.pop()

            if any(instruction is seen for seen in origins):
                continue

            origins.append(instruction)
            pending.extend(table.get(id(instruction), ()))

        # The merged return is a copy the flow never saw: its originals are the paths.
        in_flow = {id(i) for _, _, instrs in self.flow.blocks for i in instrs}
        origins = [o for o in origins if id(o) in in_flow] or origins

        results = [self._resolve_from_flow_at(reg, origin) for origin in origins]

        first = results[0]

        for other in results[1:]:
            if first[0] is None or other[0] is None or structural_key(other[0]) != structural_key(first[0]):
                # The merged `return rN` stays bare, so every arm's own
                # `rN = ...` has to print (an arm's constant may have been
                # inlined into a `return` that no longer exists).
                for _, definition in results:
                    if definition is not None:
                        definition.definition_pinned = True
                        definition.definition_used = False

                return None, None

        return first

    def _resolve_from_flow_at(self, reg: int, before_instr) -> tuple[Expression | None, Any]:
        by_id = {bid: (succ, instrs) for bid, succ, instrs in self.flow.blocks}
        predecessors: dict[int, list[int]] = {bid: [] for bid in by_id}

        for bid, (succ, _) in by_id.items():
            for target in succ:
                predecessors.setdefault(target, []).append(bid)

        start = next(
            (bid for bid, (_, instrs) in by_id.items() if any(i is before_instr for i in instrs)), None
        )

        if start is None:
            return None, None

        value, instr = self._find_definition_in_instructions(by_id[start][1], reg, stop_before=before_instr)

        if value is None:
            visited = {start}
            queue = deque(predecessors.get(start, ()))
            found_values = []

            while queue:
                bid = queue.popleft()

                if bid in visited:
                    continue

                visited.add(bid)
                found, found_instr = self._find_definition_in_instructions(by_id[bid][1], reg)

                if found is not None:
                    found_values.append((found, found_instr))
                    continue

                queue.extend(predecessors.get(bid, ()))

            if not found_values:
                # A handler nothing enters in the flow (the exceptional edge is not in it): a literal that the
                # function writes to this register ONCE holds it on every path into the handler (96/2146
                # `throwAndUnwindWorkLoop`: `r3 = undefined` before the `try`, `return r3` in the `catch`).
                only = [
                    (i.value, i) for _, _, instrs in self.flow.blocks for i in instrs
                    if i.dest_reg == reg and i.value is not None
                ]
                # A constant loaded by a block that a merge took away (`r1 = undefined; if (p === r1)` folded into a
                # condition) is in no block of the flow, but the function still writes it once.
                only += [
                    (i.value, i) for i in getattr(self.cfg, "dropped_constants", ())
                    if i.dest_reg == reg and not any(i is o for _, o in only)
                ]

                if len(only) == 1 and isinstance(only[0][0], Literal):
                    return only[0]

                return None, None

            value, instr = found_values[0]

            for other, _ in found_values[1:]:
                if structural_key(other) != structural_key(value):
                    return None, None

        if isinstance(value, (ObjectExpression, ArrayExpression, CallExpression, YieldExpression, AwaitExpression)):
            return None, None

        return value, instr

    def _catch_parameter(self, reg: int, block: BasicBlock) -> Identifier | None:
        """`catch (e) { ...; throw rN }`: nothing in the CFG defines `rN`
        because the handler's own `Catch` was consumed into the catch
        parameter. If the enclosing catch bound exactly this register and no
        path inside it wrote the register again, the throw rethrows `e`."""
        region = self.graph.owner(block)

        while region is not None and not isinstance(region, CatchRegion):
            region = getattr(region, "parent", None)

        if region is None or region.exception_reg != reg or not region.exception:
            return None

        return Identifier(name=region.exception)

    @staticmethod
    def _find_definition_in_instructions(instructions, reg: int, stop_before=None) -> tuple[Expression | None, Any]:
        if stop_before is not None:
            try:
                cutoff = instructions.index(stop_before)
            except ValueError:
                cutoff = len(instructions)
            instructions = instructions[:cutoff]

        for instr in reversed(instructions):
            if instr.dest_reg == reg and instr.value is not None:
                return instr.value, instr

        return None, None
