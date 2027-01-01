"""Every value an arm writes keeps its condition where it is read behind the `if` (F-471).

`var t = y; var u = x; if (!c) { t = x + 10; u = y; }`: the ternary fold made `u` into `c ? x : y` and deleted the
arm, while the reader behind the `if` already held `x + 10`, which it then read on both ways. With `u = t * 2` the
repair of `t` also renamed the `t` inside the reader's copy of `u`, whose own write then never printed.

Each fixture is the function as `hermesc` compiled it; the printed function is run with `node`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# fixture name -> function id, function name, its value with the arm not taken and taken (arguments: c, 1, 2)
_CASES = {
    # var t = y; var u = x; if (!c) { t = x + 10; u = y; } return [t, u];
    "second_write_behind_join_96_1": (1, "f", "[2,1]", "[11,2]"),
    # var t = y; var u = x; if (!c) { u = y; t = x + 10; } return [t, u];
    "second_write_behind_join_99_1": (1, "f1", "[2,1]", "[11,2]"),
    # var t = y; var u = x; if (!c) { t = x + 10; u = t * 2; } return [t, u];
    "second_write_behind_join_99_8": (8, "f8", "[2,1]", "[11,22]"),
    # var t = y; var u = x; var v = 0; if (!c) { t = x + 10; u = t * 2; v = u - t; } return [t, u, v];
    "second_write_behind_join_98_15": (15, "k1", "[2,1,0]", "[11,22,11]"),
    # var t = y; var u = x; c || (t = x + 10, u = y); return [t, u];
    "second_write_behind_join_96_13": (13, "h2", "[2,1]", "[11,2]"),
    # var t = y; var u = x; if (!c) { t = x + 10; u = y; } else { u = 3; } return [t, u];
    "second_write_behind_join_99_9": (9, "g1", "[2,3]", "[11,2]"),
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", _CASES)
def test_both_writes_keep_the_condition(name: str, tmp_path: Path):
    function_id, function_name, skipped, taken = _CASES[name]
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    out = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    path = tmp_path / "out.js"
    calls = f"console.log(JSON.stringify([{function_name}(true, 1, 2), {function_name}(false, 1, 2)]));"
    path.write_text(f"{out}\n{calls}\n", encoding="utf-8")

    done = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)

    assert done.stdout.strip() == f"[{skipped},{taken}]", done.stderr
