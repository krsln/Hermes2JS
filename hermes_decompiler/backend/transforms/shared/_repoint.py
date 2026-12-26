"""Replacing every read of a folded expression with the fold's result.

IR generation resolves a register read ONCE, in bytecode order, and freezes
the defining `Expression` object straight into whatever consumes it. A fold
that later merges that definition into a larger expression (`a || b`,
`c ? x : y`) has to make every such consumer see the merged value:
`repoint_references` walks all of them and swaps the old object for the new
one. Identity is the reliable key; structural equality is only a fallback,
and only for shapes specific enough that a match is the same logical value
(see `repoint_node`).

Consumers live in more places than the instruction list:

- an instruction's `value` and `statement`;
- a block's terminator (`if` conditions, `return`/`throw` arguments,
  `switch` selectors) - `instr.terminator` is the same object as
  `block.terminator`, and both references are updated together;
- expressions already lifted into regions by the structurers that run
  before the region passes: `IfRegion.condition`, a loop's
  condition/initializer/update/iterable, `SwitchRegion.discriminant` and
  each `SwitchCase.tests`.
"""

from __future__ import annotations

import bisect
import dataclasses

from typing import Any
from hermes_decompiler.backend.regions import RegionVisitor, LoopRegion
from hermes_decompiler.ir import Node
from hermes_decompiler.ir.Operators import LogicalOperator
from hermes_decompiler.ir.expressions import (
    AssignmentExpression, BinaryExpression, ConditionalExpression, Identifier, MemberExpression,
)
from ._purity import TRIVIAL_NODE_TYPES, has_side_effects

__all__ = ["repoint_node", "repoint_terminator", "repoint_references", "apply_reread_repoints", "sibling_arm_instructions", "reclaim_definition",
           "reclaim_unfolded_definition"]

# A merged expression is copied into terminators / region conditions only up
# to this many nodes. See `repoint_references`.
MAX_INLINED_CONDITION_NODES = 30

# Attributes of a region that hold a single expression.
_REGION_EXPRESSION_ATTRIBUTES = ("condition", "initializer", "update", "iterable", "discriminant")

_FIELD_NAMES: dict[type, tuple[str, ...] | None] = {}
_IS_NODE: dict[type, bool] = {}


def _field_names(cls: type) -> tuple[str, ...] | None:
    """The field names of a dataclass `Node` type (`None` for anything else), looked up once per type.

    `dataclasses.fields` and the `isinstance` checks against the abstract `Node` dominated the profile of the
    region passes (about a quarter of the decompile time); the answer only depends on the type.
    """
    try:
        return _FIELD_NAMES[cls]
    except KeyError:
        names = None

        if dataclasses.is_dataclass(cls) and issubclass(cls, Node):
            names = tuple(field.name for field in dataclasses.fields(cls))

        _FIELD_NAMES[cls] = names
        return names


def _is_node(value) -> bool:
    cls = type(value)

    try:
        return _IS_NODE[cls]
    except KeyError:
        result = _IS_NODE[cls] = issubclass(cls, Node)
        return result


_TRIVIAL: dict[type, bool] = {}


def _is_trivial(cls: type) -> bool:
    try:
        return _TRIVIAL[cls]
    except KeyError:
        result = _TRIVIAL[cls] = issubclass(cls, TRIVIAL_NODE_TYPES)
        return result


