from __future__ import annotations

from typing import Any

import re

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import RegionVisitor, IfRegion, SequenceRegion
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.expressions import AwaitExpression, Identifier, UnaryExpression, YieldExpression
from hermes_decompiler.ir.expressions.Operations import UnaryOperator
from hermes_decompiler.backend.transforms.shared._repoint import repoint_references
from ._base import RegionPass

logger = get_logger(__name__)

_RETURN_PROTOCOL_HANDLERS = frozenset({"IteratorClose", "CompleteGenerator", "Ret"})
_RESUME_FLAG_NAME = "__resumeIsReturn"
_SAVE_GENERATOR_HANDLERS = ("SaveGenerator", "SaveGeneratorLong")
_RESUME_GENERATOR_HANDLER = "ResumeGenerator"


class GeneratorStateMachineRegionPass(RegionPass, RegionVisitor):
    """
    Collapse Hermes's generator suspend/resume state machine into
    plain `yield <value>;` statements.

    A generator body's *own* bytecode never contains a `yield`
    keyword's worth of structure directly - Hermes lowers every
    suspend point into four raw opcodes plus a protocol-boilerplate
    branch:

        rX = value            # LoadConst.../etc
        SaveGenerator -> R    # record the resume address, fall through
        Ret rX                 # suspend, handing `value` to the caller
    R:  ResumeGenerator rY, rZ  # rY = value passed to .next()/.throw()/
                                 #      .return(); rZ = true iff .return()
        if (rZ) {
            return rY;         # early-exit: caller called .return()
                                # before ever asking to resume normally
        } else {
            ...rest of the function's real code...
        }

    (see StartGenerator.py/ResumeGenerator.py/SaveGenerator.py/
    CompleteGenerator.py's own docstrings for the individual opcodes'
    semantics). By the time this pass runs, IfStructurer has already
    turned the `if (rZ)` branch into a clean IfRegion, so what's left
    to recognize is a fixed four-part sequence anchored on that
    IfRegion: an optional `[[value =] SaveGenerator]` block, an
    optional orphaned `[Ret rX]` block (a real artifact of Hermes's
    own bytecode layout - `Ret rX` sits at the address immediately
    after `SaveGenerator` textually, but SaveGenerator's own jump edge
    always skips straight to the resume address, so this block is
    simply never reached at runtime; whether it survives as a visible
    sibling block depends on which structurer produced this specific
    SequenceRegion, so both its presence and its absence are treated
    as normal here - see `_try_fold_at`), the `ResumeGenerator` block
    itself, and the `if (__resumeIsReturn)` IfRegion.

    Folded into:

        yield value;
        ...rest of the function's real code...

    The very first suspend point - right after `StartGenerator`, before
    any `yield` has actually run - has no preceding `SaveGenerator`/
    `Ret` pair at all (there's nothing to yield yet; it's just "wait to
    be told to start"), so it folds to no statement at all, not `yield
    undefined;`.

    Scope, deliberately narrow (bail out - leave the raw form in place -
    rather than guess) whenever the shape doesn't match exactly:

    - The resumed value (`rY` above) is bound (`rY = yield value;`)
      when something downstream reads it, and dropped (`yield value;`)
      otherwise. The one case still left unhandled: the very first
      resume, right after `StartGenerator`, has no preceding
      `SaveGenerator`/yield of its own to attach a binding to - if its
      resumed value turns out to be read (unusual: it's whatever a
      caller's very first `.next(v)` sent, before the generator body
      has run at all), this pass leaves that occurrence alone.
    - `yield*` (delegating yield) uses different opcodes entirely and
      isn't recognized here.
    - This pass only removes the *generic* suspend/resume machinery.
      It has no opinion on whether the enclosing function is really a
      sync generator (`function*`) or an `async function` compiled
      through the exact same machinery (see SignatureStage.is_generator's
      own note on why that distinction can't be made from this
      function's bytecode alone) - either way, the fold is structurally
      the same. What *does* differ per suspend point is decided right
      here, using the same "Call directly before a suspend point"
      signal this file's own sibling,
      `OpcodeDispatcher._handle_generator_await`, already used to wrap
      that Call's value in an `AwaitExpression`: if the value being
      folded is already such an `AwaitExpression` (a real await, not
      the unconditional `AwaitExpression(YieldExpression())` placeholder
      every *resume* produces - see ResumeGenerator.py), it's used
      as-is rather than wrapped in another `YieldExpression` - printing
      "yield await X" for what is, at the source level, only ever
      "await X" would show a keyword that was never actually written.
      Every other suspend point (no preceding Call, or a bare value)
      folds to a genuine `YieldExpression` as before.
      CodeGenerationStage._function_prefix reuses this same per-suspend
      signal once more, to decide whether the *function* itself prints
      with a `*` at all.
    """

    def run(self) -> None:
        self._clear_unreachable_save_returns()
        self.visit(self.graph.root)

    def _clear_unreachable_save_returns(self) -> None:
        """Empties the `Ret` Hermes lays out right behind every `SaveGenerator`.

        The save jumps straight to its resume address, so that `Ret` has no way in. The
        structurer does not always keep it next to its save: in 96/720 (a `yield` in a
        `do { } while`) it ends up behind the whole loop and printed `return r2;` there,
        a statement nothing runs and whose register nothing defines. A block with no
        predecessor that is just a `Ret`, in address order right after a block ending in
        a save, is that landing pad.
        """
        # The register that `Ret` returned is what the suspend point yields (by the
        # save instruction's identity), read before the `Ret` is emptied.
        self._yielded_reg: dict[int, int] = {}

        blocks = sorted(self.cfg.blocks, key=lambda block: block.address)

        for block, following in zip(blocks, blocks[1:]):
            if (
                    block.instructions
                    and block.instructions[-1].handler in _SAVE_GENERATOR_HANDLERS
                    and not following.predecessors
                    and [instruction.handler for instruction in following.instructions] == ["Ret"]
            ):
                returned = getattr(following.instructions[0].terminator, "value", None)
                named = re.fullmatch(r"r(\d+)", returned.name) if isinstance(returned, Identifier) else None

                if named is not None:
                    self._yielded_reg[id(block.instructions[-1])] = int(named.group(1))

                following.instructions = []

    # ------------------------------------------------------------------
    # Traversal
    # ------------------------------------------------------------------

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in node.children:
            self.visit(child)

        self._fold_sequence(node)

    def _fold_sequence(self, region: SequenceRegion) -> None:
        # StartGenerator/CompleteGenerator are pure protocol markers
        # with no JS-observable effect of their own (see their own
        # handler docstrings). Stripping them first means the entry
        # suspend point (StartGenerator + the first ResumeGenerator
        # pair) and every early-return landing pad (CompleteGenerator
        # + Ret) reduce to the exact same shapes the matching below
        # already has to handle anyway.
        for child in region.children:
            if isinstance(child, BasicBlock) and child.instructions:
                child.instructions = [
                    instruction
                    for instruction in child.instructions
                    if instruction.handler not in ("StartGenerator", "CompleteGenerator")
                ]

        region.children = [
            child
            for child in region.children
            if not (isinstance(child, BasicBlock) and not child.instructions)
        ]

        for child in region.children:
            self._normalize_guard(child)

        index = 0

        while index < len(region.children):
            if self._try_fold_at(region, index):
                # Folding spliced the next suspend point's own blocks
                # in at this same position - re-check here rather than
                # advancing past it.
                continue

            index += 1

    def _normalize_guard(self, node) -> None:
        """`if (!__resumeIsReturn) { body } else { landing pad }` is the guard with its arms the other way round
        (96/14945: the structurer made the larger arm the `then`, behind a long jump): swap them when the pad
        then fits the guard, so the fold below sees the one shape it knows."""
        if not isinstance(node, IfRegion) or node.else_body is None:
            return

        condition = node.condition

        if not (
                isinstance(condition, UnaryExpression)
                and condition.operator == UnaryOperator.LOGICAL_NOT
                and isinstance(condition.operand, Identifier)
                and condition.operand.name == _RESUME_FLAG_NAME
        ):
            return

        node.condition, node.then_body, node.else_body = condition.operand, node.else_body, node.then_body

        if not self._is_resume_guard(node, True):
            node.condition, node.then_body, node.else_body = condition, node.else_body, node.then_body

    # ------------------------------------------------------------------
    # Main pattern
    # ------------------------------------------------------------------

    def _rewrite_yield_block(
            self, yield_block, resumed_reg, bind_reg, resumed_is_used, keep_guard, if_region, trailing_siblings,
            value_copies, other_tail,
    ) -> bool:
        """Turns the block that ends in the state save into `rX = yield value;` (or the `await` it already is).

        False, with the block untouched, when the save has no value of its own to yield."""
        if not (

            len(yield_block.instructions) >= 2
            # The save alone: the value it yields was computed in the block before it
            # (96/3625, `IteratorNext r4` then the save and `Ret r4`). Not when that value is an
            # `await` of an async function (96/8157: the call was printed as `await`, the save is its
            # own suspend, there is no `yield` to print).
            or self._is_a_plain_yield_of(self._yielded_reg.get(id(yield_block.instructions[-1])))
        ):
            return False

        save_instruction = yield_block.instructions[-1]
        before_save = yield_block.instructions[:-1]

        # The yielded value is what the `Ret` behind the save returns: the LAST
        # write of that register in this block, not necessarily the instruction
        # right before the save (96/718: `r1 = param1[r3]; Mov r2, r3; Save; Ret r1`,
        # the `Mov` keeps the loop counter for the code after the resume).
        yielded_reg = self._yielded_reg.get(id(save_instruction))
        value_instruction = before_save[-1] if before_save else None

        if yielded_reg is not None:
            value_instruction = next(
                (i for i in reversed(before_save) if i.dest_reg == yielded_reg), None
            )

        value = value_instruction.value if value_instruction is not None else Identifier(name=f"r{yielded_reg}")
        is_real_await = isinstance(value, AwaitExpression) and not isinstance(value.argument, YieldExpression)

        fold_value_instruction = value_instruction is not None

        if value_instruction is not None and not is_real_await and yielded_reg is not None:
            after = before_save[before_save.index(value_instruction) + 1:]

            # The value moves to the yield, behind whatever the block runs between
            # the two: only pure copies, none writing a register the value reads.
            sinks = all(
                i.handler == "Mov" and not self._expression_references(value, f"r{i.dest_reg}")
                for i in after
            )

            # Its register read by the code behind the guard (96/720: `Mov r2, r3;
            # Save; Ret r2`, then `r3 = r2 + 1`) must stay defined. The resume
            # overwrites its own register, nothing reads the old value there.
            read_behind = yielded_reg not in (resumed_reg, bind_reg) and (
                    keep_guard or (
                            if_region.else_body is not None
                            and self._register_is_referenced(if_region.else_body, yielded_reg)
                    )
                    or self._children_reference(trailing_siblings, yielded_reg)
                    or any(
                self._expression_references(i.value, f"r{yielded_reg}")
                for i in value_copies + other_tail
            )
            )

            if not sinks or read_behind:
                # Keep the instruction as the statement it was and yield its register.
                fold_value_instruction = False
                value = Identifier(name=f"r{yielded_reg}")

        if fold_value_instruction:
            # The value feeding the yield becomes part of the yield
            # statement itself now - it must not also print as its
            # own separate `rX = ...;` line.
            assert value_instruction is not None
            value_instruction.definition_used = True

        if isinstance(value, AwaitExpression) and not isinstance(value.argument, YieldExpression):
            # A real, Call-derived await (see the class docstring
            # above and OpcodeDispatcher._handle_generator_await) -
            # this suspend point is the await-desugaring's own
            # internal suspend, not a source-level `yield`. Use it
            # as-is instead of wrapping it in another
            # YieldExpression, which would print "yield await X"
            # for something that was only ever written as "await X".
            folded_value: Any = value
        else:
            folded_value = YieldExpression(argument=value)

        yield_block.instructions = [
                                       i for i in before_save if
                                       not (fold_value_instruction and i is value_instruction)
                                   ] + [
                                       OpcodeResult(
                                           save_instruction.entry,
                                           value=folded_value,
                                           # Bind the resumed value to its own register only
                                           # when something downstream actually reads it -
                                           # otherwise a bare `yield value;` statement, same
                                           # as before.
                                           dest_reg=bind_reg if resumed_is_used else None,
                                       )
                                   ]
        yield_block.terminator = None

        return True

    def _try_fold_at(self, region: SequenceRegion, index: int) -> bool:
        yield_block, offset = self._leading_yield_block(region, index)

        resume_block = self._child_at(region, index + offset)

        pair_at = self._resume_pair_index(resume_block)

        if pair_at is None:
            return False

        if_region = self._child_at(region, index + offset + 1)

        keep_guard = False

        if not self._is_resume_guard(if_region, self._suspends_on_a_real_await(yield_block)):
            # `try { yield x } finally { cleanup }`: the return arm runs the cleanup's own copy before it
            # leaves, so it is code, not the protocol (96/8059). The yield still folds; the test stays.
            if yield_block is None or not self._is_a_resume_test(if_region):
                return False

            keep_guard = True

        resumed_reg = resume_block.instructions[pair_at].dest_reg
        resumed_placeholder = resume_block.instructions[pair_at].value

        # The guard's `then` arm is a lone terminal `Ret`, so everything that runs after
        # the guard is its other arm, wherever the structurer put it: in `else_body`, or
        # (no `else`) as the siblings behind the guard (96/720, a `yield` in the body of a
        # `do { } while`: the guard, then the loop's `i++`). The fold below keeps both;
        # what it has to know about them is which registers they READ, so a resumed
        # value or a yielded register read there is never left without a definition.
        trailing_siblings = region.children[index + offset + 2:]

        # resume_block is about to be dropped from the region tree
        # entirely (never appended to new_children below). That alone
        # isn't enough: the underlying CFG's real predecessor/successor
        # edges were built once, upfront, from the original bytecode,
        # and are NOT updated by any region-tree edit here. A later
        # pass that does reaching-definition analysis by walking those
        # real CFG predecessors (ReturnValueResolutionPass, most
        # notably) can still walk straight through this now-detached
        # block and find its stale ResumeGenerator-produced register
        # definitions, as if they were still live. Clearing its
        # instructions (nothing below needs them anymore - the
        # register we care about was already read into `resumed_reg`
        # above) makes such a walk pass straight through to whatever
        # real definition comes before it instead.
        #
        # Only the resume pair itself is protocol. The entry block also holds
        # the body's own setup in front of it (`r2 = createEnvironment()`,
        # the parameter loads): dropping those left every `r2[0] = …` after
        # the fold reading an environment nothing defined.
        #
        # The `Mov`s the compiler leaves between the pair and the guard's test
        # are protocol too, except for one kind (96/6777):
        #
        #     ResumeGenerator r1, r2; Mov r4, r2; Mov r2, r1; JmpFalse r4, ...
        #
        # `Mov r4, r2` copies the return flag the guard tests (its value is the
        # flag identifier: nothing prints it, the guard's own test already reads
        # `__resumeIsReturn`) and `Mov r2, r1` copies the RESUMED VALUE into the
        # register the rest of the function reads. The first is dropped with the
        # pair; the second is the binding the yield must keep.
        tail = resume_block.instructions[pair_at + 2:]
        resume_block.instructions = resume_block.instructions[:pair_at]

        value_copies = [instruction for instruction in tail if self._is_resume_value_copy(instruction)]
        other_tail = [
            instruction for instruction in tail
            if instruction not in value_copies and not self._is_resume_flag_copy(instruction)
        ]

        if all(instruction.handler == "LoadParam" for instruction in resume_block.instructions):
            # Parameters are read by name already; nothing to keep.
            resume_block.instructions = []

        resumed_is_read = self._resumed_value_is_read(
            if_region, keep_guard, trailing_siblings, resumed_reg, resumed_placeholder, other_tail,
        )

        # One copy of the resumed value and nothing else reading its own
        # register: the yield binds the copy's register directly
        # (`r2 = await call()`), the copy itself is gone. Otherwise the yield
        # binds the resumed register and every copy reads it by name.
        bind_reg = resumed_reg

        if len(value_copies) == 1 and not resumed_is_read and value_copies[0].dest_reg is not None:
            bind_reg = value_copies[0].dest_reg
            value_copies = []

        for instruction in value_copies:
            instruction.value = Identifier(name=f"r{resumed_reg}")

        resumed_is_used = resumed_is_read or bool(value_copies) or bind_reg != resumed_reg

        if resumed_is_used:
            self._repoint_resumed_placeholder(resumed_placeholder, bind_reg)

        if resumed_is_used and yield_block is None:
            # The entry-point resume (right after StartGenerator, with
            # no preceding SaveGenerator/yield of its own) has no
            # yield_block to attach a synthetic `rY = yield ...;`
            # assignment to. Not handled - bail out rather than
            # silently drop a value that's genuinely read.
            return False

        # Same real-CFG-predecessor concern as resume_block/dead_ret
        # above - the early-return landing pad is dropped entirely
        # (never appended to new_children), so clear it too.
        for child in ([] if keep_guard else if_region.then_body.children):
            if isinstance(child, BasicBlock):
                child.instructions = []

        self._rebuild_children(
            region, index, yield_block, resume_block, if_region, keep_guard, trailing_siblings,
            resumed_reg, bind_reg, resumed_is_used, value_copies, other_tail,
        )

        return True

    def _leading_yield_block(self, region: SequenceRegion, index: int) -> tuple[Any, int]:
        """The `SaveGenerator` block at `index` (None when the fold starts at a resume) and how many children
        it and its dead `Ret` take."""
        yield_block = None
        offset = 0

        candidate = self._child_at(region, index)

        if (
                isinstance(candidate, BasicBlock)
                and candidate.instructions
                and candidate.instructions[-1].handler in _SAVE_GENERATOR_HANDLERS
        ):
            yield_block = candidate
            offset = 1

            dead_ret = self._child_at(region, index + offset)

            if (
                    isinstance(dead_ret, BasicBlock)
                    and len(dead_ret.instructions) == 1
                    and dead_ret.instructions[0].handler == "Ret"
            ):
                offset += 1
                # Same real-CFG-predecessor concern as resume_block
                # below - this block is dropped from the tree, so clear
                # its instructions rather than leaving a stale `Ret`
                # for some later pass's own CFG walk to trip over.
                dead_ret.instructions = []

        return yield_block, offset

    def _resumed_value_is_read(self, if_region, keep_guard, trailing_siblings, resumed_reg, resumed_placeholder,
                               other_tail) -> bool:
        """True when anything after the resume reads the resumed value, by its register or as the placeholder."""

        # A None else_body means the resume-guard was the last thing in
        # its enclosing block (most commonly: a yield as the final
        # statement of a loop iteration) - there's nothing after it to
        # check (the trailing_siblings guard above confirms this
        # holds), which is fine; treat it the same as "not referenced".
        resumed_is_read = keep_guard or (
                                  if_region.else_body is not None
                                  and self._register_is_referenced(if_region.else_body, resumed_reg)
                          ) or self._children_reference(trailing_siblings, resumed_reg) or any(
            self._expression_references(instruction.value, f"r{resumed_reg}")
            for instruction in other_tail
        )

        # A consumer that inlined the placeholder before the fold (a single-use value, 96/6672
        # `this.localUri = <resumed>`) reads the resumed value without naming its register.
        resumed_is_read = resumed_is_read or (
                (
                        if_region.else_body is not None
                        and self._register_is_referenced(if_region.else_body, resumed_reg, resumed_placeholder)
                )
                or self._children_reference(trailing_siblings, resumed_reg, resumed_placeholder)
                or any(self._expression_references(i.value, resumed_placeholder) for i in other_tail)
        )

        return resumed_is_read

    def _repoint_resumed_placeholder(self, resumed_placeholder, bind_reg) -> None:
        """Readers of the resumed placeholder (`await yield`) read the register the yield binds."""

        # A reader that took the resumed register's definition before this fold (a single-use value
        # inlined into its consumer, 96/6672 `this.localUri = <resumed>`) holds the placeholder itself
        # (`await yield`, not valid JavaScript): it reads the register the yield binds now.
        repoint_references(
            self.cfg, self.graph.root, resumed_placeholder, Identifier(name=f"r{bind_reg}"),
            min_block_id=0, exclude=set(), structural=False,
        )
        # The same placeholder inside a COPY (an object literal built from it, 96/12207 `{ src: <resumed> }`).
        # Each resume point's placeholder carries its own address, so the match cannot reach the next one.
        repoint_references(
            self.cfg, self.graph.root, resumed_placeholder, Identifier(name=f"r{bind_reg}"),
            min_block_id=0, exclude=set(), structural=True,
        )

    def _rebuild_children(self, region, index, yield_block, resume_block, if_region, keep_guard, trailing_siblings,
                          resumed_reg, bind_reg, resumed_is_used, value_copies, other_tail) -> None:
        """Replaces the folded children of `region` with what stays: the yield, the resume block's rest and the arm."""

        new_children = list(region.children[:index])

        if yield_block is not None and self._rewrite_yield_block(
                yield_block, resumed_reg, bind_reg, resumed_is_used, keep_guard, if_region, trailing_siblings,
                value_copies, other_tail,
        ):
            new_children.append(yield_block)

        # What stays of the resume block, then the copies of the resumed value
        # and any other `Mov` that ran between the pair and the test.
        resume_block.instructions = resume_block.instructions + value_copies + other_tail

        if resume_block.instructions:
            new_children.append(resume_block)

        if keep_guard:
            new_children.append(if_region)
        elif if_region.else_body is not None:
            new_children.extend(if_region.else_body.children)

        new_children.extend(trailing_siblings)

        region.children = new_children

    @staticmethod
    def _child_at(region: SequenceRegion, index: int) -> Any:
        if 0 <= index < len(region.children):
            return region.children[index]
        return None

    @staticmethod
    def _resume_pair_index(block) -> int | None:
        """Index of the `ResumeGenerator` pair's first instruction when `block`
        ends with the pair, optionally followed by `Mov`s (the compiler copies
        the resumed value and the return flag to the registers the code behind
        the guard reads, 96/6777); `None` when it does not."""
        if not isinstance(block, BasicBlock) or block.terminator is not None:
            return None

        instructions = block.instructions
        end = len(instructions)

        while end > 0 and instructions[end - 1].handler == "Mov":
            end -= 1

        if end < 2:
            return None

        if (
                instructions[end - 1].handler != _RESUME_GENERATOR_HANDLER
                or instructions[end - 2].handler != _RESUME_GENERATOR_HANDLER
        ):
            return None

        return end - 2

    @staticmethod
    def _is_resume_flag_copy(instruction) -> bool:
        """`Mov rX, <return flag>`: the guard's own test already reads the flag."""
        value = instruction.value

        return (
                instruction.handler == "Mov"
                and isinstance(value, Identifier)
                and value.name == _RESUME_FLAG_NAME
        )

    @staticmethod
    def _is_resume_value_copy(instruction) -> bool:
        """`Mov rX, <resumed value>`: the value `ResumeGenerator` produced, copied to
        the register the code behind the guard reads. Its source printed as the resume
        placeholder (`await yield`), the same shape `ResumeGenerator` builds."""
        value = instruction.value

        return (
                instruction.handler == "Mov"
                and isinstance(value, AwaitExpression)
                and isinstance(value.argument, YieldExpression)
                and value.argument.argument is None
        )

    def _is_a_plain_yield_of(self, register: int | None) -> bool:
        """True when `register` is yielded in a function that awaits nothing (a plain generator).

        An async function or async generator suspends for its `await`s through the same save/resume pair, and
        telling a `yield` from an `await` there takes the function's kind, which this pass does not see
        (96/8157, 96/14940: `yield r5` for what is an `await`): those keep the old output.
        """
        if register is None:
            return False

        for block in self.cfg.blocks:
            for instruction in block.instructions or []:
                value = instruction.value

                if isinstance(value, AwaitExpression) and not isinstance(value.argument, YieldExpression):
                    return False

        return True

    def _suspends_on_a_real_await(self, yield_block) -> bool:
        """True when the save in `yield_block` suspends on a Call-derived `await`.

        Only a generator's `.return()` resumes with the return flag set; an `await`'s resume
        never does, so the guard's `then` arm is dead code even when it holds the cleanup a
        `finally` copies onto the return path (96/14482, a `try { await f() } finally { ... }`).
        """
        if yield_block is None or len(yield_block.instructions) < 2:
            return False

        save_instruction = yield_block.instructions[-1]
        before_save = yield_block.instructions[:-1]
        yielded_reg = self._yielded_reg.get(id(save_instruction))
        value_instruction = before_save[-1]

        if yielded_reg is not None:
            value_instruction = next((i for i in reversed(before_save) if i.dest_reg == yielded_reg), None)

        value = value_instruction.value if value_instruction is not None else None

        return isinstance(value, AwaitExpression) and not isinstance(value.argument, YieldExpression)

    @staticmethod
    def _is_a_resume_test(node) -> bool:
        return (
                isinstance(node, IfRegion)
                and isinstance(node.condition, Identifier)
                and node.condition.name == _RESUME_FLAG_NAME
        )

    @staticmethod
    def _is_resume_guard(node, dead_return_arm: bool = False) -> bool:
        if not isinstance(node, IfRegion):
            return False

        if not isinstance(node.condition, Identifier):
            return False

        if node.condition.name != _RESUME_FLAG_NAME:
            return False

        then_children = [
            child
            for child in node.then_body.children
            if not (isinstance(child, BasicBlock) and not child.instructions)
               # The `Ret` Hermes lays out right behind a `SaveGenerator` is never
               # reached (the save jumps straight to the resume address). The structurer
               # may leave it in the guard of ANOTHER suspend point whose own landing pad
               # sits right before it in address order (96/6777, 0x64 behind 0x4c): a
               # second `Ret` in the `then` arm that nothing runs.
               and not (
                    isinstance(child, BasicBlock)
                    and not child.predecessors
                    and [i.handler for i in child.instructions] == ["Ret"]
                    and len(node.then_body.children) > 1
            )
        ]

        if dead_return_arm:
            # the arm only has to leave the function; its content never runs
            last = then_children[-1] if then_children else None

            return isinstance(last, BasicBlock) and bool(last.instructions) and last.instructions[-1].handler == "Ret"

        if len(then_children) != 1:
            return False

        then_block = then_children[0]

        if not isinstance(then_block, BasicBlock) or not then_block.instructions:
            return False

        handlers = [i.handler for i in then_block.instructions]

        # What a `for (x of it) yield x;` runs when the generator is returned from the yield: close the
        # iterators it holds (`r5.return()`, printed from `IteratorClose`), then leave (96/3625
        # `generateValues`). The loop closes them itself in the source, so the arm is the return protocol.
        return handlers[-1] == "Ret" and all(h in _RETURN_PROTOCOL_HANDLERS for h in handlers)

    # ------------------------------------------------------------------
    # Safety: is the resumed value actually read downstream?
    # ------------------------------------------------------------------

    def _register_is_referenced(self, region: SequenceRegion, register: int | None, node=None) -> bool:
        if register is None:
            return False

        finder = _RegisterReferenceFinder(f"r{register}" if node is None else node)
        finder.visit(region)

        return finder.found

    @staticmethod
    def _children_reference(children: list, register: int | None, node=None) -> bool:
        """Like `_register_is_referenced`, for the siblings behind a guard."""
        if register is None or not children:
            return False

        finder = _RegisterReferenceFinder(f"r{register}" if node is None else node)

        for child in children:
            if finder.found:
                break
            if isinstance(child, BasicBlock):
                finder._check_block(child)
            else:
                finder.visit(child)

        return finder.found

    @staticmethod
    def _expression_references(expr, name: str) -> bool:
        if expr is None:
            return False

        if not isinstance(name, str):
            # A node: the resume placeholder a reader inlined before the fold (matched by identity).
            if expr is name:
                return True
        elif isinstance(expr, Identifier):
            return expr.name == name

        return any(
            GeneratorStateMachineRegionPass._expression_references(child, name)
            for child in getattr(expr, "children", ())
        )


