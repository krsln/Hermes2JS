"""A `break` that leaves a loop from inside a `switch` names the loop (F-453).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# 99/1: function a(n) { var s = 0; var i = 0; while (i < n) { if (i === 1) { i++; continue; }
#     if (i === 3) { i += 2; continue; } if (i > 5) break; s += i; i++; } return [s, i]; }
# 96/5: function e(n) { var s = 0; for (var i = 0; i < n; i++) { if (i === 1) { s += 10; }
#     else if (i === 3) { if (s > 0) break; } else if (i === 4) { s += 40; } s += 1; } return [s, i]; }
# 98/7: function g(a) { var s = 0; var i = 0; do { var x = a[i]; if (x === 1) { s += 10; } else if (x === 2) {
#     s += 20; } else if (x === 9) { break; } else if (x) { s += x; } i++; } while (i < a.length); return [s, i]; }


@pytest.mark.parametrize("version, function_id", [(99, 1), (96, 5), (98, 7)])
def test_the_break_leaves_the_loop(version, function_id):
    hasm = (_DATA / f"loop_break_in_switch_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    code = " ".join(code.split())

    assert "switch (" in code
    assert "break loop_1;" in code
    assert "loop_1: " in code
