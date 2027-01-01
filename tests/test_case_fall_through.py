"""A `case` that falls into the next one keeps the other arms of its `switch` (F-435).

The block of the second `case` is fallen into by the first and jumped to by its own test, so it cannot stand behind
the `if`: each way in gets its own copy. The sections are compiled with hermesc 96 from the sources quoted above
each test.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_the_shared_case_runs_only_for_the_ways_that_reach_it():
    # function plain(x) { var d = 7; switch (x) { case 1: d = 10; case 2: d = d + 1; break; case 3: d = 30; }
    #                     return d; }
    code = _decompile("case_fall_through_96_1", 1)

    assert "goto" not in code
    assert code.count("r0 = r1 + 1;") == 2
    assert "r0 = 30;" in code


def test_each_copy_reads_the_value_of_its_own_way():
    # function frozen(x) { var d = 7; switch (x) { case 1: d = 10; case 2: d = d * 3; break; } return d; }
    code = _decompile("case_fall_through_96_2", 2)

    assert "10 * 3" not in code
    assert "r2 = 10;" in code
    assert "r2 = 7;" in code
    assert code.count("r0 = r2 * 3;") == 2


def test_a_switch_inside_an_if_keeps_its_arms():
    # function guarded(x, y) { var d = 0; if (y) { switch (x) { case 1: d = 10; case 2: d = d + 1; break;
    #                          case 3: d = 30; } } return d; }
    code = _decompile("case_fall_through_96_3", 3)

    assert "goto" not in code
    assert "r0 = 30;" in code
