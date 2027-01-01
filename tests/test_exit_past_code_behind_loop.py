"""An exit that goes past the code behind its loop stays a jump, printed as a labelled `break` (F-469).

`skip: { for (...) { if (c) break skip; ... } p += 10; }`: the exit was read as an `if` in the loop, so its path ran
`p += 10` as well. The copy `r3 = r4;` ahead of such a jump was dropped as dead, too.

Each fixture is the function as `hermesc` compiled it; the printed function is run with `node`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# fixture name -> function id, expression, its value for the source function
_CASES = {
    # var p = 0; skip: { for (var i = 0; i < 3; i++) { if (s[i] === "x") break skip; p += 2;
    #     if (s[i] === "y") break skip; p++; } p += 10; } return [p, s[0]];
    "exit_past_code_behind_loop_96_1": (1, 'JSON.stringify(q4("xbc"))', '[0,"x"]'),
    # var log = [], i = 0; skip: { do { if (s[i] === "x") break skip; log.push(s[i]); i++; } while (i < s.length);
    #     log.push("done"); } return log;
    "exit_past_code_behind_loop_99_2": (2, 'JSON.stringify(dow("xbc"))', "[]"),
    # var log = []; skip: { for (...) { if (s[i] === "x") break skip; if (s[i] === "y") break skip; log.push(s[i]); }
    #     log.push("done"); } log.push("end"); return log;
    "exit_past_code_behind_loop_99_5": (5, 'JSON.stringify(two("xbc"))', '["end"]'),
    # var log = []; out: { for (...) { if (a[i] === 0) break out; if (a[i] < 0) break; log.push(a[i]); }
    #     log.push("done"); } return log;
    "exit_past_code_behind_loop_99_9": (9, "JSON.stringify(val2([1, 0, 3]))", "[1]"),
    # var n = 0, c = null, i = 0, t = 0; skip: { if (0 < s.length) { do { if (8 === n) break skip;
    #     if (":" === s[i]) { if (null !== c) break skip; i++; n++; c = n; } else { i++; n++; } } while (i < s.length); }
    #     t = 1; } for (var k = 0; k < 2; k++) t += 10; return [n, c, t];
    "exit_past_code_behind_loop_99_1": (1, 'JSON.stringify(k1("12345678901"))', "[8,null,20]"),
    # var t = 0, i = 0; skip: { while (i < s.length) { if (s[i] === " ") break skip; if (s[i] === "%") break skip; i++; }
    #     t = 1; } for (var k = 0; k < 2; k++) t += 10; return [i, t];
    "exit_past_code_behind_loop_99_3": (3, 'JSON.stringify(k3("a b"))', "[1,20]"),
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", _CASES)
def test_the_exit_skips_the_code_behind_the_loop(name: str, tmp_path: Path):
    function_id, call, expected = _CASES[name]
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    out = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    path = tmp_path / "out.js"
    path.write_text(f"{out}\nconsole.log({call});\n", encoding="utf-8")

    done = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)

    assert done.stdout.strip() == expected, done.stderr