class _RegisterReferenceFinder(RegionVisitor):
    """Conservative "is r{N} read anywhere in this subtree" search.

    Reuses RegionVisitor's own default traversal for region kinds this
    pass doesn't need to fold anything in (LoopRegion/TryRegion/
    SwitchRegion) so the search still reaches into them, rather than
    silently treating "not folded here" as "not referenced" - that
    would make the enclosing pass's safety check UNDER-cautious.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.found = False

    def visit(self, node) -> None:
        if self.found:
            return
        super().visit(node)

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in node.children:
            if self.found:
                return
            if isinstance(child, BasicBlock):
                self._check_block(child)
            else:
                self.visit(child)

    def visit_IfRegion(self, node: IfRegion) -> None:
        if GeneratorStateMachineRegionPass._expression_references(node.condition, self.name):
            self.found = True
            return
        super().visit_IfRegion(node)

    def _check_block(self, block: BasicBlock) -> None:
        for instruction in block.instructions or []:
            if GeneratorStateMachineRegionPass._expression_references(instruction.value, self.name):
                self.found = True
                return

        terminator = block.terminator

        if terminator is None:
            return

        condition = getattr(terminator, "condition", None)
        value = getattr(terminator, "value", None)

        if GeneratorStateMachineRegionPass._expression_references(condition, self.name):
            self.found = True
        elif GeneratorStateMachineRegionPass._expression_references(value, self.name):
            self.found = True