def repoint_node(node, old_expr, new_expr, *, structural: bool = True) -> tuple[Any, bool]:
    """Generic, type-agnostic deep replace of `old_expr` with `new_expr`.

    Every IR node (Expression and Statement, e.g. ReturnStatement) is a
    frozen, slotted dataclass whose fields are a Node (or Node | None) or a
    tuple of them. This walks `dataclasses.fields(node)` generically and
    rebuilds via `dataclasses.replace` wherever a field (or a tuple element)
    is `old_expr` by identity, or contains it - instead of hand-listing every
    wrapper shape, which is what broke silently once before
    (StoreNPToEnvironment).

    Structural equality is a fallback for Mov-introduced COPIES of
    `old_expr`, and only for non-trivial shapes: a bare Identifier or
    Literal is structurally equal to every OTHER unrelated read of the same
    name/value in the function, so matching those structurally would
    rewrite every downstream occurrence, not just the intended one. A
    trivial `old_expr` is therefore matched by identity only.

    Returns (possibly rebuilt node, changed?). Non-Node leaves (str, bool,
    enums, int, None) are returned unchanged.
    """
    if node is old_expr:
        return new_expr, True

    # `isinstance` against these abstract node classes goes through `ABCMeta`; the MRO test is the same answer
    # for real subclasses and does not.
    old_cls = type(old_expr)

    if (structural
            and not _is_trivial(old_cls)
            and old_cls in type(node).__mro__
            and node.structurally_equal(old_expr)):
        return new_expr, True

    # `T ? c : old` already holds the fold `T ? c : <old>` would make: repointing its alternate again would print
    # the ternary twice (`a == null ? undefined : a == null ? undefined : a.b`, 96/7096).
    if (
            structural
            and isinstance(node, ConditionalExpression)
            and isinstance(new_expr, ConditionalExpression)
            and node.alternate.structurally_equal(old_expr)
            and node.test.structurally_equal(new_expr.test)
            and node.consequent.structurally_equal(new_expr.consequent)
    ):
        return node, False

    names = _field_names(type(node))

    if names is None:
        return node, False

    updates = {}

    for name in names:
        value = getattr(node, name)

        if _is_node(value):
            # The member an assignment WRITES (`this.mode = r1.mode || this.mode || null`) is a target, not a read
            # of the folded value that happens to print the same (96/3440 `Request`): only its operands are read.
            if (
                    name == "left"
                    and isinstance(node, AssignmentExpression)
                    and isinstance(value, MemberExpression)
                    and value is not old_expr
            ):
                new_value, changed = _repoint_operands(value, old_expr, new_expr, structural)
            else:
                new_value, changed = repoint_node(value, old_expr, new_expr, structural=structural)

            if changed:
                updates[name] = new_value

        elif isinstance(value, tuple):
            new_items = []
            tuple_changed = False

            for item in value:
                if _is_node(item):
                    new_item, changed = repoint_node(item, old_expr, new_expr, structural=structural)
                    tuple_changed = tuple_changed or changed
                    new_items.append(new_item)
                else:
                    new_items.append(item)

            if tuple_changed:
                updates[name] = tuple(new_items)

    if not updates:
        return node, False

    return _drop_repeated_operand(dataclasses.replace(node, **updates)), True


def _repoint_operands(member, old_expr, new_expr, structural: bool) -> tuple[Any, bool]:
    """`repoint_node` over a written member's object and property, never the member itself."""
    updates = {}

    for field in dataclasses.fields(member):
        value = getattr(member, field.name)

        if isinstance(value, Node):
            new_value, changed = repoint_node(value, old_expr, new_expr, structural=structural)

            if changed:
                updates[field.name] = new_value

    if not updates:
        return member, False

    return dataclasses.replace(member, **updates), True


def _drop_repeated_operand(node) -> Any:
    """`A && (A && B)` -> `A && B` (and the same for `||`) once a repoint has built it (F-151).

    A source expression that occurs twice folds twice, and the second fold's structural match finds the first
    fold's right operand and wraps it again, doubling the head. For an operand without effects the repeat adds
    nothing: it is evaluated twice to the same value."""
    right = getattr(node, "right", None)

    if (
            isinstance(node, BinaryExpression)
            and isinstance(node.operator, LogicalOperator)
            and isinstance(right, BinaryExpression)
            and right.operator is node.operator
            and not has_side_effects(node.left)
            and node.left.structurally_equal(right.left)
    ):
        return dataclasses.replace(node, right=right.right)

    return node


def _computes_the_same_value(instr, old_expr, structural: bool) -> bool:
    """A definition whose WHOLE value merely equals `old_expr` structurally
    (`r4 = r4[0]` next to an arm's `r6 = r4[0]`) computes that value itself:
    it is not a reader of the arm's, so it must not become `r4 = r6`. A `Mov`
    carrying a copy is the reader the structural fallback exists for."""
    value = instr.value

    return (
            structural
            and value is not old_expr
            and not instr.entry.opcode.startswith("Mov")
            and not isinstance(old_expr, TRIVIAL_NODE_TYPES)
            and isinstance(value, type(old_expr))
            and value.structurally_equal(old_expr)
    )


