"""A value a `for-of` inside another loop builds is what `return` gives, not the value it started with (F-449).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(version: int, function_id: int) -> str:
    hasm = (_DATA / f"return_after_for_of_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    return " ".join(code.split())


def test_a_sum_built_inside_a_for_is_returned():
    # function a(n) { var t = 0; for (var i = 0; i < n; i++) { for (var x of [1,2,3]) { t += x; } } return t; }
    code = _decompile(99, 1)

    assert code.endswith("return r0; }")
    assert "return 0;" not in code


def test_a_sum_built_inside_a_for_of_is_returned():
    # function c(a) { var t = 0; for (var y of a) { for (var x of a) { t += x * y; } } return t; }
    code = _decompile(96, 3)

    assert code.endswith("return r0; }")


def test_a_flag_set_inside_is_returned():
    # function a(n) { var found = false; for (var i = 0; i < n; i++) { for (var x of [1,2,3]) {
    #     if (x === i) found = true; } } return found; }
    code = _decompile(98, 1)

    assert "return false;" not in code
