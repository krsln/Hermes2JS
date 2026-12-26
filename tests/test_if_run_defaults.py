"""The value a register had before a run of plain `if`s is what is left when none of their arms runs (F-434).

The sections are compiled with hermesc 96 from the sources quoted above each test.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_a_run_of_ifs_keeps_the_value_from_before_the_first_one():
    # function plain(x) { var d = 1; if (x === 1) d = 2; if (x === 3) d = 4; if (x === 5) d = 6; return d; }
    code = _decompile("if_run_default_96_1", 1)

    assert "    r0 = 1;\n    if (param1 === 1) {\n" in code


def test_a_default_that_only_a_relational_test_consumed_prints_too():
    # function neq(x) { var d = 1; if (x > 1) d = 2; if (x > 3) d = 4; if (x > 5) d = 6; return d; }
    code = _decompile("if_run_default_96_4", 4)

    assert "    r0 = 1;\n    if (param1 > 1) {\n" in code
