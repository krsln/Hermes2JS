"""A labelled `break` goes past the code behind its loop, so no value of that code holds on its way (F-471).

`skip: { for (...) { if (c) { r = 7; break skip; } } r = n + 10; } return [r];` returned `[n + 10]` on the `break` way
too: the expression was inlined into the reader behind the block, and where the exit printed its own copy of the
`return`, the copy held it as well.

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
    # function a(t) { var r = 0; skip: { var n = 5; if (null !== t) for (var i = 0; i < t.length; i++) { if
    # ("none" === t[i]) { r = 7; break skip; } n++; } n += 10; r = n; } return [r]; }
    "value_behind_skipped_code_99_1": (1, "a", [
        ([["a", "b"]], [17]),
        ([["none"]], [7]),
        ([None], [15]),
        ([[]], [15]),
    ]),
    # function b(t) { var r = 0; skip: { var n = 5; for (var i = 0; i < t.length; i++) { if ("none" === t[i]) { r
    # = 7; break skip; } n++; } r = n + 10; } return [r]; }
    "value_behind_skipped_code_96_2": (2, "b", [
        ([["a", "b"]], [17]),
        ([["none"]], [7]),
        ([[]], [15]),
    ]),
    # function k(c, t) { var r = c; skip: { if (null != c && "string" != typeof c) { var n = null; if (null !== t)
    # for (var i = 0; i < t.length; i++) { var m = c[t[i]]; if (null != m) { if ("none" === m) { r = "none"; break
    # skip; } n = null == n ? m : n + (" " + m); } } if (null == n) n = c.default; r = n; } } return [r]; }
    "value_behind_skipped_code_98_1": (1, "k", [
        ([{"a": "x", "b": "y", "default": "d"}, ["a", "b"]], ["x y"]),
        ([{"default": "d"}, None], ["d"]),
        ([{"default": "d"}, []], ["d"]),
        ([{"a": "none", "default": "d"}, ["a"]], ["none"]),
        (["s", ["a"]], ["s"]),
        ([None, None], [None]),
    ]),
    # function k2(c, t) { var r = c; skip: { if (null != c) { var n = null; if (null !== t) for (var i = 0; i <
    # t.length; i++) { if ("none" === c[t[i]]) { r = "none"; break skip; } n = c[t[i]]; } if (null == n) n =
    # c.default; r = n; } } return [r]; }
    "value_behind_skipped_code_99_2": (2, "k2", [
        ([{"a": "x", "b": "y", "default": "d"}, ["a", "b"]], ["y"]),
        ([{"default": "d"}, None], ["d"]),
        ([{"default": "d"}, []], ["d"]),
        ([{"a": "none", "default": "d"}, ["a"]], ["none"]),
        (["s", ["a"]], [None]),
        ([None, None], [None]),
    ]),
    # function t(s) { var t = 0; skip: { for (var i = 0; i < s.length; i++) { if (s[i] !== "x") { if (s[i] === "
    # ") break skip; t += 2; } } t += 10; } return [t, i]; }
    "value_behind_skipped_code_96_1": (1, "t", [
        (["ab"], [14, 2]),
        (["a b"], [2, 1]),
        (["xx"], [10, 2]),
        ([""], [10, 0]),
        ([" "], [0, 0]),
    ]),
    # function w(s) { var p = 0, i = 0; skip: { while (i < s.length) { if (s[i] === "x") break skip; if (s[i] ===
    # "y") break; i++; p++; } p += 10; } return [p, i]; }
    "value_behind_skipped_code_98_2": (2, "w", [
        (["abc"], [13, 3]),
        (["xbc"], [0, 0]),
        (["ayc"], [11, 1]),
        (["aaa"], [13, 3]),
        ([""], [10, 0]),
    ]),
    # function val(a) { var t = "none"; out: { for (var i = 0; i < a.length; i++) { if (a[i] === 0) break out; if
    # (a[i] < 0) break; t = "some"; } t += "-done"; } return [t, i]; }
    "value_behind_skipped_code_99_4": (4, "val", [
        ([[1, 2, 3]], ["some-done", 3]),
        ([[1, 0, 3]], ["some", 1]),
        ([[1, -1, 3]], ["some-done", 1]),
        ([[]], ["none-done", 0]),
    ]),
    # function h4(t, c) { var r = c; skip: { var n = null; for (var i = 0; i < t.length; i++) { if ("none" ===
    # t[i]) { r = "none"; break skip; } n = t[i]; } if (null == n) n = c.d; r = n; } return [r]; }
    "value_behind_skipped_code_96_4": (4, "h4", [
        ([["a", "b"], {"d": 1}], ["b"]),
        ([["none"], {"d": 2}], ["none"]),
        ([[], {"d": 3}], [3]),
    ]),
    # function h5(t, c) { var r = c; var u = 0; skip: { for (var i = 0; i < t.length; i++) { if ("none" === t[i])
    # { u = 1; break skip; } } r = c.d; } return [r, u]; }
    "value_behind_skipped_code_98_5": (5, "h5", [
        ([["a", "b"], {"d": 1}], [1, 0]),
        ([["none"], {"d": 2}], [{"d": 2}, 1]),
        ([[], {"d": 3}], [3, 0]),
    ]),
    # function h6(t, c) { var r = 0; skip: { for (var i = 0; i < t.length; i++) { if ("none" === t[i]) { return
    # [r, "early"]; } if ("stop" === t[i]) break skip; } r = c.d; } return [r]; }
    "value_behind_skipped_code_99_6": (6, "h6", [
        ([["a", "b"], {"d": 1}], [1]),
        ([["none"], {"d": 2}], [0, "early"]),
        ([["stop"], {"d": 3}], [0]),
    ]),
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", _CASES)
def test_the_exit_does_not_read_the_code_behind_the_loop(name: str, tmp_path: Path):
    function_id, function_name, calls = _CASES[name]
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    out = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    path = tmp_path / "out.js"
    arguments = json.dumps([args for args, _ in calls])
    path.write_text(f"{out}\nconsole.log(JSON.stringify({arguments}.map((x) => {function_name}(...x))));\n",
                    encoding="utf-8")

    done = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)

    assert done.stdout.strip(), done.stderr
    assert json.loads(done.stdout) == [result for _, result in calls]
