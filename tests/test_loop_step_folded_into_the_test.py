"""The step of a loop is kept when the latch tests the value it just wrote (F-468).

`c = n.child; do { c.id ...; c = c.sibling } while (c)` ends in `r = c.sibling; JmpTrue r`. With a first value that
was neither a parameter nor a copy of one, the step was folded into the test (`while (c.sibling)`) and never ran.

Each fixture is the function as `hermesc` compiled it; the printed function is run with `node`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# fixture name -> function id, call, result of the source function
_CASES = {
    # do { if (c.id === a) return 1; if (c.id === b) return 2; c = c.sibling; } while (c), c = n.child
    "walk_stepped_in_the_latch_96_1": (
        1, 'member({child: {id: 0, sibling: {id: 2, sibling: null}}}, 1, 2)', "2"),
    "walk_stepped_in_the_latch_99_1": (
        1, 'member({child: {id: 0, sibling: {id: 2, sibling: null}}}, 1, 2)', "2"),
    # the same walk from `c = {id: n.id, sibling: n.sibling}`
    "walk_from_an_object_99_8": (8, 'obj({id: 0, sibling: {id: 2, sibling: null}}, 1, 2)', "2"),
    # var i = 1; do { ...; i = next[i]; } while (i)
    "index_walk_from_a_constant_99_2": (2, "number([0, 2, 3, 0], [5, 6, 7, 8], 7)", "1"),
    # for (var j = k - 0; j; j = next[j]) { if (f[j]) return j; }
    "index_walk_from_a_subtraction_99_7": (7, "forIf([0, 2, 3, 0], [1, 0, 1, 1], 1)", "2"),
}


def _render(name: str) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, _CASES[name][0], strict=False), verbose=False, raw=False)


@pytest.mark.parametrize("name", _CASES)
def test_the_loop_tests_the_register_it_steps(name: str):
    out = _render(name)
    latch = next(line for line in out.splitlines() if line.strip().startswith("} while ("))
    tested = latch.strip().removeprefix("} while (").removesuffix(");")

    assert tested.startswith("r") and tested[1:].isdigit()
    assert f"{tested} = " in out[:out.index(latch)].split("do {", 1)[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", _CASES)
def test_the_walk_ends_with_the_result_of_the_source(name: str, tmp_path: Path):
    _, call, expected = _CASES[name]
    path = tmp_path / "out.js"
    path.write_text(f"{_render(name)}\nconsole.log({call});\n", encoding="utf-8")

    done = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30)

    assert done.stdout.strip() == expected, done.stderr
