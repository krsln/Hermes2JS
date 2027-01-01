"""A later read of a value one arm may have replaced names the register (F-431, F-432).

The arm's write prints, so the register holds the arm's value or the earlier one; a second read printed the arm's
literal or name instead. The sections are compiled with hermesc 96 from the sources quoted above each test.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_a_binary_operand_reads_the_register():
    # function add(p, g) { var d = 5; if (p > d) return 0; if (p) d = p; return g ? g(d) + d : d; }
    code = _decompile("read_after_join_96_1", 1)

    assert "r0 = r1 + r2;" in code
    assert "r1 + param1" not in code


def test_a_read_after_two_defaults_reads_the_register():
    # function store(x, g) { var e = x === undefined ? true : x; if (e === undefined) e = true; var h = e;
    #                        return g ? [g(h), h] : [h]; }
    code = _decompile("read_after_join_96_2", 2)

    assert "[r3, r2]" in code
    assert "[r2]" in code
    assert "[true]" not in code


def test_an_array_element_reads_the_register():
    # function element(o) { var r = null; if (o) r = o; if (r && r.v) return [r, r.v, r]; return [r, r]; }
    code = _decompile("read_after_join_96_3", 3)

    assert "[r1, r1.v, r1]" in code
    assert "[r1, r1]" in code
