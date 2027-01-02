"""The code behind a loop that runs out is reached from both arms of the `if` in front of it (F-472).

`skip: { if (t !== null) { for (...) { if (c) break skip; n++; } } x = n + 10; }`: the `break` goes past the block,
so the two arms met only behind it for post-dominance, and `x = n + 10` was printed in the `t === null` arm alone
(99/2586 `getViewTransitionClassName`).

Each fixture is the function as `hermesc` compiled it; the printed function is run with `node`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# fixture name -> function id, function name, (arguments, result) pairs
_CASES = {
    # var x = p; skip: { if (typeof p !== "string") { var n = null; if (t !== null) for (...) { var m = p[t[i]];
    #     if (m != null) { if ("none" === m) { x = "none"; break skip; } n = m; } } if (n == null) n = p.default;
    #     x = n; } } x = String(x); return x + "!";
    "join_behind_labelled_exit_98_1": (1, "e1", [
        ([{"a": "x", "default": "d"}, ["a"]], "x!"),
        ([{"default": "d"}, None], "d!"),
        ([{"default": "d"}, []], "d!"),
        ([{"a": "none", "default": "d"}, ["a"]], "none!"),
        (["s", ["a"]], "s!"),
    ]),
    # var x = 0; skip: { var n = 0; if (t !== null) for (...) { if ("none" === t[i]) break skip; n++; }
    #     n += 10; x = n; } x = String(x); return x + "!";
    "join_behind_labelled_exit_99_2": (2, "e2", [
        ([["a", "b"]], "12!"),
        ([None], "10!"),
        ([[]], "10!"),
        ([["none"]], "0!"),
    ]),
    # The same with the block inside `if (c) { ... }`.
    "join_behind_labelled_exit_96_3": (3, "e3", [
        ([["a"], 1], "11!"),
        ([None, 1], "10!"),
        ([["none"], 1], "0!"),
        ([None, 0], "0!"),
    ]),
    # `getViewTransitionClassName`: two such blocks, each with its own default, then a choice between them.
    "join_behind_labelled_exit_99_1": (1, "d", [
        ([{"a": "x", "b": "y", "default": "d"}, None, ["a", "b"]], "x y"),
        ([{"default": "d"}, None, None], "d"),
        ([{"default": "d"}, None, []], "d"),
        ([{"default": "d"}, {"default": "e"}, None], "e"),
        ([None, {"default": "e"}, None], "e"),
    ]),
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", _CASES)
def test_the_code_behind_the_loop_runs_on_both_ways(name: str, tmp_path: Path):
    function_id, function_name, calls = _CASES[name]
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    out = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    path = tmp_path / "out.js"
    arguments = json.dumps([args for args, _ in calls])
    path.write_text(f"{out}\nconsole.log(JSON.stringify({arguments}.map((a) => {function_name}(...a))));\n",
                    encoding="utf-8")

    done = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)

    assert done.stdout.strip(), done.stderr
    assert json.loads(done.stdout) == [result for _, result in calls]
