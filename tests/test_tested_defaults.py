"""A default that only a test consumed still prints when a later read names the register (F-429).

`var d = -1; if (x === d) return 0; if (c) d = 1; return x + d;` printed the test as `param1 === -1` and the sum as
`param1 + r0` with no `r0 = -1` above it. The `tested_default` sections of version 96 are compiled with hermesc from
the sources quoted above each case.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


@pytest.mark.parametrize(
    "name, function_id, default",
    [
        # function a(x, y, g) { var d = -1; if (x === d) return 0; if (y === "next") d = 1; return g(x + d); }
        ("tested_default_96_1", 1, "r0 = -1;"),
        # function i(p, q, g) { var d = 3; if (p === d) { g(p); } if (q) { d = 4; } return g(d); }
        ("tested_default_no_return_96_7", 7, "r1 = 3;"),
    ],
)
def test_a_default_a_test_consumed_prints_before_the_write_that_skips_it(name, function_id, default):
    code = _decompile(name, function_id)

    assert f"    {default}\n" in code
    assert code.index(default) < code.index("if (")


def test_a_folded_parameter_default_a_test_consumed_prints():
    # 99/6342 `useDeprecated`: the default is folded into a `?:` on the parameter load, and the write of the folded
    # arm, which no longer prints anywhere, must not be taken for it.
    code = _decompile("tested_default_folded_99_6342", 6342)

    assert "    r5 = param2 !== undefined ? param2 : true;\n" in code