def _node_count(node, limit: int) -> int:
    """Number of IR nodes under `node`, counting stops once `limit` is hit."""
    count = 1

    if not dataclasses.is_dataclass(node) or not isinstance(node, Node):
        return count

    for field in dataclasses.fields(node):
        value = getattr(node, field.name)

        for child in (value if isinstance(value, tuple) else (value,)):
            if isinstance(child, Node):
                count += _node_count(child, limit - count)

                if count >= limit:
                    return count

    return count


def repoint_terminator(terminator, old_expr, new_expr, structural=True) -> Any:
    """Terminators are frozen dataclasses but not `Node`s; only their
    expression fields (condition / value / selector) can hold `old_expr`."""
    updates = {}

    for field in dataclasses.fields(terminator):
        value = getattr(terminator, field.name)

        if isinstance(value, Node):
            new_value, changed = repoint_node(value, old_expr, new_expr, structural=structural)

            if changed:
                updates[field.name] = new_value

    if not updates:
        return terminator

    return dataclasses.replace(terminator, **updates)


_PROBE = Identifier(name="__reader_probe__")


class _RegionCollector(RegionVisitor):
    def __init__(self) -> None:
        self.regions: list = []

    def visit(self, node) -> None:
        self.regions.append(node)
        super().visit(node)


def repoint_references(
        cfg, root, old_expr, new_expr, *, min_block_id: int, exclude: set, structural: bool = True,
        reader_value=None, reached_from=None, register: int | None = None,
) -> None:
    """Make every consumer of `old_expr` read `new_expr` instead.

    `structural=False` matches by identity only (see `repoint_node`).

    `reader_value(instr)`, when given, picks what each INSTRUCTION reader
    receives instead of `new_expr` (a copy of the merged expression is only
    right while what it names still holds where the reader stands).

    `reached_from` (a block) limits a STRUCTURAL match to the blocks the control flow can reach from it: a
    look-alike of the arm's value in a block no path leads to (another `case` of a `switch`) is not a reader of the
    merged value (96/9349 `cmp`: `param1.version` of the `!==` case became a ternary inside the `===` case). Only
    blocks laid out AFTER `reached_from` are skipped: a block above it that no edge reaches still reads the merge
    (96/13245 `BottomTabBar`).

    `register` is the register whose merged value `new_expr` is. The reads of it after a join that hold a copy
    of a literal or a name (`OpcodeResult.reread_copies`) are noted for `apply_reread_repoints`.

    `min_block_id` skips blocks that precede the fold (they cannot read a
    definition made after them); `exclude` are the instructions the fold
    itself owns (their `value` is deliberately left alone).

    Instruction values and statements always receive `new_expr`. Terminators
    and region conditions receive it only while it is small
    (`MAX_INLINED_CONDITION_NODES`): inlining a merged expression into every
    condition of a chain of folds copies it at each step and grows the
    output exponentially (one real function went from 5 KB to 105 KB). A
    condition that is left alone keeps reading the arm's own value, exactly
    as before this pass looked at conditions at all.
    """
    if register is not None:
        _note_reread_copies(cfg, old_expr, new_expr, register, exclude, reader_value)

    for_conditions = new_expr if _node_count(new_expr,
                                             MAX_INLINED_CONDITION_NODES + 1) <= MAX_INLINED_CONDITION_NODES else None

    replaced_terminators: dict[int, object] = {}
    # The instruction whose branch each terminator expression belongs to: a test is read WHERE the
    # branch stands, so a copy of the merged expression is only right while what it names still
    # holds there (96/1595 `deepDiffer`: `typeof arguments[2]` became `typeof (r5 === undefined ? ...)`
    # after `r5` was reassigned). The same `reader_value` that picks an instruction's copy decides.
    readers: list = []

    def condition_value(reader) -> Any:
        if reader_value is None or reader is None:
            return for_conditions

        picked = reader_value(reader)

        return for_conditions if picked is new_expr else picked

    def swap(terminator, reader=None) -> Any:
        if terminator is None:
            return None

        key = id(terminator)

        if key not in replaced_terminators and repoint_terminator(terminator, old_expr, _PROBE, structural) is terminator:
            replaced_terminators[key] = terminator

        if key not in replaced_terminators:
            replacement = condition_value(reader)
            readers.append((terminator, reader))
            replaced_terminators[key] = (
                terminator if replacement is None else repoint_terminator(terminator, old_expr, replacement,
                                                                           structural)
            )

        return replaced_terminators[key]

    reachable: set | None = None

    for block in cfg.blocks:
        if block.id < min_block_id:
            continue

        # A copied tail has no edges at all (it is laid out by the structurers): it stays a candidate.
        if reached_from is not None and structural and block.predecessors and _mentions(block, old_expr, structural):
            if reachable is None:
                reachable = _reachable_from(reached_from)

            if block not in reachable and block.address > reached_from.address:
                continue

        for instr in block.instructions:
            if instr.terminator is not None:
                instr.terminator = swap(instr.terminator, instr)

            if instr in exclude:
                continue

            # `reader_value` judges a READER: asked of an instruction that never names `old_expr` it would
            # report a stale reader (and keep the fold's statement printing) for nothing (96/14986).
            reads_old = reader_value is None or any(
                repoint_node(tree, old_expr, _PROBE, structural=structural)[1]
                for tree in (instr.value, instr.statement) if tree is not None
            )
            replacement = new_expr if not reads_old or reader_value is None else reader_value(instr)

            if _computes_the_same_value(instr, old_expr, structural):
                new_value, value_changed = instr.value, False
            else:
                new_value, value_changed = repoint_node(instr.value, old_expr, replacement, structural=structural)

            if value_changed:
                instr.value = new_value

            if instr.statement is not None:
                new_statement, statement_changed = repoint_node(instr.statement, old_expr, replacement,
                                                                structural=structural)

                if statement_changed:
                    instr.statement = new_statement

        if block.terminator is not None:
            block.terminator = swap(block.terminator, block.instructions[-1] if block.instructions else None)

    _repoint_regions(root, old_expr, min_block_id, exclude, structural, for_conditions, condition_value, readers)


