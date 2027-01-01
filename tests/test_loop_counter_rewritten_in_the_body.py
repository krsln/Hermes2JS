"""A register the body writes again keeps its name, also when the write reads like the `for` update (F-467).

`while (s[e] >= "0" && s[e] <= "9") e++` is printed as a `for` over the element: `c = s[e]` is both the read of the
next element in the body and the update. The counter's naming took the body's write for the update, named the reads
`i`, and the test in the body looked at the element of the pass before.

Each fixture is the function as `hermesc` compiled it; the printed function is run with `node`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

_TAIL = ('JSON.stringify([tail("123.", 0), tail("12", 0)])', '[[3,"."],[2,null]]')

# fixture name -> function id, expression, its value for the source function
_CASES = {
    # var e = p; while (s[e] >= "0" && s[e] <= "9") e++; var t = s[e]; return [e, t];
    "element_read_after_the_counter_update_96_1": (1, *_TAIL),
    "element_read_after_the_counter_update_99_1": (1, *_TAIL),
    # var i = p; while (a[i] > 0 && a[i] < 9) i++; return [i, a[i]];
    "element_read_after_the_counter_update_99_2": (2, "JSON.stringify(trail([1, 2, 3, 0, 5], 0))", "[3,0]"),
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", _CASES)
def test_the_loop_stops_at_the_element_that_fails_the_test(name: str, tmp_path: Path):
    function_id, call, expected = _CASES[name]
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    out = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    path = tmp_path / "out.js"
    path.write_text(f"{out}\nconsole.log({call});\n", encoding="utf-8")

    done = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)

    assert done.stdout.strip() == expected, done.stderr
