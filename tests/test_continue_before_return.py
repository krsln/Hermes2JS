"""A `continue` in a loop whose body also returns keeps the rest of the body (F-441).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(version: int, function_id: int) -> str:
    hasm = (_DATA / f"continue_before_return_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    return " ".join(code.split())


def test_the_rest_of_the_body_and_the_step_run_on_the_path_that_does_not_continue():
    # function d(n) { var i; var t = 0; for (i = 0; i < n; i++) { if (i === 1) continue;
    #                 if (i === 4) return "r" + i; t += i; } return [t, i]; }
    code = _decompile(98, 1)

    assert 'if (r3 !== 1) { if (r3 === 4) { r11 = "r"; return r11 + r3; } r2 = r4 + r3; } r1 = r3 + 1;' in code


def test_the_step_is_not_left_to_the_continue_path_of_a_counted_loop():
    # function e(n) { var t = 0; for (var i = 0; i < n; i++) { if (i === 1) continue;
    #                 if (i === 4) return "x"; t += 1; } return t; }
    code = _decompile(96, 2)

    assert 'if (i !== 1) { if (i === 4) { return "x"; } r7 = r8 + 1; } r2 = r7;' in code


def test_a_while_loop_keeps_the_sum_after_the_continue():
    # function g(a) { var t = 0; var i = 0; while (i < a) { i++; if (i === 2) continue;
    #                 if (i === 4) return -t; t += i; } return t; }
    code = _decompile(99, 4)

    assert "if (r4 !== 2) { if (r4 === 4) { return -r3; } r1 = r3 + r4; } r0 = r1;" in code
