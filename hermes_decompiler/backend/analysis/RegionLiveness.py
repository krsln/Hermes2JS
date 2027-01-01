from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import (
    IfRegion,
    LoopRegion,
    SequenceRegion,
    SwitchRegion,
    TryRegion,
)
from hermes_decompiler.backend.regions.LoopKind import LoopKind
from hermes_decompiler.ir.expressions import AssignmentExpression, Identifier
from hermes_decompiler.ir.statements.Jumps import BreakStatement, ContinueStatement

# Every register: what a jump the analysis cannot place (a `goto`, an unknown label) keeps alive.
_ALL = frozenset(range(8192))

# An inlined instruction gets a virtual register from here on (see `RegionLiveness.__init__`).
_PIN_BASE = 4096


def registers_in(node) -> frozenset[int]:
    """Registers named (`rN`) anywhere inside `node` (an expression, statement, terminator or a list of them)."""
    found: set[int] = set()
    stack = [node]

    while stack:
        n = stack.pop()

        if isinstance(n, Identifier):
            if n.name.startswith("r") and n.name[1:].isdigit():
                found.add(int(n.name[1:]))
        elif isinstance(n, (list, tuple)):
            stack.extend(n)
        elif hasattr(n, "__dataclass_fields__"):
            stack.extend(getattr(n, name, None) for name in n.__dataclass_fields__)

    return frozenset(found)


