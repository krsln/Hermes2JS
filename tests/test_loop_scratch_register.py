"""A `for` header only for a loop variable: a temporary that the latch tests stays in a `do ... while` (F-462).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, 2, strict=False), verbose=False, raw=False)


@pytest.mark.parametrize("version", [96, 99])
def test_a_do_while_whose_register_first_holds_the_separator_is_not_a_for(version: int):
    # function g2(s, D) { var shape = D; var parts = s.split(","); var n = 0;
    #     do { var x = parts.shift(); if (x === "circle") { shape = x; continue; } n++; } while (parts.length > 0);
    #     return [shape, n]; }
    code = _decompile(f"scratch_latch_register_{version}_2")

    assert "for (" not in code
    assert "do {" in code and ".length > 0);" in code


def test_a_while_whose_register_first_holds_a_parameter_is_not_a_for():
    # function f2(s, D) { var shape = D; var parts = s.split(","); var n = 0;
    #     while (parts.length > 0) { var x = parts.shift(); if (x == null) break; var y = x.toLowerCase().trim();
    #         if (y === "circle" || y === "ellipse") { shape = y; n++; continue; } n += 100; }
    #     return [shape, n]; }
    code = _decompile("scratch_latch_register_while_99_2")

    assert "for (" not in code
    assert code.index("if (r14.length > 0) {") < code.index("do {") < code.index("} while (r14.length > 0);")
