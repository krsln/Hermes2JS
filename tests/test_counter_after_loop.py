"""A `for` whose counter is read once the loop is left keeps `rN` (F-439).

The sections are compiled with hermesc from the sources quoted above each test; the file name says which version.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(version: int, function_id: int) -> str:
    hasm = (_DATA / f"counter_after_loop_{version}_{function_id}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_the_first_value_stays_in_front_of_the_guard_and_the_counter_keeps_its_register():
    # function g(n) { var s = 0; for (var i = 0; i < n; i++) { if (i === 1) continue; s += 1; } return [s, i]; }
    code = _decompile(98, 1)
    guard = code.index("if (0 < param1) {")

    assert "r7 = 0;" in code[:guard]
    assert "for (; r7 < param1; r7 = r0) {" in code[guard:]
    assert "r9 = [r6, r7];" in code


def test_a_return_of_the_counter_is_not_folded_past_the_loop_header():
    # function h(n) { var i; var s = 0; for (i = 0; i < n; i++) { if (i === 1) continue; s += 1; } return i; }
    code = _decompile(98, 2)

    assert "r6 = 0;" in code[:code.index("if (0 < param1) {")]
    assert "return r6;" in code


def test_a_read_that_only_the_jump_around_the_loop_makes_counts_too():
    # function m(a) { var i = a.length; while (--i >= 0) { if (typeof a[i] === "number") { a[i]++; i = -2; } }
    #                 if (i === -1) a.push(0); return a; }
    code = _decompile(96, 1)

    # no guard is left around the loop, so its header assigns `r3` even when the loop runs zero times
    assert "if (r1 >= 0) {" not in code
    assert "for (r3 = r1; r3 >= 0; r3 = r1) {" in code
    assert "if (r3 === -1) {" in code


def test_a_for_in_that_fills_the_same_register_is_no_read_of_it():
    # function p(a) { var out = {}; var n = a.length; for (var i = 0; i < n; i++) { var x = a[i];
    #                 if (Array.isArray(x)) { for (var j = 0; j < x.length; j++) { if (j === 1) continue; out[x[j]] = j; } }
    #                 else { for (var k in x) { out[k] = x[k]; } } } return out; }
    # `GetPNameList` writes `r0`, the register of `j`: the way around the inner loop does not read `j`.
    code = _decompile(99, 1)

    assert "for (j = 0; j < r12.length; j++) {" in code
