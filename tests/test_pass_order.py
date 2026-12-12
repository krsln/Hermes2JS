"""F-384: the order of the passes in `StructuralAnalyzer.build` is pinned by `PASS_ORDER`, the data next to it."""

from __future__ import annotations

import ast
import inspect
import textwrap

from hermes_decompiler.backend.transforms import StructuralAnalyzer as _package_export
from hermes_decompiler.backend.transforms.StructuralAnalyzer import LAST_PASS, PASS_ORDER

# The package re-exports the class under the module's name.
_ANALYZER = _package_export


def _run_sequence() -> list[str]:
    """The passes `build` runs, in the order it writes them: every `Name(...).run()` statement of the stages (stage 3 is four methods)."""
    names: list[str] = []

    for stage in (
        _ANALYZER._run_cfg_passes,
        _ANALYZER._run_structurers,
        _ANALYZER._fold_expression_passes,
        _ANALYZER._run_loop_passes,
        _ANALYZER._run_value_passes,
        _ANALYZER._run_cleanup_passes,
    ):
        tree = ast.parse(textwrap.dedent(inspect.getsource(stage)))
        found: list[tuple[int, str]] = []

        for node in ast.walk(tree):
            call = node.value if isinstance(node, (ast.Expr, ast.Assign)) else None

            if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "run"
                    and isinstance(call.func.value, ast.Call)
                    and isinstance(call.func.value.func, ast.Name)
            ):
                found.append((node.lineno, call.func.value.func.id))

        names += [name for _, name in sorted(found)]

    return names


def test_the_run_sequence_is_read_from_build():
    sequence = _run_sequence()

    assert len(sequence) >= 35
    assert sequence[:2] == ["RedundantRestoreCfgPass", "ValueConditionFoldCfgPass"]
    assert len(set(sequence)) == len(sequence), "a pass runs twice"


def test_every_pair_of_pass_order_names_passes_build_runs():
    sequence = set(_run_sequence())
    unknown = {name for earlier, later, _ in PASS_ORDER for name in (earlier, later) if name not in sequence}

    assert not unknown, f"PASS_ORDER names passes `build` does not run (renamed or removed?): {sorted(unknown)}"


def test_build_runs_the_passes_in_the_order_pass_order_requires():
    position = {name: index for index, name in enumerate(_run_sequence())}
    broken = [
        f"{earlier} must run before {later}: {why}"
        for earlier, later, why in PASS_ORDER
        if position[earlier] >= position[later]
    ]

    assert not broken, "\n".join(broken)


def test_the_naming_pass_runs_last():
    assert _run_sequence()[-1] == LAST_PASS


def test_a_pair_that_is_reversed_is_reported():
    """The check itself: with two passes swapped in the sequence, the pairs that name them fail."""
    sequence = _run_sequence()
    a, b = sequence.index("EmptyIfArmRegionPass"), sequence.index("NestedIfMergeRegionPass")
    sequence[a], sequence[b] = sequence[b], sequence[a]
    position = {name: index for index, name in enumerate(sequence)}

    assert any(position[earlier] >= position[later] for earlier, later, _ in PASS_ORDER)


def test_no_stage_of_build_is_an_oversized_function():
    """F-383: stage 3 was one 172-line method; it is four, and no stage is longer than 80 lines."""
    for name in ("_run_cfg_passes", "_run_structurers", "_run_region_passes", "_fold_expression_passes",
                 "_run_loop_passes", "_run_value_passes", "_run_cleanup_passes"):
        assert len(inspect.getsource(getattr(_ANALYZER, name)).splitlines()) <= 80, name


def test_conditional_expression_fold_is_not_an_oversized_function():
    """F-383: `ConditionalExpressionRegionPass._try_fold` was 139 lines; the fold itself is its own method."""
    from hermes_decompiler.backend.transforms.region_passes.ConditionalExpressionRegionPass import (
        ConditionalExpressionRegionPass,
    )

    for name in ("_try_fold", "_fold_into_ternary"):
        assert len(inspect.getsource(getattr(ConditionalExpressionRegionPass, name)).splitlines()) <= 100, name


def test_loop_condition_extraction_is_split_by_step():
    """F-383: `LoopConditionRegionPass._extract` was 131 lines; each of its four steps is a method of its own."""
    from hermes_decompiler.backend.transforms.region_passes.LoopConditionRegionPass import LoopConditionRegionPass

    for name in ("_extract", "_extract_self_loop", "_try_guarded_latch", "_try_top_tested",
                 "_extract_bottom_tested_fallback"):
        assert len(inspect.getsource(getattr(LoopConditionRegionPass, name)).splitlines()) <= 60, name


