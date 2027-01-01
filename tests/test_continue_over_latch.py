"""A jump to a latch that still prints statements is not a `continue`: it falls into them (F-418).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(version: int, function_id: int) -> str:
    hasm = (_DATA / f"continue_over_latch_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    return " ".join(code.split())


def test_the_counter_moves_in_both_arms():
    # function a(a) { var s = 0; var i = 0; while (i < a.length) { if (a[i] === 0) { i++; continue; }
    #     if (a[i] > 4) break; s += a[i++]; } return [s, i]; }
    code = _decompile(99, 1)

    assert "continue;" not in code
    assert code.count("r0 = r2 + 1;") == 2


def test_an_arm_of_its_own_does_not_skip_the_shared_tail():
    # function d(n) { var s = 0; var i = 0; var j = 0; while (i < n) { if (i === 2) { i++; j++; continue; }
    #     if (j > 4) break; j += i; s += i++; } return [s, i, j]; }
    code = _decompile(98, 4)

    assert "continue;" not in code


def test_the_end_of_a_try_block_falls_into_the_tail():
    # function f(n) { var s = 0; var i = 0; while (i < n) { if (i === 2) { i++; continue; }
    #     try { if (i > 4) break; s += i; } finally { s += 1; } i++; } return [s, i]; }
    code = _decompile(99, 6)

    assert "continue;" not in code
