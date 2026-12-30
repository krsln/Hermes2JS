"""A loop is not printed with its test in the header when the value the first test reads is never printed (F-459).

The header of a `for` runs before the first pass. Here the register it reads was set in front of the loop by a value
that went into the entry guard, so nothing in the output assigned it.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _render(name: str, function_id: int) -> str:
    hasm = (_DATA / name).read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    return " ".join(code.split())


# function a(tokens) { var x = 0; while (tokens.length > 0) { var t = tokens.shift(); if (t === "a") { x += 10; }
#     x += 1; } return [x]; }   (the register of the length also takes `shift` and its result)
@pytest.mark.parametrize("version", [96, 99])
def test_a_reloaded_length_is_tested_after_the_body(version):
    code = _render(f"while_length_reload_{version}_1.hasm", 1)

    assert "for (; " not in code
    assert "} while (param1.length > 0);" in code


def test_the_register_of_the_guard_is_not_read_as_the_counter():
    # React Native 96 bundle, parseUrlencoded: the header's `r2` held the result of the guard's comparison
    code = _render("while_guard_register_reused_96_4114.hasm", 4114)

    assert "for (; " not in code
    assert "} while (r2 < param1.byteLength);" in code
