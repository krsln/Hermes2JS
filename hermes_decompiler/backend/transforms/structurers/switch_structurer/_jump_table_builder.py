from __future__ import annotations

from typing import Any

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import SequenceRegion, SwitchCase, SwitchRegion
from hermes_decompiler.core.Exceptions import StructurerInvariantError
from hermes_decompiler.ir.expressions import NumericLiteral, StringLiteral
from hermes_decompiler.ir.terminators import TerminatorJump, TerminatorSwitch
from ._predicates import is_transparent


class _JumpTableSwitchBuilder:
    """Builds a SwitchRegion from a raw jump-table terminator.

    Reads a BasicBlock's TerminatorSwitch (a SwitchImm / UIntSwitchImm
    jump table) directly - the dense-switch shape Hermes compiles to,
    untouched by IfStructurer (which only consumes
    TerminatorConditionalBranch).

    Sibling to `_ComparisonChainSwitchBuilder`, not a fallback for it:
    Hermes emits exactly one of the two shapes per switch, never both,
    so `SwitchStructurer` tries both builders per candidate item but
    only one can ever match.
    """

    def __init__(self, graph, cfg) -> None:
        self.graph = graph
        self.cfg = cfg

    def _shared_tail_item(self, region, header, resolved, default_item, target_of, default_block=None) -> Any:
        """The code behind the switch, when no post-dominator names it (98/2632).

        A `default:` that can `throw` leaves the header without an immediate post-dominator, so the join
        looked like one more case body (`case 3: case 4: ... <the code after the switch>`) and the other arms
        ended in a `break` that skipped it. The join is the LAST item of the layout, a jump table target, and
        the other arms (at least two of them, the default counting) all jump into it from their own blocks."""
        items = [item for _, item in resolved]

        if default_item is not None:
            items.append(default_item)

        try:
            positions = {id(i): region.children.index(i) for i in items}
        except ValueError:
            return None

        if len(items) < 3:
            return None

        last = max(items, key=lambda i: positions[id(i)])

        if last is default_item and default_block is not None:
            # The default target IS the code behind the switch (98/2672: `UIntSwitchImm` whose default is the
            # test the other arms jump to): nothing follows it, so no arm of the layout is a `default:`.
            entry = default_block
        elif last is default_item or id(last) not in target_of:
            return None
        else:
            entry = target_of[id(last)]

        first_index = min(positions.values())
        last_index = positions[id(last)]
        jumpers = 0

        for item in region.children[first_index:last_index]:
            blocks = [item] if isinstance(item, BasicBlock) else list(getattr(item, "covered_blocks", ()))

            if any(entry in block.successors for block in blocks):
                jumpers += 1

        return last if jumpers >= 2 else None

    @staticmethod
    def _jumps_out_cleanly(body, default_block) -> bool:
        """The body's LAST block ends in the plain jump to `default_block` (the one `RedundantJumpRegionPass` drops
        once the case is printed in front of `default:`), and no other block of the body reaches it."""
        children = body.children

        if not children or not isinstance(children[-1], BasicBlock):
            return False

        last = children[-1]

        if not (isinstance(last.terminator, TerminatorJump) and last.terminator.target == default_block.address):
            return False

        return not any(
            default_block in block.successors for block in body.covered_blocks if block is not last
        )

    def _resolve_targets(self, region, header, switch_term, address_to_block) -> tuple[Any, Any] | None:
        """Each case group (values sharing a target) with the region item that covers its target block.

        Returns `(resolved, target_of)`, or None when a target has no block or no item of its own."""
        groups: dict[int, list[int | str]] = {}

        for value, target in switch_term.case_map.items():

            if target == switch_term.default_target:
                continue

            groups.setdefault(target, []).append(value)

        resolved: list[tuple[list[int | str], object]] = []
        target_of: dict[int, BasicBlock] = {}

        for target, values in groups.items():

            target_block = address_to_block.get(target)

            if target_block is None:
                return None

            item = self.graph.find_covering_item(region, target_block)

            if item is None or item is header:
                return None

            resolved.append((sorted(values), item))
            target_of[id(item)] = target_block

        return resolved, target_of

    def _resolve_default(self, region, switch_term, address_to_block) -> tuple[Any, Any]:
        """The item and block of the `default:` target, `(None, None)` when there is none."""
        default_item = None
        default_block = None

        # `is not None`, not truthiness: a default target at address 0
        # is a legitimate address, not "no default".
        if switch_term.default_target is not None:

            default_block = address_to_block.get(switch_term.default_target)

            if default_block is not None:
                default_item = self.graph.find_covering_item(region, default_block)

                if default_item is None:
                    # an `if` already built from the default's code: its test block is only its `source_block`
                    default_item = next(
                        (i for i in region.children if getattr(i, "source_block", None) is default_block), None)

        return default_item, default_block

    def _resolve_merge(self, region, header, resolved, default_item, target_of, default_block) -> tuple[Any, Any]:
        """The item behind the switch and the child index where the arms end (the end of the region without one)."""
        end_boundary = len(region.children)
        merge_item = None

        if self.cfg.post_dominator_tree is not None:

            merge_block = self.cfg.post_dominator_tree.immediate_post_dominator(header)

            if merge_block is not None:

                merge_item = self.graph.find_covering_item(region, merge_block)

                if merge_item is None:
                    # an `if` already built from the code behind the switch is covered by its two arms,
                    # its own test block (the merge) is only its `source_block` (98/2140)
                    merge_item = next((i for i in region.children if getattr(i, "source_block", None) is merge_block),
                                      None)

                if merge_item is not None:
                    end_boundary = region.children.index(merge_item)

        if merge_item is None:
            merge_item = self._shared_tail_item(region, header, resolved, default_item, target_of, default_block)

            if merge_item is not None:
                end_boundary = region.children.index(merge_item)

        return merge_item, end_boundary

    @staticmethod
    def _flows_into(body, entry) -> bool:
        return any(entry in block.successors for block in body.covered_blocks)

    @staticmethod
    def _make_case(values, item, falls, bodies, target_of) -> SwitchCase:
        tests = [StringLiteral(value=v) if isinstance(v, str) else NumericLiteral(value=v) for v in values]
        return SwitchCase(tests, bodies[id(item)], falls_through=falls, entry_address=target_of[id(item)].address)

    def _arrange_cases(self, resolved, ordered_items, item_index, bodies, target_of, default_item, default_block) -> Any:
        """The cases in print order as `(values, item, falls_through)`."""
        # A body whose code flows into the NEXT case's entry (`case 5: if (!a) f(); case 6: g()`) must
        # not print a `break`; only when that next case is printed right after it (the default goes last).
        next_item = {id(i): ordered_items[n + 1] for n, i in enumerate(ordered_items[:-1])}
        case_ids = {id(i) for _, i in resolved}

        cases = []
        falls_into_next = set()

        for values, item in sorted(resolved, key=lambda r: item_index[id(r[1])]):
            following = next_item.get(id(item))
            falls = (
                    following is not None
                    and id(following) in case_ids
                    and self._flows_into(bodies[id(item)], target_of[id(following)])
            ) or (
                    following is not None
                    and following is default_item
                    and default_block is not None
                    and self._flows_into(bodies[id(item)], default_block)
            )
            if falls:
                falls_into_next.add(id(item))
            cases.append((values, item, falls))

        # A case whose code runs on into `default:` from the middle of the layout (99/2738: `case 7: detach(); //
        # falls into default: traverse()`) is printed right before `default:`, which is printed last. Only when
        # nothing else flows into that case or into `default:` by the layout, and one case does it.
        into_default = []

        if default_item is not None and default_block is not None:
            into_default = [
                n for n, (_, item, falls) in enumerate(cases)
                if not falls and self._flows_into(bodies[id(item)], default_block)
            ]

        if len(into_default) == 1:
            n = into_default[0]
            values, item, _ = cases[n]
            previous_falls = n > 0 and cases[n - 1][2]
            default_reached_by_layout = len(ordered_items) > 1 and id(ordered_items[-2]) in falls_into_next

            if not previous_falls and not default_reached_by_layout and self._jumps_out_cleanly(
                    bodies[id(item)], default_block):
                cases.append((values, item, True))
                del cases[n]

        return cases

    def try_build(self, region: SequenceRegion, header: BasicBlock) -> bool:
        """Try to fold `header`'s jump table into a SwitchRegion in place.

        Case labels sharing a target address are grouped into one
        SwitchCase. A value whose target equals default_target is
        omitted from the explicit case list, since it already falls
        under `default:`.

        Each case/default body spans the contiguous run of
        region.children from that target's item up to the next
        case/default item, the header's immediate post-dominator, or
        the end of the region. Returns False on any layout that can't
        be resolved cleanly; the raw TerminatorSwitch block remains a
        valid unstructured fallback.
        """

        switch_term = header.terminator
        if not isinstance(switch_term, TerminatorSwitch):
            raise StructurerInvariantError(
                f"expected header block to end in TerminatorSwitch, got {type(switch_term).__name__}"
            )

        try:
            header_index = region.children.index(header)
        except ValueError:
            return False

        address_to_block = {b.address: b for b in self.cfg.blocks}

        targets = self._resolve_targets(region, header, switch_term, address_to_block)

        if targets is None:
            return False

        resolved, target_of = targets
        default_item, default_block = self._resolve_default(region, switch_term, address_to_block)
        merge_item, end_boundary = self._resolve_merge(
            region, header, resolved, default_item, target_of, default_block)

        if default_item is not None and default_item is merge_item:
            # no `default:` arm: the default jumps straight to the code behind the switch
            default_item = None

        # Values that jump straight to the code behind the switch are `case x: break;` (98/2151: colour
        # names with nothing to do), not a body of their own.
        empty_cases = [values for values, item in resolved if merge_item is not None and item is merge_item]

        if empty_cases:
            resolved = [r for r in resolved if r[1] is not merge_item]

        all_items: list[Any] = [item for _, item in resolved]

        if default_item is not None:
            all_items.append(default_item)

        if not all_items:
            return False

        if len(set(id(i) for i in all_items)) != len(all_items):
            # Distinct case groups resolved to the same top-level item -
            # cannot split further without guessing ownership.
            return False

        try:
            item_index = {id(i): region.children.index(i) for i in all_items}
        except ValueError:
            return False

        ordered_items = sorted(all_items, key=lambda i: item_index[id(i)])

        boundaries = [item_index[id(i)] for i in ordered_items] + [end_boundary]

        bodies: dict[int, SequenceRegion] = {}

        for position, item in enumerate(ordered_items):
            start = boundaries[position]
            stop = boundaries[position + 1]

            if stop <= start:
                return False

            body_items = region.children[start:stop]
            body = SequenceRegion()
            self.graph.transfer(body_items, body)
            bodies[id(item)] = body

        switch_region = SwitchRegion(switch_term.selector)

        cases = self._arrange_cases(resolved, ordered_items, item_index, bodies, target_of, default_item, default_block)

        for values, item, falls in cases:
            switch_region.add_case(self._make_case(values, item, falls, bodies, target_of))

        for values in empty_cases:
            switch_region.add_case(SwitchCase(
                [StringLiteral(value=v) if isinstance(v, str) else NumericLiteral(value=v) for v in values],
                SequenceRegion(), falls_through=False,
            ))

        if default_item is not None:
            switch_region.default_body = bodies[id(default_item)]
            switch_region.default_entry_address = default_block.address if default_block is not None else None

        del region.children[header_index:end_boundary]

        # The dispatch block may also set things up for the arms
        # (`r5 = getParentEnvironment(0)` ahead of the selector): keep what prints.
        if header.instructions and header.instructions[-1].terminator is switch_term:
            header.instructions.pop()
            header.terminator = None

            if not is_transparent(header):
                region.children.insert(header_index, header)
                header_index += 1

        region.children.insert(header_index, switch_region)
        switch_region.parent = region
        region.invalidate_coverage()

        return True
