"""
Rewrites a recognized hbc97+ generator state machine (see
`_generator_dispatch.detect`) into single-entry, sequential suspend
points - the CFG-level counterpart of what
`GeneratorStateMachineRegionPass` does on the region tree for hbc96's
StartGenerator-based machine.

Why this has to happen on the CFG, not the region tree
--------------------------------------------------------
hbc96's suspend/resume machinery is a single extra `if` per suspend point,
entirely local to where it appears - IfStructurer already turns it into a
clean IfRegion, and the region pass just folds that shape away.

hbc97+'s entry dispatch is not local. It gives every resume point's
target block an *extra predecessor* - the dispatch arm - on top of
whatever predecessor it already has in the function's normal control
flow. A resume point in the middle of a loop body is a real example: the
loop already has one predecessor (its own back edge), and the dispatch
arm adds a second, unrelated one. No structurer accepts that as a
single-entry region, so by the time a region tree exists the damage is
already done - the loop is permanently unstructurable, and the raw goto
that results has nothing to do with the loop itself.

So this pass removes the extra predecessor before any structurer looks
at the CFG: each suspend site's `Ret` is rewired directly to its resume
block, and every block whose only purpose was the dispatch (the
reentrancy/exhausted guards, the comparison chain, each arm's
`.throw()`/`.return()` preamble) is deleted outright. What's left is
ordinary single-entry control flow that every existing structurer already
knows how to handle.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any, cast

from hermes_decompiler.backend.transforms.cfg_passes._instruction_clone import clone_instruction
from hermes_decompiler.backend.transforms.shared._repoint import repoint_node, repoint_terminator
from hermes_decompiler.backend.analysis.cfg import BasicBlock, CFG
from hermes_decompiler.backend.transforms.cfg_passes._generator_dispatch import (
    GeneratorDispatch, SuspendSite, _operands, _STORE_ENV_HANDLERS, _LOAD_ENV_HANDLERS, _LOAD_CONST_HANDLERS,
)
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.expressions import AwaitExpression, Identifier, YieldExpression
from hermes_decompiler.ir.expressions.Literals import BooleanLiteral, NullLiteral, NumericLiteral, StringLiteral
from hermes_decompiler.ir.terminators import (
    TerminatorConditionalBranch, TerminatorJump, TerminatorThrow,
)

logger = get_logger(__name__)

_PARAM_RE = re.compile(r"UInt8:\s*(-?\d+)")


def _literal_expression(value) -> Any:
    """
    The IR literal node for a value Hermes baked directly into a
    NewObjectWithBuffer template - i.e. a yielded/awaited expression that
    was a compile-time constant in the source (`yield 1`, not `yield i`).

    `None` itself never reaches here: `_extract_yield_value` treats a
    `None` "value" property in the template as "not baked in, expect a
    following PutOwnBySlotIdx instead" (Hermes's own encoding for
    `{value: undefined, ...}` uses this same `None` placeholder as a
    literal `undefined` in *other* contexts, which is exactly the
    ambiguity that rules out treating a bare `None` as one here).
    """
    if isinstance(value, bool):
        return BooleanLiteral(value=value)
    if isinstance(value, (int, float)):
        return NumericLiteral(value=value)
    if isinstance(value, str):
        return StringLiteral(value=value)

    return NullLiteral()


#: Instructions a suspend site's tail may consist of, beyond the value
#: expression itself, and still be recognized: register shuffling and
#: environment stores (the resume-point/state writes, and any other
#: protocol bookkeeping alongside them - see the module docstring on
#: `_generator_dispatch` for why more than just the resume slot gets
#: written here), then the `{value, done: false}` object construction.
#: Anything else in the tail is unrecognized and the site is left alone.
_CONSTANT_LOADS = frozenset({"LoadConstUInt8", "LoadConstZero", "LoadConstInt"})

_TAIL_HANDLERS = frozenset({
    "Mov",
    "StoreToEnvironment", "StoreToEnvironmentL",
    "StoreNPToEnvironment", "StoreNPToEnvironmentL",
    "NewObjectWithBuffer", "NewObjectWithBufferLong",
    "PutOwnBySlotIdx",
    # The Ret opcode's own OpcodeResult is present in block.instructions
    # *in addition to* being block.terminator - this pass replaces the
    # terminator outright (see _apply_fold), so its instructions-list
    # twin is inert leftover, not a real statement to preserve or reject.
    "Ret",
})

_FILL_HANDLERS = frozenset({"DefineOwnInDenseArray", "DefineOwnInDenseArrayL", "PutOwnByIndex", "PutOwnByIndexL"})

_PROLOGUE_DEFS = frozenset({
    "GetParentEnvironment", "GetEnvironment", "LoadConstUndefined", "LoadConstNull", "LoadConstTrue",
    "LoadConstFalse", "LoadConstZero", "LoadConstUInt8", "LoadConstInt",
})
_MAX_REENTRY_BLOCKS = 8  # a re-entered state's code is copied per re-entry: only small exits


class GeneratorStateDispatchCfgPass:
    """
    Applies one recognized `GeneratorDispatch` to `cfg`, in place.

    Deliberately all-or-nothing: `run()` either transforms every suspend
    site and returns True, or changes nothing at all and returns False.
    A half-applied rewrite - some sites folded, others still reading a
    resume slot that no longer gets written because its dispatch chain
    was removed - would silently produce wrong code, which is worse than
    leaving the whole function in its raw, merely-ugly form.
    """

    def __init__(self, cfg: CFG, dispatch: GeneratorDispatch, is_async: bool) -> None:
        self.cfg = cfg
        self.dispatch = dispatch
        self.is_async = is_async

    def run(self) -> bool:
        by_address = {block.address: block for block in self.cfg.blocks}

        entry_address = self.dispatch.dispatch_targets.get(0)
        entry_block = by_address.get(entry_address) if entry_address is not None else None

        if entry_block is None:
            logger.debug(
                "Generator dispatch: resume point 0 target 0x%x is not a known block; "
                "leaving the raw form in place.",
                entry_address if entry_address is not None else -1,
            )
            return False

        foldable = []  # [(SuspendSite, continuation_block, cut_index, OpcodeResult), ...]

        for site in self.dispatch.suspend_sites:
            continuation = by_address.get(self.dispatch.dispatch_targets[site.resume_point])

            if continuation is None:
                logger.debug(
                    "Generator dispatch: resume point %d has no resolvable target block; "
                    "leaving the raw form in place.",
                    site.resume_point,
                )
                return False

            folded = self._fold_site(site, continuation)

            if folded is None:
                return False

            cut_index, result = folded
            foldable.append((site, continuation, cut_index, result))

        # Every site parsed - simulate the rewiring's effect on
        # reachability *before* touching `cfg` at all, and bail if the
        # dispatch chain would still be reachable afterward. This is not
        # hypothetical: a catch handler cleaning up after an exception
        # mid-suspend can jump straight back into the entry dispatch to
        # re-derive where to resume/re-throw - real generator semantics
        # the JS engine would provide natively once real `yield`s exist,
        # but Hermes still has to hand-implement here, exactly like the
        # reentrancy guard. When that happens, the dispatch chain is not
        # actually dead, and folding the sites anyway would remove the
        # only route back to it while leaving it looking abandoned -
        # confusing at best. See `_dispatch_survives`.
        site_continuations = {site.block.id: continuation for site, continuation, _, _ in foldable}
        dispatch_ids = {block.id for block in self.dispatch.dispatch_blocks}

        # A catch that re-enters the chain with a known state is a jump to that state's target; simulate the
        # threaded jump the same way as the sites' rewiring.
        reentries = self._reentry_jumps(by_address)
        site_continuations.update({block.id: target for block, target in reentries})

        if self._dispatch_survives(entry_block, site_continuations, dispatch_ids):
            logger.debug(
                "Generator dispatch on env[%d]: the entry dispatch chain is still reachable "
                "after simulating the rewrite (likely a catch handler re-entering it to "
                "resume/re-throw) - leaving the raw form in place rather than folding the "
                "sites while stranding it.",
                self.dispatch.resume_slot,
            )
            return False

        # Read BEFORE the rewrite deletes the dispatch prologue they live in.
        prelude = self._read_prelude()
        sent_load = self._read_sent_value_load()

        # Nothing above this point touched `cfg`.
        #
        # The re-entries are threaded FIRST: `_reentry_jumps` validated each target's exit closure against the
        # CFG as it is now, and folding the sites rewires edges (98/99 section 14839: a site's continuation
        # becomes a predecessor of the exit's loop head, so the closure stops being acyclic and `_thread_reentry`
        # found nothing to copy -> `KeyError`). The copies are exit code only (no suspend sites), so the folds
        # are unaffected by them.
        for block, target in reentries:
            self._thread_reentry(block, target)

        for site, continuation, cut_index, result in foldable:
            self._apply_fold(site, continuation, cut_index, result)

        # What else the prologue defined (`r9 = getParentEnvironment(1)`, `r8 = getEnvironment(r10, 1)`, constants)
        # is read by the body too (98/13832 `pull`: `r1[2] = r9`, 98/14155: `await r8[0]`); it goes with the
        # prologue, so remember it to define it again.
        head_address = min(b.address for b in self.dispatch.dispatch_blocks)
        outer_defs = [
            i for b in self.cfg.blocks if b.address < head_address for i in b.instructions
            if i.handler in _PROLOGUE_DEFS and i.dest_reg is not None and (prelude is None or i is not prelude[0])
        ]

        self._prune_unreachable(entry_block)
        self._strip_protocol_writes(prelude, entry_block)

        restored = True

        while restored:
            restored = False

            for instruction in reversed(outer_defs):
                if (
                        not any(instruction in b.instructions for b in self.cfg.blocks)
                        and instruction.dest_reg is not None
                        and self._is_read(instruction.dest_reg)
                ):
                    entry_block.instructions.insert(0, instruction)
                    restored = True
        if sent_load is not None:
            self._bind_resumed_value(sent_load, entry_block, foldable)

        self._order_by_control_flow(entry_block)
        self._order_try_blocks()

        return True

    def _read_sent_value_load(self) -> OpcodeResult | None:
        """The `rS = LoadParam 2` of the prologue: what `next(v)` resumes the body with, read by name (`param2`)."""
        loads = [
            instruction for block in self.cfg.blocks for instruction in block.instructions
            if instruction.handler == "LoadParam" and _operands(instruction)[1:2] == [2]
        ]

        return loads[0] if len(loads) == 1 else None

    @staticmethod
    def _named(block: BasicBlock, name: str):
        """Every `Identifier` called `name` that the block's instructions and terminator hold."""
        trees: list[Node] = [tree for i in block.instructions for tree in (i.value, i.statement) if tree is not None]

        if block.terminator is not None:
            trees += [
                value for field in dataclasses.fields(cast(Any, block.terminator))
                if isinstance(value := getattr(block.terminator, field.name), Node)
            ]

        while trees:
            node = trees.pop()

            if isinstance(node, Identifier):
                if node.name == name:
                    yield node

                continue

            for field in dataclasses.fields(node):
                value = getattr(node, field.name)
                trees += [item for item in (value if isinstance(value, tuple) else (value,)) if isinstance(item, Node)]

    def _bind_resumed_value(self, sent_load: OpcodeResult, entry_block: BasicBlock, foldable: list) -> None:
        """`x = await y;`: give the suspends whose resumed value is read a register to keep it in (F-423).

        The prologue loads the sent value into a register once, and every read of it - in any continuation - names
        `param2`, which no signature declares. Registers do not survive a suspend here (the state lives in the
        environment), so a read between a resume and the next suspend is that suspend's value: it becomes
        `rS = await y`, and the reads become `rS`. A read ahead of the first suspend (`function.sent`) has no
        statement to bind it, so then everything stays as it was.
        """
        sent = sent_load.value
        if not isinstance(sent, Identifier):
            return

        def reads(block: BasicBlock) -> bool:
            return any(True for _ in self._named(block, sent.name))

        suspends = {site.block.id for site, _, _, _ in foldable}

        def until_suspended(start: BasicBlock) -> list[BasicBlock]:
            seen, stack = {start.id: start}, [start]

            while stack:
                block = stack.pop()

                if block.id in suspends:
                    continue

                for successor in block.successors:
                    if successor.id not in seen:
                        seen[successor.id] = successor
                        stack.append(successor)

            return list(seen.values())

        if any(reads(block) for block in until_suspended(entry_block)):
            return

        resumed = [
            result for _, continuation, _, result in foldable
            if any(reads(block) for block in until_suspended(continuation))
        ]

        if not resumed:
            return

        written = [i.dest_reg for block in self.cfg.blocks for i in block.instructions if i.dest_reg is not None]
        register = sent_load.dest_reg

        if register in written:
            register = max(written) + 1

        name = Identifier(name=f"r{register}")

        for block in self.cfg.blocks:
            # One `LoadParam`, but not one object: a handler may name the register's content afresh.
            for read in list(self._named(block, sent.name)):
                for instruction in block.instructions:
                    if instruction.value is not None:
                        instruction.value = repoint_node(instruction.value, read, name, structural=False)[0]

                    if instruction.statement is not None:
                        instruction.statement = repoint_node(instruction.statement, read, name, structural=False)[0]

                if block.terminator is not None:
                    terminator = repoint_terminator(block.terminator, read, name, False)

                    for instruction in block.instructions:
                        if instruction.terminator is block.terminator:
                            instruction.terminator = terminator

                    block.terminator = terminator

        for result in resumed:
            result.dest_reg = register

    def _order_try_blocks(self) -> None:
        """`try_blocks` was listed in address order when the CFG was built; the structurer starts the `try` at its
        first entry. The fold moves a continuation in front of its site (the resume code sits at a lower address
        than the code that suspends), so the first block by address is no longer the first one the `try` runs
        into: in 98/12918 the `try` began after the `await` it protects. Sort them by the new block order."""
        position = {block.id: n for n, block in enumerate(self.cfg.blocks)}

        for handler in self.cfg.exception_handlers:
            handler["try_blocks"] = sorted(handler["try_blocks"], key=lambda b: position.get(b.id, len(position)))

    # ------------------------------------------------------------------
    # Block order
    # ------------------------------------------------------------------

    def _order_by_control_flow(self, entry_block: BasicBlock) -> None:
        """
        Put `cfg.blocks` in an order every forward edge respects.

        `SequenceStructurer` takes `cfg.blocks` as the top-level statement
        order, which for ordinary code is address order. Folding the
        suspend sites breaks that: the compiler lays the resume
        continuations out *before* the code that reaches them (`yield 1`
        at 0x12c resumes at 0xdc, which `yield 2` resumes at 0xa5, ...),
        so address order printed the post-resume body above the code
        that runs first, and the environment prologue below the reads.

        Kahn's algorithm over the forward edges (successors plus
        try-block -> handler), always taking the lowest-address ready
        block, keeps address order wherever it is already valid - so
        functions the fold did not reorder print exactly as before.
        Back edges (found by a DFS from the entry) are left out, or a
        loop header would wait on its own latch.
        """
        blocks = self.cfg.blocks
        ids = {block.id for block in blocks}
        edges: dict[int, list[BasicBlock]] = {block.id: [] for block in blocks}

        for block in blocks:
            edges[block.id].extend(s for s in block.successors if s.id in ids)

        for handler in self.cfg.exception_handlers:
            handler_block = handler["handler_block"]

            if handler_block.id not in ids:
                continue

            for try_block in handler["try_blocks"]:
                if try_block.id in ids and try_block is not handler_block:
                    edges[try_block.id].append(handler_block)

        # Back edges: an edge into a block still on the DFS stack.
        back: set[tuple[int, int]] = set()
        state: dict[int, int] = {}  # 1 = on stack, 2 = done

        for root in [entry_block, *sorted(blocks, key=lambda b: b.address)]:
            if root.id in state:
                continue

            state[root.id] = 1
            stack = [(root, iter(edges[root.id]))]

            while stack:
                node, children = stack[-1]

                for child in children:
                    if state.get(child.id) == 1:
                        back.add((node.id, child.id))
                    elif child.id not in state:
                        state[child.id] = 1
                        stack.append((child, iter(edges[child.id])))
                        break
                else:
                    state[node.id] = 2
                    stack.pop()

        import heapq

        indegree = {block.id: 0 for block in blocks}
        for block in blocks:
            for target in edges[block.id]:
                if (block.id, target.id) not in back:
                    indegree[target.id] += 1

        heap = [(b.address, b.id, b) for b in blocks if indegree[b.id] == 0]
        heapq.heapify(heap)
        ordered: list[BasicBlock] = []

        while heap:
            _, _, block = heapq.heappop(heap)
            ordered.append(block)

            for target in edges[block.id]:
                if (block.id, target.id) in back:
                    continue

                indegree[target.id] -= 1

                if indegree[target.id] == 0:
                    heapq.heappush(heap, (target.address, target.id, target))

        if len(ordered) == len(blocks):
            self.cfg.blocks = ordered

    # ------------------------------------------------------------------
    # Protocol bookkeeping that outlives the dispatch
    # ------------------------------------------------------------------

    def _read_prelude(self) -> Any:
        """`(env instruction, env register, state slot, state mirror register)`
        of the dispatch prologue:

            rE = getParentEnvironment(0)
            rS = rE[state_slot]          # LoadFromEnvironment
            rM = rS                      # Mov: a register mirror of the state

        or None when the function does not start that way.
        """
        entry = min(self.cfg.blocks, key=lambda block: block.address)
        env_instruction = next(
            (i for i in entry.instructions if i.handler == "GetParentEnvironment" and i.dest_reg is not None),
            None,
        )

        if env_instruction is None:
            return None

        env_reg = env_instruction.dest_reg
        state_slot = state_load = mirror = None

        for instruction in entry.instructions:
            operands = _operands(instruction)

            if state_slot is None:
                if instruction.handler in _LOAD_ENV_HANDLERS and len(operands) >= 3 and operands[1] == env_reg:
                    state_load, state_slot = operands[0], operands[2]
            elif instruction.handler == "Mov" and len(operands) >= 2 and operands[1] == state_load:
                mirror = operands[0]
                break

        if state_slot is None or state_slot == self.dispatch.resume_slot:
            return None

        return env_instruction, env_reg, state_slot, mirror

    def _strip_protocol_writes(self, prelude, entry_block: BasicBlock) -> None:
        """
        Remove what is left of the state machine's own bookkeeping, and keep
        the environment register the real code still reads alive.

        The dispatch is gone, but every suspend site and every completion
        path still writes the resume slot and the state slot (`r1[1] = 3;
        r2 = 1; r1[0] = 1; yield 3`), and the prologue that defined `rE`
        went with the dispatch - so those writes, and every captured
        variable the body touches (`r1[4]`), named a register nothing
        defined. The two slots are protocol by construction (the entry
        dispatch reads them and nothing else), so the writes are dropped; the
        environment register, which also carries the body's own captured
        variables, is re-defined at the top of the first user block when
        anything still reads it.
        """
        if prelude is None:
            return

        env_instruction, env_reg, state_slot, mirror = prelude
        slots = {self.dispatch.resume_slot, state_slot}
        freed: set[int] = set()

        for block in self.cfg.blocks:
            kept = []

            for instruction in block.instructions:
                operands = _operands(instruction)

                if (
                        instruction.handler in _STORE_ENV_HANDLERS
                        and len(operands) >= 3
                        and operands[0] == env_reg
                        and operands[1] in slots
                ):
                    freed.add(operands[2])
                    continue

                kept.append(instruction)

            block.instructions = kept

        if mirror is not None and not self._is_read(mirror, ignore_handlers=("Mov",)):
            for block in self.cfg.blocks:
                kept = []

                for instruction in block.instructions:
                    operands = _operands(instruction)

                    if instruction.handler == "Mov" and len(operands) >= 2 and operands[0] == mirror:
                        freed.add(operands[1])
                        continue

                    kept.append(instruction)

                block.instructions = kept

        # Constants that only fed the removed writes (`r8 = 1; r1[2] = r8`).
        for block in self.cfg.blocks:
            block.instructions = [
                instruction for instruction in block.instructions
                if not (
                        instruction.handler in _LOAD_CONST_HANDLERS
                        and instruction.dest_reg in freed
                        and not self._is_read(instruction.dest_reg)
                )
            ]

        self._drop_rethrow_only_handlers()

        already_defined = any(env_instruction in block.instructions for block in self.cfg.blocks)

        if not already_defined and self._is_read(env_reg):
            entry_block.instructions.insert(0, env_instruction)

    def _drop_rethrow_only_handlers(self) -> None:
        """Remove `catch (e) { throw e }`.

        The generator's own completion handler was `rX = caught; env[state] =
        COMPLETED; throw rX`. With the state write gone what is left rethrows
        the exception unchanged, which is what no handler at all does, and
        would print as a `catch` that only rethrows.
        """
        surviving = []
        dropped_ids: set[int] = set()

        for handler in self.cfg.exception_handlers:
            block = handler["handler_block"]
            catch = [i for i in block.instructions if i.handler == "Catch"]
            # The Throw opcode's own result sits in `instructions` next to the
            # terminator it became (same as `Ret`, see `_TAIL_HANDLERS`).
            others = [i for i in block.instructions if i.handler not in ("Catch", "Throw")]
            terminator = block.terminator

            if (
                    len(catch) == 1
                    and not others
                    and isinstance(terminator, TerminatorThrow)
                    and isinstance(terminator.value, Identifier)
                    and terminator.value.name == f"r{catch[0].dest_reg}"
            ):
                dropped_ids.add(block.id)
                continue

            surviving.append(handler)

        if not dropped_ids:
            return

        self.cfg.exception_handlers = surviving
        self.cfg.blocks = [b for b in self.cfg.blocks if b.id not in dropped_ids]

        for block in self.cfg.blocks:
            block.predecessors = [p for p in block.predecessors if p.id not in dropped_ids]
            block.successors = [x for x in block.successors if x.id not in dropped_ids]

    def _is_read(self, register: int, ignore_handlers: tuple[str, ...] = ()) -> bool:
        """Is `rN` named by any remaining instruction or terminator?"""
        name = f"r{register}"

        def mentions(node) -> bool:
            if isinstance(node, Identifier):
                return node.name == name

            if not isinstance(node, Node):
                return False

            return any(mentions(child) for child in node.children if isinstance(child, Node))

        for block in self.cfg.blocks:
            for instruction in block.instructions:
                if instruction.handler in ignore_handlers:
                    continue

                for held in (instruction.value, instruction.statement, instruction.terminator):
                    if held is not None and mentions(held):
                        return True

            if block.terminator is not None and mentions(block.terminator):
                return True

        return False

    def _dispatch_survives(
            self,
            entry_block: BasicBlock,
            site_continuations: dict[int, BasicBlock],
            dispatch_ids: set[int],
    ) -> bool:
        """
        True if any of `dispatch_ids` would still be reachable from
        `entry_block` after rewiring - computed by walking the *current*
        graph's real `.successors`, except at a site block, where the walk
        follows its future continuation instead (the rewire this class is
        about to apply, simulated rather than performed). Reads only;
        nothing here is mutated.

        Mirrors `_prune_unreachable`'s own traversal, including the
        exception-handler fixed point - a handler whose `try_blocks`
        happens to include a site block needs that same substitution
        applied before deciding whether the handler itself, and the rest
        of its protected range, are reachable.
        """
        reachable: set[int] = set()
        frontier = [entry_block]

        while frontier:
            new_frontier: list[BasicBlock] = []

            for block in frontier:
                if block.id in reachable:
                    continue
                reachable.add(block.id)

                if block.id in site_continuations:
                    new_frontier.append(site_continuations[block.id])
                else:
                    new_frontier.extend(block.successors)

            for handler in self.cfg.exception_handlers:
                handler_block = handler["handler_block"]

                if handler_block.id in reachable:
                    continue

                if any(b.id in reachable for b in handler["try_blocks"]):
                    new_frontier.append(handler_block)

            frontier = new_frontier

        return bool(reachable & dispatch_ids)

    # ------------------------------------------------------------------
    # Re-entries of the dispatch chain
    # ------------------------------------------------------------------

    def _reentry_jumps(self, by_address: dict[int, BasicBlock]) -> list[tuple[BasicBlock, BasicBlock]]:
        """
        `(block, target)` for every block outside the chain that ends in `rE[slot] = K; jmp <chain head>` with a
        constant `K` the chain maps to a block: a `catch` that resumes at a state by re-entering the dispatch
        (98/12918: state 1 resumes at the clause, 3 runs the rethrow arm). Such a jump is a jump to `target`
        itself; the chain is not needed for it.

        The store has to be the last write to the slot in its block, `K` has to be a register loaded once with a
        constant (the compiler keeps the small integers in registers for the whole body). A block that does not
        fit is left alone: the chain then stays reachable through it and the pass declines as before.
        """
        prelude = self._read_prelude()
        dispatch_blocks = self.dispatch.dispatch_blocks

        if prelude is None or not dispatch_blocks:
            return []

        env_reg = prelude[1]
        head = min(dispatch_blocks, key=lambda b: b.address)
        inside = {b.id for b in dispatch_blocks}
        constants: dict[int, list[int | None]] = {}

        for block in self.cfg.blocks:
            for instruction in block.instructions:
                if instruction.handler in _LOAD_CONST_HANDLERS and instruction.dest_reg is not None:
                    operands = _operands(instruction)
                    constants.setdefault(instruction.dest_reg, []).append(
                        operands[1] if len(operands) >= 2 and isinstance(operands[1], int) else None
                    )
                elif instruction.dest_reg is not None:
                    constants.setdefault(instruction.dest_reg, []).append(None)

        found = []

        for block in self.cfg.blocks:
            if block.id in inside or not isinstance(block.terminator, TerminatorJump):
                continue
            if block.terminator.target != head.address or head not in block.successors:
                continue

            state = None

            for instruction in block.instructions:
                operands = _operands(instruction)

                if (
                        instruction.handler in _STORE_ENV_HANDLERS
                        and len(operands) >= 3
                        and operands[0] == env_reg
                        and operands[1] == self.dispatch.resume_slot
                ):
                    values = constants.get(operands[2], [])
                    state = values[0] if len(values) == 1 else None

            target_address = self.dispatch.dispatch_targets.get(state) if state is not None else None
            target = by_address.get(target_address) if target_address is not None else None

            if target is not None and self._closure(target):
                found.append((block, target))

        return found

    def _thread_reentry(self, block: BasicBlock, target: BasicBlock) -> None:
        """
        Make the re-entering block jump to its OWN copy of `target`'s code. The target lies in the protected
        range of the `try` whose `catch` this block belongs to; an edge from the `catch` into that range would
        put the handler in front of the try in the block order and no `try` could be built. The copy is the
        closure of `target` (small, ends in `throw`/`return`; see `_closure`).
        """
        blocks = self.cfg.blocks
        closure = self._closure(target)
        assert closure, "re-entry target's exit closure was validated by `_reentry_jumps`"
        first_id = max(b.id for b in blocks) + 1
        base = max(b.address for b in blocks) + 1
        clones = {b: BasicBlock(first_id + n, base + n) for n, b in enumerate(closure)}
        mapping = {b.address: clones[b].address for b in closure}

        for original in closure:
            clone = clones[original]
            terminator = original.terminator

            if isinstance(terminator, (TerminatorJump, TerminatorConditionalBranch)):
                terminator = dataclasses.replace(terminator, target=mapping.get(terminator.target, terminator.target))

            for instruction in original.instructions:
                clone.instructions.append(clone_instruction(instruction, terminator=terminator))

            clone.terminator = terminator
            clone.successors = [clones.get(s, s) for s in original.successors]

            for successor in clone.successors:
                successor.predecessors.append(clone)

        entry = clones[target]
        retargeted = TerminatorJump(target=entry.address)

        for instruction in block.instructions:
            if instruction.terminator is not None:
                instruction.terminator = retargeted

        block.terminator = retargeted

        for successor in list(block.successors):
            block.successors.remove(successor)
            if block in successor.predecessors:
                successor.predecessors.remove(block)

        block.successors.append(entry)
        entry.predecessors.append(block)

        position = blocks.index(block) + 1
        blocks[position:position] = [clones[b] for b in closure]

    def _closure(self, target: BasicBlock) -> list[BasicBlock]:
        """The blocks `target` runs through, in layout order; `[]` when they are not a small, self-contained
        exit (an acyclic run that ends in `throw`/`return` and in which every conditional's fall-through is the
        next block of the run)."""
        seen: dict[int, BasicBlock] = {}
        stack = [target]

        while stack:
            block = stack.pop()

            if block.id in seen:
                continue
            seen[block.id] = block
            stack.extend(block.successors)

            if len(seen) > _MAX_REENTRY_BLOCKS:
                return []

        order = {b.id: n for n, b in enumerate(self.cfg.blocks)}
        run = sorted(seen.values(), key=lambda b: order[b.id])

        for n, block in enumerate(run):
            for successor in block.successors:
                if order[successor.id] <= order[block.id]:
                    return []
            if isinstance(block.terminator, TerminatorConditionalBranch):
                fall = run[n + 1] if n + 1 < len(run) else None
                if fall is None or fall not in block.successors or order[fall.id] != order[block.id] + 1:
                    return []
            elif block.terminator is None and block.successors:
                if n + 1 >= len(run) or run[n + 1] is not block.successors[0] or order[run[n + 1].id] != order[
                    block.id] + 1:
                    return []

        return run

    # ------------------------------------------------------------------
    # Per-site folding
    # ------------------------------------------------------------------

    def _fold_site(self, site: SuspendSite, continuation: BasicBlock) -> tuple[int, OpcodeResult] | None:
        """
        Parse (without mutating) what `site.block` would become.

        Returns the single OpcodeResult the block's tail collapses into,
        or None if the tail doesn't match a recognized shape - in which
        case the caller bails on the *entire* dispatch, per this class's
        all-or-nothing contract.
        """
        block = site.block
        extracted = self._extract_yield_value(block, site.result_index)

        if extracted is None:
            logger.debug(
                "Generator dispatch: could not find the yielded value at block %d (0x%x); "
                "leaving the raw form in place.",
                block.id, block.address,
            )
            return None

        value_expression, cut_index, source_entry, tail_start = extracted
        tail = block.instructions[tail_start:]

        # The resume point's number is a constant load that may sit *after* the value's computation
        # (98/9673 `createKeyIterator`: `r7 = env[1][1]; r5 = 1; env[2] = r5`). It is protocol machinery too.
        if any(
                instruction.handler not in _TAIL_HANDLERS and instruction.handler not in _CONSTANT_LOADS
                for instruction in tail
        ):
            logger.debug(
                "Generator dispatch: unrecognized instruction between the yielded value and "
                "the suspend at block %d (0x%x); leaving the raw form in place.",
                block.id, block.address,
            )
            return None

        if self._reads_resumed_value(continuation):
            # `x = yield ...;` - the resumed value is read back. Real in
            # our fixtures only via LoadParam of the "sent value" formal
            # at the very top of a resume target, and never exercised by
            # any of them - see the module docstring's async/generator
            # note for why binding it correctly needs more than a single
            # register rename. Bailing here is deliberately the same
            # "don't guess a used value away" stance
            # GeneratorStateMachineRegionPass takes on hbc96's equivalent
            # case.
            logger.debug(
                "Generator dispatch: resume point %d's continuation appears to read the "
                "resumed value, which this pass does not yet bind; leaving the raw form in place.",
                site.resume_point,
            )
            return None

        expression = (
            AwaitExpression(argument=value_expression)
            if self.is_async
            else YieldExpression(argument=value_expression)
        )

        return cut_index, OpcodeResult(source_entry, value=expression, dest_reg=None)

    @staticmethod
    def _extract_yield_value(
            block: BasicBlock,
            result_index: int,
    ) -> Any:
        """
        What the source actually yielded/awaited, and where to cut.

        Returns `(value_expression, cut_index, source_entry, tail_start)`,
        or None if neither recognized shape matches. `cut_index` is where
        the fold replaces `block.instructions[cut_index:]` with the
        single new suspend instruction - `_apply_fold` keeps everything
        before it untouched, which is what preserves any real code that
        happens to run earlier in the same block. `tail_start` is where
        the *validation* in `_fold_site` begins - not always the same
        index as `cut_index`, see below.

        Two shapes, both produced by the same `NewObjectWithBuffer` +
        (optional `PutOwnBySlotIdx`) + `Ret` pattern, differing only in
        whether the yielded value was a compile-time constant:

          - Dynamic (`yield i * i`): the object template has a `None`
            placeholder for `value`, and a following `PutOwnBySlotIdx`
            fills it from a register. The instruction defining that
            register - found by walking backward from the object
            construction - is both the value and the cut point. It is
            real, already-verified computation, not leftover machinery -
            `tail_start` is one past it, so `_fold_site` doesn't turn
            around and reject its own extracted value for not being a
            recognized *tail* shape.

          - Constant (`yield 1`): Hermes folds the literal directly into
            the object template at compile time, and there is no
            `PutOwnBySlotIdx` at all - nothing to walk back to, so the
            whole protocol tail starting at the resume-point store cuts
            away as one piece. `site.store_index` (passed in as
            `result_index`'s sibling on `SuspendSite`) is exactly that
            boundary, but this method only sees the block, so it locates
            the same boundary independently: the object construction
            itself. Here `tail_start` equals `cut_index` - the object
            construction is genuine tail machinery, not an extracted
            value, so it stays subject to validation.
        """
        obj_instruction = block.instructions[result_index]
        literal = getattr(obj_instruction.entry, "object_literal", None)
        baked_value = literal.get("value") if isinstance(literal, dict) else None

        if baked_value is not None:
            return _literal_expression(baked_value), result_index, obj_instruction.entry, result_index

        if result_index + 1 >= len(block.instructions):
            return None

        put = block.instructions[result_index + 1]

        if put.handler != "PutOwnBySlotIdx":
            return None

        slot_args = re.findall(r"Reg8:\s*(-?\d+)", getattr(put.entry, "args", "") or "")

        if len(slot_args) < 2:
            return None

        value_reg = int(slot_args[1])

        for index in range(result_index - 1, -1, -1):
            if block.instructions[index].dest_reg == value_reg:
                instruction = block.instructions[index]
                end = index + 1

                # `yield [k, v]` (98/9674): the array is created and then filled by element stores that name its
                # register first, with the elements' own computations in between. All of it is part of the value
                # and stays in front of the suspend: the cut moves behind the last element store.
                for later in range(end, result_index):
                    if block.instructions[later].handler in _FILL_HANDLERS and (
                            (_operands(block.instructions[later]) or [-1])[0] == value_reg
                    ):
                        end = later + 1

                if end > index + 1:
                    return Identifier(name=f"r{value_reg}"), end, instruction.entry, end

                return instruction.value, index, instruction.entry, index + 1

        # The value was computed in an earlier block (98/14158 `loadIcon`: `x instanceof Promise` guards the
        # suspend, so `r7 = env[1]` sits before the guard). The block is nothing but the protocol: leading
        # constant loads (the resume point's number), the stores, the result object. The suspend takes the
        # register by name.
        lead = 0

        while lead < result_index and block.instructions[lead].handler in _CONSTANT_LOADS:
            lead += 1

        # No leading constant load is fine too (98/13533 `startAnimating`: the resume point's number was loaded
        # in the dispatch chain, `r5 = 1`, and the value joins two paths: `ref?.f()`): everything in front of the
        # result object then is validated as protocol by the caller, so anything else still declines.
        # The suspend takes the identity of the first instruction it replaces; a protocol store there would make
        # the protocol strip remove the suspend with it, so it borrows the result object's.
        first = block.instructions[0] if lead else block.instructions[result_index]

        return Identifier(name=f"r{value_reg}"), 0, first.entry, lead

    @staticmethod
    def _reads_resumed_value(continuation: BasicBlock) -> bool:
        """
        Conservative check for `x = yield ...;` at a resume target.

        The resumed value arrives as the generator body's second
        parameter (see `_generator_dispatch._action_register`'s sibling
        note on the first), so its presence right at the top of the
        continuation is the signal this pass currently refuses to
        handle. Deliberately narrow (only this one block, only near the
        top) - see `_fold_site`'s docstring for why bailing here is the
        safe default rather than a real limitation.
        """
        return any(
            instruction.handler == "LoadParam"
            and re.search(r"UInt8:\s*2\b", getattr(instruction.entry, "args", "") or "")
            for instruction in continuation.instructions[:3]
        )

    def _apply_fold(
            self,
            site: SuspendSite,
            continuation: BasicBlock,
            cut_index: int,
            result: OpcodeResult,
    ) -> None:
        block = site.block

        block.instructions = block.instructions[:cut_index] + [result]
        block.terminator = TerminatorJump(target=continuation.address)

        for successor in list(block.successors):
            if successor in block.successors:
                block.successors.remove(successor)
            if block in successor.predecessors:
                successor.predecessors.remove(block)

        block.successors.append(continuation)
        if block not in continuation.predecessors:
            continuation.predecessors.append(block)

    # ------------------------------------------------------------------
    # Machinery removal
    # ------------------------------------------------------------------

    def _prune_unreachable(self, entry_block: BasicBlock) -> None:
        """
        Keep only what's reachable from `entry_block`, plus anything
        reachable from there via a surviving exception handler.

        Forward-enumerating every kind of block the dispatch machine
        contains - the resume-point comparison chain, each arm's
        `.throw()`/`.return()` preamble, *and* their landing pads, *and*
        the reentrancy/exhausted guards ahead of all of it, which turned
        out to have their own nested action-dispatch - doesn't generalize:
        each new shape found by reading actual output was one this
        decompiler hadn't been told about yet. Reachability sidesteps the
        enumeration problem entirely: once every suspend site's `Ret` is
        rewired to jump straight to its resume block (see `_apply_fold`),
        anything the dispatch machine used to route through and that nothing
        else refers to is - by construction - no longer reachable, whatever
        shape it happens to have.

        The fixed point over exception handlers matters for the same
        reason `_prune_exception_handlers` exists: a `try_blocks` entry
        that survives (still has at least one reachable block after this
        prune) keeps its handler reachable too, and that handler's own
        body can reach blocks nothing else does.
        """
        self.cfg.entry = entry_block

        handlers = self.cfg.exception_handlers
        reachable: set[int] = set()
        frontier = [entry_block]

        while frontier:
            new_frontier: list[BasicBlock] = []

            for block in frontier:
                if block.id in reachable:
                    continue
                reachable.add(block.id)
                new_frontier.extend(block.successors)

            for handler in handlers:
                handler_block = handler["handler_block"]

                if handler_block.id in reachable:
                    continue

                if any(b.id in reachable for b in handler["try_blocks"]):
                    new_frontier.append(handler_block)

            frontier = new_frontier

        self.cfg.blocks = [block for block in self.cfg.blocks if block.id in reachable]

        for block in self.cfg.blocks:
            block.predecessors = [p for p in block.predecessors if p.id in reachable]
            block.successors = [s for s in block.successors if s.id in reachable]

        self._prune_exception_handlers(reachable)

    def _prune_exception_handlers(self, reachable: set[int]) -> None:
        """
        Drop pruned blocks from every `try_blocks` list.

        `cfg.exception_handlers` is captured once at CFG-construction time
        (see `CFGBuilder._resolve_exception_handlers`) as literal
        `BasicBlock` references, independent of `cfg.blocks` - pruning a
        block from the latter does nothing to the former on its own.
        """
        surviving: list[dict] = []

        for handler in self.cfg.exception_handlers:
            try_blocks = [block for block in handler["try_blocks"] if block.id in reachable]

            if not try_blocks or handler["handler_block"].id not in reachable:
                continue

            surviving.append({**handler, "try_blocks": try_blocks})

        self.cfg.exception_handlers = surviving
