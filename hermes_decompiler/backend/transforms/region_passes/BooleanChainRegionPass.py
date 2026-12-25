from __future__ import annotations

from typing import Any

import dataclasses

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import RegionVisitor, IfRegion, SequenceRegion
from hermes_decompiler.backend.transforms.region_passes._base import RegionPass
from hermes_decompiler.backend.transforms.shared import (
    negate_condition, is_pure, has_side_effects, repoint_references, reclaim_definition,
    reclaim_unfolded_definition, absorb_arm_definitions, TRIVIAL_NODE_TYPES
)
from hermes_decompiler.backend.transforms.shared._repoint import _reads_register_by_name, _is_referenced, \
    sibling_arm_instructions
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.Operators import LogicalOperator
from hermes_decompiler.ir.expressions import BinaryExpression, Expression, Identifier
from hermes_decompiler.backend.transforms.structurers.if_structurer._predicates import is_negation, unwrap_negation

logger = get_logger(__name__)


class BooleanChainRegionPass(RegionPass, RegionVisitor):
    """Folds the short-circuit ||/&& compiled idiom into a single expression.

    Runs once IfStructurer has already turned the raw conditional jump
    into an IfRegion.

    Not responsible for pure control-flow &&/|| (e.g., a bare
    `if (a || b) { ... }` with no intermediate assignment) - that's
    `cfg_passes.ShortCircuitConditionCfgPass`'s job, which runs much earlier, on
    the raw CFG, before any region exists. This pass specifically
    requires the folded block to end in an assignment (`dest_reg is
    not None`, see `_try_fold`) - the value-producing case
    (`const x = a || b;`). See ShortCircuitConditionCfgPass's docstring for the
    full disjointness argument from the other side.

    Stale-reference fix
    --------------------
    IR generation (see e.g., `Ret`'s opcode handler) resolves a
    register's value once, at the point in the original bytecode order
    where it's read, and freezes that resolved Expression object
    directly into e.g., ReturnStatement.argument. That resolution
    happens long before this pass runs, and grabs whatever the last
    writer to that register was in raw bytecode order - which, for our
    chain idiom, is the then_block's bare E3 (not the header's E1, and
    definitely not the folded E1 || E2 || E3).

    When we fold, then_result.value (E3) is reused unchanged as the
    new BinaryExpression's .right - its object identity never changes,
    so anything holding a bare reference to that same object (like
    Ret's frozen argument) doesn't "see" the fold at all; it just keeps
    rendering the old standalone E3.

    `_repoint_references` fixes this by walking every block in the CFG
    after a successful fold and replacing any other reference to the
    pre-fold E3 object (by identity, not equality - two
    structurally-equal-but-distinct E3s elsewhere must not be touched)
    with the newly folded expression. OpcodeResult.value is a plain
    mutable attribute and can be reassigned directly; ReturnStatement
    is a frozen dataclass, so its argument field is swapped via
    dataclasses.replace instead of direct mutation.

    Traversal is inherited from RegionVisitor rather than hand-rolled:
    a hand-rolled `_visit` with a `hasattr(region, "body")` fallback
    would miss SwitchRegion, whose children live under
    `.cases`/`.default_body`, not `.body` - silently skipping a chain
    idiom inside a switch case or default body. RegionVisitor already
    knows how to reach those.
    """

    _LOGICAL_OPERATORS = (LogicalOperator.OR, LogicalOperator.AND)

    def run(self) -> None:
        self.visit(self.graph.root)

    # ------------------------------------------------------------------
    # Traversal - only SequenceRegion needs pass-specific behavior
    # (fold after descending); every other region kind uses
    # RegionVisitor's default recursion unchanged.
    # ------------------------------------------------------------------

    def visit_SequenceRegion(self, node: SequenceRegion) -> None:
        for child in node.children:
            self.visit(child)
        self._fold_sequence(node)

    # ------------------------------------------------------------------

    def _fold_sequence(self, region: SequenceRegion) -> None:

        # Empty BasicBlocks (no instructions - merge/passthrough points
        # left behind by IfStructurer) render nothing and would
        # otherwise break the adjacency `_try_fold` relies on.
        region.children = [
            child for child in region.children
            if not (isinstance(child, BasicBlock) and not child.instructions)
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

        shape = self._fold_shape(block, if_region)

        if shape is None:
            return False

        last, then_block, then_result = shape

        # A definition that is PRINTED (nothing folded it into a reader) is
        # deleted with the IfRegion; `then_result` names its register as `rN`
        # (`assert`: `r1 = "Assertion failed: " + param2; ... r0[10](r1)`).
        # Absorb it into the tail, or refuse the fold.
        tail_value = absorb_arm_definitions(self.cfg, then_block.instructions, then_result)

        if tail_value is None:
            return self._decline(last, then_result, then_block, if_region)

        if not self._earlier_instructions_survive(if_region, last, then_block, then_result, tail_value):
            return self._decline(last, then_result, then_block, if_region)

        condition = if_region.condition

        if condition is None:
            return False

        # What does the `if` test? The value built so far: `r = a && b; if (!r)`
        # tests `a && b` as a whole, and once the earlier fold has been
        # repointed into the condition that is exactly what it holds.
        #
        # A condition read that no fold has repointed still carries the
        # arm's own value - the chain's RIGHT operand `b` - so that is
        # accepted too. (It is the weaker match: `!b` alone is not `!(a && b)`
        # when `a` is falsy, which is why the whole value is tried first.)
        chain = self._chain_operator(condition, last)

        if chain is None:
            return self._decline(last, then_result, then_block, if_region)

        operator, tested_by_register = chain

        old_tail_expr = then_result.value
        old_last_value = last.value
        last.value = BinaryExpression(left=old_last_value, operator=operator, right=tail_value)

        # The fold result must be printed as `rN = ...`: see `reclaim_definition`.
        reclaim_definition(
            self.cfg, self.graph.root, last, old_last_value, then_result,
            ignore_blocks={then_block}, ignore_regions={if_region},
        )

        # The fold result is PRINTED (`r3 = f(x, r3) && a !== b`) and a later
        # reader holds a copy of the arm's value (`Mov r2, r3` at the join):
        # copying the whole chain there would evaluate the call a SECOND time
        # and read `r3` after the statement above has already replaced it
        # (`r0 = r5(param1, r3) && ...`, `isArrayish` 96/12935). The register
        # holds the merged value from here on, so the copy reads it by name.
        replacement: Expression = last.value

        if not last.definition_used and self._copy_would_reevaluate(old_last_value, last.dest_reg):
            replacement = Identifier(name=f"r{last.dest_reg}")

        sibling = sibling_arm_instructions(self.graph.root, then_result)
        handed_register = False

        def reader_value(reader):
            nonlocal handed_register

            if reader in sibling:
                return old_tail_expr

            value = self._copy_for_reader(replacement, last, then_result, reader)

            if isinstance(value, Identifier) and value.name == f"r{last.dest_reg}":
                handed_register = True

            return value

        repoint_references(
            self.cfg,
            self.graph.root,
            old_tail_expr,
            replacement,
            min_block_id=then_block.id,
            exclude={then_result, last},
            # Identity only when the arm's value was rewritten to the register-free
            # `tail_value` (its `old_tail_expr` names registers - `r3 != null` -
            # that a LATER arm re-defines under the very same text), or when the
            # test named the register: no copy of the arm's value was inlined
            # anywhere then, and a structural match would hit an unrelated
            # identical literal (`[]`).
            structural=tail_value is old_tail_expr and not tested_by_register,
            # A look-alike of the arm's value in the sibling arm is another path's value
            # (96/2065: the second copy of a chain read `A && (A && B)`).
            reader_value=reader_value,
            reached_from=then_block,
            register=last.dest_reg,
        )

        # A later reader that names the register (`r9 = r4`, kept as a read
        # because the operands were redefined in between) needs the fold
        # result as a statement of its own.
        if last.definition_used and (handed_register or _reads_register_by_name(
                self.cfg, last.dest_reg, max(last.entry.address, then_result.entry.address), root=self.graph.root,
        )):
            last.definition_used = False

        return True

    @staticmethod
    def _fold_shape(block, if_region) -> Any:
        """`(last, then_block, then_result)` of `r = A; if (...) { r = B }`, None for any other shape."""
        if if_region.else_body is not None:
            return None

        if not block.instructions:
            return None

        last = block.instructions[-1]

        if last.dest_reg is None or not isinstance(last.value, Expression):
            return None

        then_children = if_region.then_body.children

        if len(then_children) != 1:
            return None

        then_block = then_children[0]

        if not isinstance(then_block, BasicBlock):
            return None

        if not then_block.instructions:
            return None

        then_result = then_block.instructions[-1]

        if then_result.dest_reg != last.dest_reg:
            return None

        if not isinstance(then_result.value, Expression):
            return None

        return last, then_block, then_result

    def _earlier_instructions_survive(self, if_region, last, then_block, then_result, tail_value) -> bool:
        """False when an instruction before the arm's value would be lost (or still be read) once the arm is folded."""
        for earlier in then_block.instructions[:-1]:
            if not is_pure(earlier):
                return False

            # The fold below keeps ONLY `then_result.value` and deletes the
            # whole IfRegion, so an earlier instruction survives only if
            # its value is part of that expression (`a || f(g(x))` keeps
            # `g(x)` as an operand of `f`). One that isn't - e.g. a
            # `r7 = it.next()` whose result a LATER block reads - would be
            # dropped along with its side effect.
            if has_side_effects(earlier.value) and not self._is_operand_of(
                    earlier.value, then_result.value
            ):
                return False

            # A write to ANOTHER register is deleted with the arm as well. When
            # code after the `if` holds its value inline (`r8 = r18; r2 = r4 ||
            # r4`: `StoreToEnvironment r8` reads it) the fold would leave that
            # reader claiming the arm's value on the path that skips the arm.
            # Keep the `if`; the repair pass that follows names the register.
            if (
                    earlier.dest_reg is not None
                    and earlier.dest_reg != last.dest_reg
                    and not self._is_operand_of(earlier.value, then_result.value)
                    and not self._is_operand_of(earlier.value, tail_value)
                    and _is_referenced(
                self.cfg, self.graph.root, earlier.value,
                ignore_blocks={then_block}, ignore_instructions={last},
                ignore_regions={if_region},
            )
            ):
                return False

        return True

    def _chain_operator(self, condition, last) -> Any:
        """`(operator, tested_by_register)` of the fold, None when the `if` does not test the chain built so far."""
        tested = [last.value]
        tail = self._chain_tail(last.value)

        if tail is not last.value:
            tested.append(tail)

        operator = self._register_test_operator(condition, last.dest_reg)
        tested_by_register = operator is not None

        if operator is None:
            for candidate in tested:
                if negate_condition(candidate).structurally_equal(condition):
                    operator = LogicalOperator.OR
                    break

                if candidate.structurally_equal(condition):
                    operator = LogicalOperator.AND
                    break

            else:
                return None

        return operator, tested_by_register

    def _copy_for_reader(self, replacement: Expression, last, then_result, reader) -> Any:
        """The merged expression for a reader that stands after one of the registers it names is written again
        (`ForwardRef`: `r4 = r2.displayName || r1.name || ""`, then `r1 = "ForwardRef"; r2 = ""`, then `if ("" !== r4)`):
        a copy would read the NEW `r1`/`r2`, so the reader keeps the register that holds the merged value."""
        if not isinstance(replacement, BinaryExpression) or replacement is not last.value:
            return replacement

        address = getattr(reader, "address", None)

        if address is None:
            return replacement

        names = {
            node.name for node in replacement.walk()
            if isinstance(node, Identifier) and node.name.startswith("r") and node.name[1:].isdigit()
        }
        names.discard(f"r{last.dest_reg}")

        if not names:
            return replacement

        for block in self.cfg.blocks:
            for instr in block.instructions:
                if (instr.dest_reg is not None and f"r{instr.dest_reg}" in names
                        and then_result.address < instr.address < address):
                    return Identifier(name=f"r{last.dest_reg}")

        return replacement

    @staticmethod
    def _copy_would_reevaluate(head: Expression, register: int) -> bool:
        """A copy of the chain `head && tail` outside the statement that prints it
        is not the same value: `head` calls something (a second call), or it reads
        the chain's own destination (`r3 = f(x, r3) && ...`), which holds the
        chain's RESULT everywhere but inside that statement."""
        if has_side_effects(head):
            return True

        name = f"r{register}"

        return any(isinstance(node, Identifier) and node.name == name for node in head.walk())

    @staticmethod
    def _register_test_operator(condition, register: int) -> Any:
        """`if (!rN)` / `if (rN)` straight after the write of `rN` tests the
        value built so far by name (a join value the reader could not inline:
        `r0 = a; if (!r0) r0 = b; if (!r0) r0 = c`), which is `a || b` for the
        next arm. None when the condition is anything else."""
        name = f"r{register}"

        if isinstance(condition, Identifier) and condition.name == name:
            return LogicalOperator.AND

        if (is_negation(condition)
                and isinstance(unwrap_negation(condition), Identifier)
                and unwrap_negation(condition).name == name):
            return LogicalOperator.OR

        return None

    def _decline(self, last, then_result, then_block, if_region) -> bool:
        """The shape matched but the fold is refused: the merge stays an
        `if`. Make sure its head definition is still printed."""
        reclaim_unfolded_definition(
            self.cfg, self.graph.root, last, then_result,
            ignore_blocks={then_block}, ignore_regions={if_region},
        )

        return False

    @staticmethod
    def _is_operand_of(target: Node | None, root: Node | None) -> bool:
        """True if `target` occurs inside `root`'s expression tree: by
        identity, or - for a non-trivial `target` - by structural
        equality (see `shared._repoint.repoint_node` for why trivial nodes never match
        structurally).
        """
        if target is None or root is None:
            return root is target

        if root is target:
            return True

        if (not isinstance(target, TRIVIAL_NODE_TYPES)
                and isinstance(root, type(target))
                and root.structurally_equal(target)):
            return True

        if not dataclasses.is_dataclass(root) or not isinstance(root, Node):
            return False

        for field in dataclasses.fields(root):
            value = getattr(root, field.name)

            children = value if isinstance(value, tuple) else (value,)

            for child in children:
                if isinstance(child, Node) and BooleanChainRegionPass._is_operand_of(target, child):
                    return True

        return False

    def _chain_tail(self, value: Expression) -> Expression:

        if isinstance(value, BinaryExpression) and value.operator in self._LOGICAL_OPERATORS:
            return value.right

        return value
