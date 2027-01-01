"""A long way out of a loop stays inside the loop, in front of its `break` (F-460).

The blocks of the way out are not on the loop's cycle. They were moved back into the loop only up to 60 of them; a
longer body stayed behind the loop, where it also ran when the loop ran out.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# function f(t) { var n = 0; var s = 0; while (t.length > 0) { var x = t.shift(); if (x === -1) {
#     if (t.length === 0) return null; var v = t.shift();
#     if (v > 1) { s += 1; } if (v > 2) { s += 2; } ... if (v > 35) { s += 35; } break; } n += x; }
#     return [n, s, t.length]; }


@pytest.mark.parametrize("version", [96, 99])
def test_the_long_way_out_is_not_run_when_the_loop_runs_out(version):
    hasm = (_DATA / f"long_break_body_{version}_1.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, 1, strict=False), verbose=False, raw=False)
    code = " ".join(code.split())

    test_of_the_loop = code.index("} while (")
    assert code.index("return null") < test_of_the_loop
    assert code.index("> 35") < code.index("break;") < test_of_the_loop
