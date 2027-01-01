"""The first read of an arm's `Mov`ed parameter after the join names the register (F-440).

With a second read the arm's write stays printed (`r1 = param2`), and the first read printed `param2`, which is
wrong on the path that skipped the arm. The sections are compiled with hermesc 96 from the sources quoted above
each test.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


@pytest.mark.parametrize(("name", "function_id", "expected"), [
    # function k(a, o) { var n = "d"; if (a) n = o; var u = [n]; u.push(n); return u.join("|") + n; }
    ("first_read_after_join_96_1", 1, "r3 = [r1];"),
    # function a(c, o) { var n = "d"; if (c) n = o; var z = []; var u = n + "?"; z.push(n); return [u, z]; }
    ("first_read_after_join_96_2", 1, 'r0 = [r3 + "?", r1];'),
    # function j(c, o) { var n = "d"; if (c) n = o; var z = []; var u = [o, n]; z.push(n); return [u, z]; }
    # `o` is still the parameter; only `n` is the register.
    ("first_read_after_join_96_3", 9, "r2 = [param2, r3];"),
])
def test_the_first_reader_takes_the_register(name, function_id, expected):
    assert expected in _decompile(name, function_id)
