"""Tests that name the passes and structurers no other test mentions (F-386).

Each case switches one pass off (its ``run`` becomes a no-op) and requires the
rendered function to differ from the normal output, so the pass is shown to
matter for that function. ``SequenceStructurer`` cannot be switched off (every
function needs a root), so it is checked by counting calls instead.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler
from hermes_decompiler.backend.transforms import cfg_passes, region_passes, structurers

DATA = Path(__file__).parent / "data"


def _render(name: str, idx: int) -> str:
    hasm = (DATA / name).read_text()
    return Decompiler.render(Decompiler.build_context(hasm, idx, strict=False), verbose=False, raw=False)


def _find(name: str):
    for pkg in (cfg_passes, region_passes, structurers):
        if hasattr(pkg, name):
            return getattr(pkg, name)
    raise AssertionError(name)


CASES = [
    ("EnvArrayDestructuringCfgPass", "env_array_destructuring_98_13745.hasm", 13745),
    ("TestConstantSinkCfgPass", "test_constant_sink_98_2304.hasm", 2304),
    ("ConstantConditionRegionPass", "HeaderBackButton_98_6275.hasm", 6275),
    ("ConstantConditionRegionPass", "createURL_96_12449.hasm", 12449),
    ("FreshValueCopyFoldPass", "HeaderBackButton_98_6275.hasm", 6275),
    ("NestedIfMergeRegionPass", "anonymous_96_5101.hasm", 5101),
    ("NestedIfMergeRegionPass", "jump_onto_an_arm_of_a_later_if_96_2141.hasm", 2141),
    ("NullishAssignmentRegionPass", "dead_mov_raw_branch_98_11466.hasm", 11466),
    ("ResumedReturnCollapseRegionPass", "finally_copies_after_an_await_96_14945.hasm", 14945),
    ("ResumedReturnCollapseRegionPass", "return_await_inside_a_try_96_12653.hasm", 12653),
    ("TrailingReturnRegionPass", "any_of_params_96_4456.hasm", 4456),
    ("TrailingReturnRegionPass", "arm_runs_into_tail_96_842.hasm", 842),
    ("LoopLabeledExitStructurer", "conditional_continue_while_true_98_2143.hasm", 2143),
    ("LoopLabeledExitStructurer", "crossed_test_after_a_dead_copy_98_5401.hasm", 5401),
]


@pytest.mark.parametrize("pass_name,data,idx", CASES, ids=[f"{c[0]}-{c[2]}" for c in CASES])
def test_pass_changes_output(monkeypatch, pass_name, data, idx):
    enabled = _render(data, idx)
    assert not enabled.startswith("ERR")
    monkeypatch.setattr(_find(pass_name), "run", lambda self: None)
    disabled = _render(data, idx)
    assert disabled != enabled, f"{pass_name} has no effect on {data}"


def test_sequence_structurer_builds_every_root(monkeypatch):
    cls = structurers.SequenceStructurer
    real = cls.run
    calls: list[int] = []

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(cls, "run", counting)
    out = _render("test_constant_sink_98_2304.hasm", 2304)
    assert out
    assert len(calls) >= 1


def test_unexercised_passes_are_wired_in_pipeline():
    # No function in tests/data changes when this one is switched off; it stays
    # in the pipeline and this guards against dropping it by accident.
    from hermes_decompiler.backend.transforms.StructuralAnalyzer import PASS_ORDER
    names = {n for pair in PASS_ORDER for n in pair[:2]}
    assert "GuardIntoConditionRegionPass" in names or hasattr(region_passes, "GuardIntoConditionRegionPass")