def _note_reread_copies(cfg, old_expr, new_expr, register: int, exclude: set, reader_value) -> None:
    """Records what each later copy of `old_expr` will read. A copy stands for a read of the register its write
    names; a `Mov` shares the value object but is a write of another register (`r7 = "default"; r20 = r7`), so
    only the writes of `register` count. Its reader is judged here, like any other reader of the fold."""
    copies = [
        duplicate
        for block in cfg.blocks for instr in block.instructions
        if instr.dest_reg == register and instr.value is old_expr
        for duplicate in instr.reread_copies
    ]

    for duplicate in copies:
        holders = [
            instr for block in cfg.blocks for instr in block.instructions
            if instr not in exclude and _holds(instr, duplicate, structural=False)
        ]

        # The last holder is where the value is finally read (the earlier ones are steps of a literal). No holder:
        # the copy is a test a structurer already moved into its region.
        replacement = new_expr if reader_value is None or not holders else reader_value(holders[-1])
        cfg.reread_repoints.append((duplicate, replacement))


def apply_reread_repoints(cfg, root) -> None:
    """Puts the merged values into the copies, once every merge fold has run.

    Until then a copy stays the literal or name it was: a merged expression put there earlier would be matched
    by structure as the arm's value of the NEXT fold (`t = a || 7; y = g ? t : null; [t, y]` turned the first
    element into `g ? a || 7 : null`). Last noted first: a replacement may itself hold an earlier copy."""
    for duplicate, replacement in reversed(cfg.reread_repoints):
        repoint_references(cfg, root, duplicate, replacement, min_block_id=0, exclude=set(), structural=False)

    cfg.reread_repoints.clear()


def _holds(instr, old_expr, structural: bool) -> bool:
    """True when the value, statement or terminator of `instr` contains `old_expr` (the probe changes nothing)."""
    for tree in (instr.value, instr.statement):
        if tree is not None and repoint_node(tree, old_expr, _PROBE, structural=structural)[1]:
            return True

    return (
        instr.terminator is not None
        and repoint_terminator(instr.terminator, old_expr, _PROBE, structural) is not instr.terminator
    )


def _mentions(block, old_expr, structural: bool) -> bool:
    """True when some value, statement or terminator of `block` contains `old_expr` (the probe changes nothing)."""
    for instr in block.instructions:
        for tree in (instr.value, instr.statement):
            if tree is not None and repoint_node(tree, old_expr, _PROBE, structural=structural)[1]:
                return True

        if instr.terminator is not None and repoint_terminator(instr.terminator, old_expr, _PROBE, structural) is not instr.terminator:
            return True

    return block.terminator is not None and repoint_terminator(block.terminator, old_expr, _PROBE, structural) is not block.terminator