def test_generator_fold_is_split_into_helpers():
    """F-383: `GeneratorStateMachineRegionPass._try_fold_at` was 195 lines; four steps are methods of their own."""
    from hermes_decompiler.backend.transforms.region_passes.GeneratorStateMachineRegionPass import (
        GeneratorStateMachineRegionPass,
    )

    def size(name):
        return len(inspect.getsource(getattr(GeneratorStateMachineRegionPass, name)).splitlines())

    assert size("_try_fold_at") <= 120
    for name in ("_leading_yield_block", "_resumed_value_is_read", "_repoint_resumed_placeholder", "_rebuild_children"):
        assert size(name) <= 40, name


def test_arm_join_test_is_split_by_shape():
    """F-383: `_DominanceIfBuilder._arm_joins_the_target` was one 131-line `or` of twelve clauses; they are three methods."""
    from hermes_decompiler.backend.transforms.structurers.if_structurer._dominance_builder import _DominanceIfBuilder

    for name in ("_arm_joins_the_target", "_arm_joins_by_its_own_exit", "_arm_joins_a_returning_target",
                 "_arm_joins_after_private_returns"):
        assert len(inspect.getsource(getattr(_DominanceIfBuilder, name)).splitlines()) <= 60, name


def test_residual_conditional_absorption_is_split_into_steps():
    """F-383: `_CompoundConditionFolder._absorb_residual_conditional` was 125 lines; building the `if` and folding
    the arm are methods of their own."""
    from hermes_decompiler.backend.transforms.structurers.if_structurer._compound_folder import (
        _CompoundConditionFolder,
    )

    def size(name):
        return len(inspect.getsource(getattr(_CompoundConditionFolder, name)).splitlines())

    assert size("_absorb_residual_conditional") <= 100
    for name in ("_residual_block_and_branch", "_replace_with_negated_if", "_fold_inside_built_arm"):
        assert size(name) <= 40, name


def test_and_or_cascade_fold_is_split_into_steps():
    """F-383: `_CompoundConditionFolder._try_fold_and_or_cascade` was 123 lines; finding the `BOTH` body and
    rewriting the cascade are methods of their own."""
    from hermes_decompiler.backend.transforms.structurers.if_structurer._compound_folder import (
        _CompoundConditionFolder,
    )

    for name in ("_try_fold_and_or_cascade", "_both_body_and_second_conjunct", "_rewrite_as_cascade"):
        assert len(inspect.getsource(getattr(_CompoundConditionFolder, name)).splitlines()) <= 70, name


def test_bottom_tested_classification_is_split_into_steps():
    """F-383: `LoopConditionRegionPass._classify_bottom_tested` was 156 lines; settling the `for` reading and
    falling back to `do-while` are methods of their own."""
    from hermes_decompiler.backend.transforms.region_passes.LoopConditionRegionPass import (
        LoopConditionRegionPass,
    )

    size = lambda name: len(inspect.getsource(getattr(LoopConditionRegionPass, name)).splitlines())  # noqa: E731
    assert size("_classify_bottom_tested") <= 110
    assert size("_settle_as_for") <= 50
    assert size("_demote_to_do_while") <= 20


def test_array_destructuring_parse_is_split_into_steps():
    """F-383: `ArrayDestructuringCfgPass._parse` was 212 lines; the opening (head shape checks and element 1)
    is `_parse_opening`, and the element loop stays in `_parse`."""
    from hermes_decompiler.backend.transforms.cfg_passes.ArrayDestructuringCfgPass import (
        ArrayDestructuringCfgPass,
    )

    for name in ("_parse", "_parse_opening"):
        assert len(inspect.getsource(getattr(ArrayDestructuringCfgPass, name)).splitlines()) <= 125, name


def test_array_destructuring_object_target_is_split_into_steps():
    """F-383: `ArrayDestructuringCfgPass._parse_object_target` was 129 lines; the plain-store element is
    `_parse_plain_store_target`."""
    from hermes_decompiler.backend.transforms.cfg_passes.ArrayDestructuringCfgPass import (
        ArrayDestructuringCfgPass,
    )

    assert len(inspect.getsource(ArrayDestructuringCfgPass._parse_object_target).splitlines()) <= 105
    assert len(inspect.getsource(ArrayDestructuringCfgPass._parse_plain_store_target).splitlines()) <= 45
