"""What is copied in front of a `for-in`'s next name is also copied on the pass that finds none (F-446).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(version: int, function_id: int) -> str:
    hasm = (_DATA / f"for_in_last_pass_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    return " ".join(code.split())


def test_the_value_returned_is_the_one_after_the_last_pass():
    # function a(o) { var t = 0; for (var k in o) { t += o[k]; } return t; }
    code = _decompile(99, 1)

    assert "r4 = r10 + r9; r3 = r4; } return r3;" in code


def test_the_copy_is_made_in_front_of_a_continue_too():
    # function a(o) { var t = 0; for (var k in o) { if (k === "x") continue; t += o[k]; } return t; }
    code = _decompile(96, 1)

    assert code.count("continue;") == 1
    assert "r0 = r1; continue;" in code


def test_a_break_keeps_its_own_value():
    # function b(o) { var t = 0; for (var k in o) { if (k === "y") break; t += o[k]; } return t; }
    code = _decompile(98, 2)

    assert "break;" in code
    assert "r3 = r4; } return r3;" in code