def _reachable_from(start) -> set:
    seen = {start}
    stack = [start]

    while stack:
        for successor in stack.pop().successors:
            if successor not in seen:
                seen.add(successor)
                stack.append(successor)

    return seen


def _repoint_regions(root, old_expr, min_block_id, exclude, structural, for_conditions, condition_value,
                     readers) -> None:
    """The region half of `repoint_references`: the tests of `if`/loop regions and `case` tests."""
    collector = _RegionCollector()
    collector.visit(root)

    for region in collector.regions:
        if for_conditions is None:
            continue

        # A region wholly before the fold cannot read what the fold defines (the same
        # rule the blocks above follow): its test merely LOOKS like the old value.
        covered = getattr(region, "covered_blocks", None)

        if covered and all(b.id < min_block_id for b in covered):
            continue

        # An `if`'s (or `switch`'s) test runs BEFORE its arms: when the instructions the fold
        # owns sit inside the `if`, its condition cannot read what they write
        # (`if (c && arguments[1] !== undefined) { r5 = arguments[1] }` must not
        # become `r5 !== undefined`).
        if (
                region.__class__.__name__ in ("IfRegion", "SwitchRegion")
                and exclude
                and any(i in exclude for b in region.covered_blocks for i in b.instructions)
        ):
            continue

        for attribute in _REGION_EXPRESSION_ATTRIBUTES:
            value = getattr(region, attribute, None)

            if isinstance(value, Node):
                replacement = condition_value(_branch_reader(readers, value) or _preceding_reader(region))

                if replacement is None:
                    continue

                new_value, changed = repoint_node(value, old_expr, replacement, structural=structural)

                if changed:
                    setattr(region, attribute, new_value)

        for case in getattr(region, "cases", ()):
            tests = getattr(case, "tests", None)

            if tests:
                case.tests = [repoint_node(test, old_expr, for_conditions, structural=structural)[0] for test in tests]


def _branch_reader(readers, condition) -> Any:
    """The instruction whose branch the region test `condition` was built from (a terminator
    holding the same expression), or None when no branch can be matched."""
    for terminator, reader in readers:
        if reader is None or not dataclasses.is_dataclass(terminator):
            continue

        for field in dataclasses.fields(terminator):
            held = getattr(terminator, field.name)

            if held is condition or (isinstance(held, Node) and held.structurally_equal(condition)):
                return reader

    return None


def sibling_arm_instructions(root, instruction) -> set:
    """Instructions in the OTHER arm of every `if` (outside any loop) whose arm holds `instruction`.

    Two arms cannot run one after the other, so what one arm writes is never read in the other.
    A structural match there is a look-alike (96/2065 `updateClassComponent`: the mount path's
    `A && B` is the inner part of the update path's chain)."""
    collector = _RegionCollector()
    collector.visit(root)
    found: set = set()

    for region in collector.regions:
        if region.__class__.__name__ != "IfRegion":
            continue

        parent = region.parent

        while parent is not None and not isinstance(parent, LoopRegion):
            parent = parent.parent

        if parent is not None:
            continue

        arms = [
            {i for b in body.covered_blocks for i in b.instructions}
            for body in (region.then_body, region.else_body) if body is not None
        ]

        if len(arms) == 2:
            if instruction in arms[0]:
                found |= arms[1]
            elif instruction in arms[1]:
                found |= arms[0]

    return found


def _preceding_reader(region) -> Any:
    """The last instruction before `region` in its sequence: where its test is read."""
    children = getattr(getattr(region, "parent", None), "children", None)

    if not children:
        return None

    position = next((n for n, child in enumerate(children) if child is region), None)

    for child in reversed(children[:position] if position is not None else ()):
        instructions = getattr(child, "instructions", None)

        if instructions:
            return instructions[-1]

        # A region before it (the `if` whose arm wrote what this test reads, 98/3490): the test runs after
        # that region, so what stands there is its last instruction by address.
        covered = [i for b in getattr(child, "covered_blocks", None) or () for i in b.instructions]

        if covered:
            return max(covered, key=lambda i: i.address)

    return None


def _contains(node, target) -> bool:
    """True if `target` occurs inside `node`, by identity."""
    if node is target:
        return True

    if not dataclasses.is_dataclass(node):
        return False

    for field in dataclasses.fields(node):
        value = getattr(node, field.name)

        for child in (value if isinstance(value, tuple) else (value,)):
            if child is not None and not isinstance(child, (str, int, float, bool)) and _contains(child, target):
                return True

    return False


