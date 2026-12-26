"""A `switch` is a merge like an `if`: what one `case` writes is not what the code after it reads (F-430).

The repair of merged writes looked at `if` arms only, so once a chain of tests had become a `switch`, the code after it
kept the value of one arm. The sections are compiled with hermesc 96 from the sources quoted above each test.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_the_code_after_a_switch_reads_the_register_one_case_wrote():
    # function neg(x, g) { var d = -1; if (x === d) return 0; if (x === 5) d = 1; return x + d; }
    code = _decompile("switch_arm_write_96_1", 1)

    assert "    r0 = -1;\n    switch (param1) {\n" in code
    assert "            r0 = 1;\n" in code
    assert "    return param1 + r0;\n" in code


def test_the_default_of_a_switch_without_a_default_arm_prints_before_it():
    # function sw(x, g) { var d = -1; if (x === d) return 0; switch (x) { case 5: d = 1; break; case 0: d = 2; break;
    # case "k": d = 3; } return d; }
    code = _decompile("switch_default_96_2", 2)

    assert "    r0 = -1;\n    switch (param1) {\n" in code
    assert "    return r0;\n" in code


def test_a_ternary_folded_inside_a_case_stays_there():
    # function cond(x, g) { var d = -1; switch (x) { case -1: return 0; case 5: if (g) d = 1; break;
    # case 6: d = g ? 2 : 3; break; } return x + d; }
    code = _decompile("switch_arm_ternary_96_20", 20)

    assert "            r0 = !param2 ? -1 : 1;\n" in code
    assert "    return param1 + r0;\n" in code