class RegionLiveness:
    """Backward liveness over the region tree, in the order the printer prints it.

    The CFG successor edges are not the flow the regions print (a loop body's closing block hangs off no successor,
    a tail copy has no edges at all, F-31/F-140), so liveness over them cannot say whether a copy is read later. This
    walks the tree itself: a sequence runs its children in order, an `if` joins its arms, a loop closes over its
    body until nothing changes, a `switch` dispatches to its cases and falls through where `falls_through` says, a
    `try` keeps what its handlers read alive at every point of its body. `break`/`continue` go to the loop or
    `switch` they name; anything the analysis cannot place (a label that no region carries) keeps every register
    alive, so an error only ever makes it keep a copy.

    `printed=True` answers what the printed function reads, without the pins of inlined instructions: a `for`
    header's initializer then ends the life of its register going into the loop, and `live_after_loop(loop)` is
    what is read once the loop is left.

    `live_after(block, index)` is the set of registers read at or after the instruction following
    `block.instructions[index]` along some path; an instruction of a block the tree does not print is not covered
    (`covers(block)` is False) and the caller must stay conservative about it.
    """

    def __init__(self, root, printed: bool = False) -> None:
        self._printed = printed
        self._after_loop: dict[int, frozenset[int]] = {}
        self._after: dict[tuple[int, int], frozenset[int]] = {}
        self._after_instr: dict[int, frozenset[int]] = {}
        self._at_end: dict[int, frozenset[int]] = {}
        self._seen: set[int] = set()
        # innermost last: (region, label, live at `break`, live at `continue`)
        self._jumps: list[tuple[object, str | None, frozenset[int], frozenset[int]]] = []
        # An instruction whose value was inlined into a reader (`definition_used` is True: its own statement is not
        # printed) reads where that reader is, not where the tree puts the instruction: its registers are live from the
        # instruction to the end of the function (96/10399: `r7 = r6.id` is read by the call that closes the loop
        # body, after `r6` was written again). The pin is a virtual register per instruction: live from the end of the
        # function back to the instruction, where it is killed, so a store BEFORE the instruction is not kept alive by
        # a reader of another part of the function (96/1595: the reads of `r5` further down).
        self._pins: dict[int, int] = {}
        self._pin_regs: dict[int, frozenset[int]] = {}
        if not printed:
            _collect_pins(root, self._pins, self._pin_regs)
        # What a `try` handler reads: live at every point of the body.
        self._extra: frozenset[int] = frozenset()
        self._record = True
        self._entry = self._expand(self._node(root, frozenset(self._pin_regs)))

    @property
    def live_in_at_entry(self) -> frozenset[int]:
        return self._entry

    def _expand(self, live: frozenset[int]) -> frozenset[int]:
        """`live` with the registers each live pin stands for."""
        if not self._pin_regs:
            return live

        pinned: set[int] = set()

        for reg in live:
            if reg >= _PIN_BASE:
                pinned |= self._pin_regs.get(reg, frozenset())

        return live | pinned if pinned else live

    def live_after_loop(self, loop: LoopRegion) -> frozenset[int] | None:
        """The registers read once `loop` is left; None when the walk never reached it."""
        return self._after_loop.get(id(loop))

    def covers(self, block: BasicBlock) -> bool:
        return id(block) in self._seen

    def live_after(self, block: BasicBlock, index: int) -> frozenset[int]:
        return self._after[(id(block), index)]

    def live_after_instruction(self, instr) -> frozenset[int] | None:
        """Like `live_after`, keyed by the instruction itself (stays valid when others are removed); None when the
        tree does not print the instruction's block."""
        return self._after_instr.get(id(instr))

    def live_at_end(self, block: BasicBlock) -> frozenset[int]:
        return self._at_end[id(block)]

    # ------------------------------------------------------------------
    # tree walk
    # ------------------------------------------------------------------

    def _node(self, node, out: frozenset[int]) -> frozenset[int]:
        if isinstance(node, BasicBlock):
            return self._block(node, out)

        if isinstance(node, SequenceRegion):
            live = out

            for child in reversed(node.children):
                live = self._node(child, live)

            return live

        if isinstance(node, IfRegion):
            then_in = self._node(node.then_body, out)
            else_in = out if node.else_body is None else self._node(node.else_body, out)

            return registers_in(node.condition) | then_in | else_in | self._extra

        if isinstance(node, LoopRegion):
            return self._loop(node, out)

        if isinstance(node, SwitchRegion):
            return self._switch(node, out)

        if isinstance(node, TryRegion):
            return self._try(node, out)

        # An unknown region kind: keep everything its parts read alive and stay conservative around it.
        return _ALL

    def _block(self, block: BasicBlock, out: frozenset[int]) -> frozenset[int]:
        if self._record:
            self._seen.add(id(block))
            self._at_end[id(block)] = self._expand(out | self._extra)

        live = out | registers_in(block.terminator)

        for index in range(len(block.instructions) - 1, -1, -1):
            instr = block.instructions[index]

            if self._record:
                self._after[(id(block), index)] = self._expand(live | self._extra)
                self._after_instr[id(instr)] = self._expand(live | self._extra)

            statement = instr.statement

            if isinstance(statement, (BreakStatement, ContinueStatement)):
                live = self._jump_target(statement)
            elif _is_exit(instr):
                live = registers_in(instr.value) | registers_in(statement) | registers_in(instr.terminator)
            else:
                # An inlined instruction (`definition_used`) prints no write: a later read of its register still
                # reaches the printed store before it (98/3553: `r4 = "@"`, then `r4 = r5.host` folded into the
                # reader's own copy).
                if instr.dest_reg is not None and not instr.definition_used:
                    live = live - {instr.dest_reg}

                if id(instr) in self._pins:
                    live = live - {self._pins[id(instr)]}

                live = live | registers_in(instr.value) | registers_in(statement) | registers_in(instr.terminator)

            live = live | self._extra

        return live

    def _jump_target(self, statement) -> frozenset[int]:
        label = None if statement.label is None else statement.label.name
        is_break = isinstance(statement, BreakStatement)

        for region, name, at_break, at_continue in reversed(self._jumps):
            if label is None:
                if is_break or isinstance(region, LoopRegion):
                    return at_break if is_break else at_continue
            elif name == label:
                return at_break if is_break else at_continue

        return _ALL

    # ------------------------------------------------------------------
    # regions
    # ------------------------------------------------------------------

    def _loop(self, loop: LoopRegion, out: frozenset[int]) -> frozenset[int]:
        condition = registers_in(loop.condition)
        update = registers_in(loop.update) | registers_in(loop.update_block.instructions if loop.update_block else None)
        binding = registers_in(loop.loop_binding)
        iterable = registers_in(loop.iterable)
        initializer = registers_in(loop.initializer)
        assigned: frozenset[int] = frozenset()

        if self._printed:
            if self._record:
                self._after_loop[id(loop)] = self._expand(out | self._extra)

            header = loop.initializer

            if isinstance(header, AssignmentExpression):
                initializer = registers_in(header.right)
                assigned = registers_in(header.left)
        top_tested = loop.loop_kind is not LoopKind.DO_WHILE
        has_exit_test = loop.condition is not None or loop.loop_kind in (LoopKind.FOR_IN, LoopKind.FOR_OF)
        label = None if loop.label is None else str(loop.label)

        head: frozenset[int] = frozenset()

        while True:
            exit_live = out if has_exit_test else frozenset()
            # live where the body ends: a top-tested loop runs its update and then the test again; a do-while tests
            at_continue = update | head if top_tested else condition | head | exit_live
            after_body = at_continue

            self._jumps.append((loop, label, out, at_continue))
            saved = self._record
            self._record = False
            body_in = self._node(loop.body, after_body)
            self._record = saved
            self._jumps.pop()

            if top_tested:
                new_head = condition | (exit_live if has_exit_test else frozenset()) | (body_in - binding) | self._extra
            else:
                new_head = body_in

            if new_head == head:
                break

            head = new_head

        # a recording pass with the settled sets
        self._jumps.append((loop, label, out, at_continue))
        self._node(loop.body, after_body)
        self._jumps.pop()

        return (head - assigned) | iterable | initializer

    def _switch(self, switch: SwitchRegion, out: frozenset[int]) -> frozenset[int]:
        self._jumps.append((switch, None, out, _ALL))
        entry = registers_in(switch.discriminant)
        next_in = out

        default_in = out

        if switch.default_body is not None:
            default_in = self._node(switch.default_body, out)

        entry |= default_in
        next_in = default_in

        for case in reversed(switch.cases):
            case_out = next_in if case.falls_through else out
            case_in = self._node(case.body, case_out)
            entry |= case_in | registers_in(case.tests)
            next_in = case_in

        self._jumps.pop()

        return entry | self._extra

    def _try(self, region: TryRegion, out: frozenset[int]) -> frozenset[int]:
        finally_in: frozenset[int] = frozenset()
        after = out

        if region.finally_ is not None:
            finally_in = self._node(region.finally_.body, out)
            after = finally_in

        catch_in: frozenset[int] = frozenset()

        if region.catch is not None:
            catch_in = self._node(region.catch.body, after) - registers_in(getattr(region.catch, "binding", None))

        saved = self._extra
        self._extra = saved | catch_in | finally_in
        body_in = self._node(region.try_body, after)
        self._extra = saved

        return body_in | catch_in | finally_in | saved