def _is_referenced(cfg, root, target, *, ignore_blocks, ignore_instructions, ignore_regions) -> bool:
    for block in cfg.blocks:
        if block in ignore_blocks:
            continue

        for instr in block.instructions:
            if instr in ignore_instructions:
                continue

            for held in (instr.value, instr.statement, instr.terminator):
                if held is not None and _contains(held, target):
                    return True

        if block.terminator is not None and _contains(block.terminator, target):
            return True

    collector = _RegionCollector()
    collector.visit(root)

    for region in collector.regions:
        if region in ignore_regions:
            continue

        for attribute in _REGION_EXPRESSION_ATTRIBUTES:
            value = getattr(region, attribute, None)

            if isinstance(value, Node) and _contains(value, target):
                return True

        for case in getattr(region, "cases", ()):
            if any(_contains(test, target) for test in (getattr(case, "tests", None) or ())):
                return True

    return False


def is_held(cfg, root, node) -> bool:
    """Does anything read `node` (this very object): an instruction, a terminator, a region test, a pending
    reread repoint?"""
    held = [new for _, new in cfg.reread_repoints]

    for block in cfg.blocks:
        held.append(block.terminator)

        for instruction in block.instructions:
            held.extend((instruction.value, instruction.statement, instruction.terminator))

    collector = _RegionCollector()
    collector.visit(root)

    for region in collector.regions:
        held.extend(getattr(region, attribute, None) for attribute in _REGION_EXPRESSION_ATTRIBUTES)
        held.extend(test for case in getattr(region, "cases", ()) for test in getattr(case, "tests", None) or ())

    return any(found is node for value in held if isinstance(value, Node) for found in value.walk())


def reclaim_definition(cfg, root, last, old_value, arm_result, *, ignore_blocks, ignore_regions) -> bool:
    """Make sure a fold's result `last` is actually PRINTED.

    A definition read while it was current is inlined into its reader and
    flagged `definition_used`, which suppresses its own statement. For
    `r = a; if (!r) r = b` that reader is the `if`'s condition - the very
    region the fold deletes - so after `r = a || b` no statement remains:
    later readers see `rN` assigned nowhere (the missing `r5 = param1`).

    If the only reader of `old_value` was that deleted condition, the flag is
    stale and is cleared. Left alone when:

    - the arm's result (`arm_result`) was itself consumed inline: those
      readers now hold the whole merged expression, so `last` is already
      spelled out where it is used and printing it too would only repeat it;
    - `old_value` is still referenced elsewhere;
    - `old_value` has side effects (printing it as well as inlining it would
      run it twice).

    Returns True if `last` is (now) printed as its own statement.
    """
    if not last.definition_used:
        return True

    if arm_result.definition_used or has_side_effects(old_value):
        return False

    if _is_referenced(
            cfg, root, old_value,
            ignore_blocks=ignore_blocks,
            ignore_instructions={last},
            ignore_regions=ignore_regions,
    ):
        return False

    last.definition_used = False

    return True


