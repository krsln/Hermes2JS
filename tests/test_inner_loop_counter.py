"""What a nested loop or a `switch` reads of the counter keeps naming it (F-445, F-436).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(version: int, function_id: int) -> str:
    hasm = (_DATA / f"inner_loop_counter_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    return " ".join(code.split())


def test_the_bound_of_an_inner_loop_is_the_outer_counter():
    # function a(n) { var t = 0; for (var i = 0; i < n; i++) { for (var j = 0; j < i; j++) { t += j; } t += 1; }
    #                 return t; }
    code = _decompile(99, 1)

    assert "do { r0 = r0 + r1; r1 = r1 + 1; r2 = r0; } while (r1 < i);" in code


def test_a_switch_on_the_counter_names_it():
    # function a(x) { var d = 0; var s = 0; for (var i = 0; i < 4; i++) { switch (i) { case 0: d = x; break;
    #                 case 1: s += d; break; case 2: d = 5; break; default: s += d; } } return s; }
    code = _decompile(96, 1)

    assert "if (0 !== i) { switch (i) {" in code


def test_every_level_of_three_loops_reads_the_counter_above_it():
    # function f(n) { var t = 0; for (var i = 0; i < n; i++) { for (var j = 0; j < i; j++) {
    #                 for (var k = 0; k < j; k++) { t += k + i; } } } return t; }
    code = _decompile(98, 6)

    assert "for (j = 0; j < i; j++)" in code
    assert "r2 = r1 + i; r0 = r0 + r2; r1 = r1 + 1; r3 = r0; } while (r1 < j);" in code
