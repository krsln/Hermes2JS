"""Two `break`s of one loop that reach the same block are both printed (F-465).

The sections are compiled with hermesc from the source below; the file name says which version:

    function k1(s) { var p = 0; var last = 0; for (var i = 0; i < 3; i++) { var e = s.indexOf(".", p);
        if (e < 0) e = s.length; if (e === p) break; p = e;
        if (i < 2) { if (s[p] !== ".") break; p++; } last = p; }
        var tail = s[p] === "-" ? "pre" : "none"; return [p, last, tail]; }
"""

import re
from pathlib import Path

import pytest

from hermes_decompiler.backend.runtime.RetryLadder import RetryLadder
from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _render(name: str, function_id: int) -> str:
    hasm = (_DATA / name).read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


@pytest.mark.parametrize("version", [96, 99])
def test_both_breaks_are_printed(version: int):
    code = _render(f"for_loop_with_two_breaks_{version}_1.hasm", 1)

    assert len(re.findall(r"\bbreak;", code)) == 2, code
    assert re.search(r'!== "\."\) \{\s*break;', code), code


def test_a_copy_at_the_end_of_the_body_that_is_read_behind_the_loop_stays():
    """99/3616 `parseUrlencoded`: the latch copies the counter (`r2 = r0; if (r2 < r10)`) and `r2 !== r10` behind the
    loop reads it. Once both `break`s are printed the loop is a `do { } while`, whose condition took the copy in."""
    code = _render("latch_copy_read_behind_the_loop_99_3616.hasm", 3616)

    assert len(re.findall(r"r2 = r0;\s*\} while \(r2 < ", code)) == 2, code


@pytest.mark.parametrize("chosen_moved, retry_kept", [(False, False), (True, True)])
def test_the_sibling_exit_retry_is_refused_when_only_it_moves_a_test_past_code(chosen_moved, retry_kept):
    """98/3523 `parseURL`: with the exits let through, the latch test moved to the end of the loop, behind the code
    the `goto`s of the chosen tree lay after it, and one of those paths then never left the loop."""
    retried = (["} while (r4 <= r99.length);"], None, None, True)

    class Ladder(RetryLadder):
        def _attempt(self, *args, **kwargs):
            self._lost_edges, self._test_moved_past_code = 0, True
            return retried

    chosen = (["break;"], None, None, True)
    result = Ladder()._with_sibling_exits(chosen, 0, chosen_moved, False, False, None, False, False)

    assert result is (retried if retry_kept else chosen)


def test_the_two_exits_of_an_inner_loop_are_breaks_not_continues_of_the_outer_one():
    """96/2600 `getHostSibling`: a tag of 5 or 6 leaves the inner loop for the `flags` test behind it."""
    code = _render("inner_loop_exit_96_2600.hasm", 2600)

    assert len(re.findall(r"if \([56] === r2\) \{\s*break;", code)) == 2