class RegisterReadIndex:
    """`_reads_register_by_name` for many queries over one unchanged tree.

    The plain function walks every instruction and region of the function on each call; a pass that asks it for
    every write it looks at (`UnfoldedMergeRepairPass`: thousands of times in a 98/3523 `parseURL`) spends nearly
    all of its time there. The events (what each instruction and each region test holds, in bytecode order) and
    the register names every held node mentions are built once; a query only scans the events behind
    `after_address`. The owner drops the index whenever it rewrites a node, exactly as for the plain function.
    """

    def __init__(self, cfg, root) -> None:
        events: list[tuple] = []

        for block in cfg.blocks:
            for instr in block.instructions:
                events.append((instr.address, 1, instr.address, block,
                               (instr.value, instr.statement, instr.terminator), instr.dest_reg))

        collector = _RegionCollector()
        collector.visit(root)

        for region in collector.regions:
            condition = getattr(region, "condition", None)
            covered = region.covered_blocks if condition is not None else None

            if covered:
                start = min(block.address for block in covered)
                events.append((start - 0.5, 0, start, None, (condition,), None))

        events.sort(key=lambda event: event[:2])
        self._events = events
        self._keys = [event[0] for event in events]
        self._names: dict[int, frozenset] = {}

    def _names_in(self, node) -> frozenset:
        cached = self._names.get(id(node))

        if cached is not None:
            return cached

        names: set = set()
        stack = [node]

        while stack:
            current = stack.pop()

            if isinstance(current, Identifier):
                names.add(current.name)
                continue

            if not dataclasses.is_dataclass(current):
                continue

            for field in dataclasses.fields(current):
                value = getattr(current, field.name)

                for child in (value if isinstance(value, tuple) else (value,)):
                    if child is not None and not isinstance(child, (str, int, float, bool)):
                        stack.append(child)

        result = frozenset(names)
        self._names[id(node)] = result

        return result

    def reads(self, register: int, after_address: int, ignore_blocks=()) -> bool:
        name = f"r{register}"
        ignored = {id(block) for block in ignore_blocks}

        for index in range(bisect.bisect_right(self._keys, after_address - 1), len(self._events)):
            _, _, above, block, held_nodes, dest_reg = self._events[index]

            if above <= after_address or (block is not None and id(block) in ignored):
                continue

            for held in held_nodes:
                if held is not None and name in self._names_in(held):
                    return True

            if dest_reg == register:
                return False

        return False


def _reads_register_by_name(
        cfg, register: int, after_address: int, ignore_node=None, root=None, ignore_blocks=()
) -> bool:
    """True if, going forward in bytecode order from `after_address`, some
    consumer refers to register `rN` BY NAME before `rN` is written again.

    That is the bytecode reading the register after the merge, so an
    assignment to it must exist in the output. The redefinition stop matters:
    Hermes reuses low registers as temporaries all over a function, so the
    name `r0` appearing SOMEWHERE later says nothing about THIS value.
    """
    name = f"r{register}"

    def holds_name(node) -> bool:
        # An inlined copy of the arm's own value reads the register too, but
        # the fold repoints those copies to the folded expression.
        if ignore_node is not None and node is ignore_node:
            return False

        if isinstance(node, Identifier):
            return node.name == name

        if not dataclasses.is_dataclass(node):
            return False

        for field in dataclasses.fields(node):
            value = getattr(node, field.name)

            for child in (value if isinstance(value, tuple) else (value,)):
                if child is not None and not isinstance(child, (str, int, float, bool)) and holds_name(child):
                    return True

        return False

    # An `if` the structurers already built keeps its test in the region, not
    # in a terminator, so a bare `if (r5)` is only visible through `root`. It
    # is read just before the region's first block.
    events = [
        (instr.address, 1, [instr.value, instr.statement, instr.terminator], instr.dest_reg)
        for block in cfg.blocks if not any(block is ignored for ignored in ignore_blocks)
        for instr in block.instructions if instr.address > after_address
    ]

    if root is not None:
        collector = _RegionCollector()
        collector.visit(root)

        for region in collector.regions:
            condition = getattr(region, "condition", None)
            covered = region.covered_blocks if condition is not None else None

            if covered:
                start = min(block.address for block in covered)

                if start > after_address:
                    events.append((start - 0.5, 0, [condition], None))

    for _, _, held_nodes, dest_reg in sorted(events, key=lambda event: event[:2]):
        for held in held_nodes:
            if held is not None and holds_name(held):
                return True

        if dest_reg == register:
            return False

    return False


def reclaim_unfolded_definition(cfg, root, last, arm_result, *, ignore_blocks, ignore_regions) -> None:
    """The same stale flag as in `reclaim_definition`, for a merge the fold
    passes LEFT as an `if`: `rN = a; if (!a) { ...; rN = b }`.

    The `if`'s condition inlines `a` and flags `rN = a` as used, so it is not
    printed - yet later code reads `rN` by name, and on the path that skips
    the `if` nothing assigned it. Only acted on when such a by-name read
    exists (otherwise the assignment really is dead) and the arm's result was
    not itself consumed inline. "Such a read" means one that follows the arm in
    bytecode order with no write to the register in between.
    """
    if not last.definition_used or arm_result.definition_used:
        return

    if not _reads_register_by_name(cfg, last.dest_reg, arm_result.address):
        return

    reclaim_definition(
        cfg, root, last, last.value, arm_result,
        ignore_blocks=ignore_blocks, ignore_regions=ignore_regions,
    )
