"""A second read of a value behind `||`, `??` or a default prints the whole fold, not the arm's value (F-412).

`const x = a || 7; return [x, b, x];` printed `[param1 || 7, param2, 7]`: the second read got a copy of the arm's
literal, and the fold that runs later finds its readers by identity. The sections are compiled with hermesc from the
sources quoted above each case.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


@pytest.mark.parametrize(
    "name, function_id, expected",
    [
        # function or1(a, b) { const x = a || 7; return [x, b, x]; }
        ("join_reread_or_96_1", 1, "[param1 || 7, param2, param1 || 7]"),
        # function def1(v) { let x = v; if (x === undefined) x = 3; return [x, x + 1]; }
        (
            "join_reread_undefined_default_96_2", 2,
            "[param1 !== undefined ? param1 : 3, (param1 !== undefined ? param1 : 3) + 1]",
        ),
        # function nul(a) { const x = a ?? 7; return [x, x + 1]; }
        ("join_reread_nullish_99_5", 5, "[param1 != null ? param1 : 7, (param1 != null ? param1 : 7) + 1]"),
        # function par(a, b) { const x = a || b; return [x, 1, x]; }
        ("join_reread_parameter_96_3", 3, "[param1 ? param1 : param2, 1, param1 ? param1 : param2]"),
    ],
)
def test_a_second_read_after_the_join_prints_the_fold(name, function_id, expected):
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    assert expected in code


def test_a_default_read_again_is_not_taken_for_a_true_literal():
    # 98/6275 `HeaderBackButton` (`truncatedLabel = "Back"`): the later reads printed `"Back"`, and the
    # `truncatedLabel && <Text>` test then folded away as a test of a true literal.
    hasm = (_DATA / "HeaderBackButton_98_6275.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, 6275, strict=False), verbose=False, raw=False)
    label = 'param1.truncatedLabel !== undefined ? param1.truncatedLabel : "Back"'

    assert f"if ({label}) {{" in code
    assert f'"onLayout": onLayout, "children": {label} }};' in code
