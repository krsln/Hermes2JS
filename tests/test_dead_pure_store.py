"""F-31/F-140: `DeadPureStorePass` drops a plain store nothing reads afterwards, and only a plain one."""

from __future__ import annotations

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def _code(name: str, function_id: int) -> str:
    hasm = (_DATA / name).read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_a_literal_store_that_nothing_reads_is_dropped():
    """98/1634 `metroImportAll` printed `r0 = 0;` at the top and never read `r0`."""
    assert "r0 = 0;" not in _code("dead_pure_store_98_1634.hasm", 1634)


def test_a_member_read_that_nothing_reads_stays():
    """98/6068 `fromImport`: `r5 = r4.default;` can throw on `null` or run a getter, so it is not a plain value."""
    assert "r5 = r4.default;" in _code("dead_member_store_98_6068.hasm", 6068)


def test_a_store_read_across_an_inlined_write_of_the_same_register_stays():
    """98/3553 `href`: `r4 = "@"` is read by `r9 + r4 + host` after `r4 = r5.host`, which was folded into that reader
    and prints no write, so the store is not dead."""
    assert 'r4 = "@";' in _code("dead_store_before_inlined_write_98_3553.hasm", 3553)


def test_a_call_whose_result_nothing_reads_prints_as_a_statement():
    """98/10006 `getValue`: `r3 = Object.defineProperty(r5, r4, r3);` assigned a register nothing reads."""
    code = _code("dead_call_result_98_10006.hasm", 10006)

    assert "\n        Object.defineProperty(r5, r4, r3);" in code
    assert "= Object.defineProperty(r5, r4, r3)" not in code



def test_a_register_read_only_by_an_inlined_reader_further_down_is_not_pinned_above_its_rewrite():
    """F-140, 96/1595 `deepDiffer`: `r5 = arguments[2]` was kept because other inlined readers of `r5` further down the
    function pinned it everywhere, although `r5` is rewritten on every path before they read it."""
    code = _code("folded_ternary_stale_test_96_1595.hasm", 1595)

    assert "r5 = arguments[2];" not in code
    assert "arguments[2] === undefined ? -1 : arguments[2]" in code