def _is_exit(instr) -> bool:
    terminator = instr.terminator
    name = type(terminator).__name__

    return name in ("TerminatorReturn", "TerminatorThrow") or type(instr.statement).__name__ in (
        "ReturnStatement",
        "ThrowStatement",
    )



def _collect_pins(root, pins: dict[int, int], regs: dict[int, frozenset[int]]) -> None:
    """One virtual register per inlined instruction (`pins`: id(instr) -> virtual register, `regs`: virtual register -> what
    the instruction reads)."""
    stack = [root]

    while stack:
        node = stack.pop()

        if node is None:
            continue

        if isinstance(node, BasicBlock):
            for instr in node.instructions:
                if instr.definition_used and instr.statement is None:
                    virtual = _PIN_BASE + len(pins)
                    pins[id(instr)] = virtual
                    regs[virtual] = registers_in(instr.value) | registers_in(instr.terminator)

            continue

        if isinstance(node, SequenceRegion):
            stack.extend(node.children)
        elif isinstance(node, IfRegion):
            stack.extend((node.then_body, node.else_body))
        elif isinstance(node, LoopRegion):
            stack.append(node.body)
        elif isinstance(node, SwitchRegion):
            stack.extend(case.body for case in node.cases)
            stack.append(node.default_body)
        elif isinstance(node, TryRegion):
            stack.append(node.try_body)
            stack.extend(part.body for part in (node.catch, node.finally_) if part is not None)

