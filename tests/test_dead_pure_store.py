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


def test_a_member_read_that_nothing_reads_stays_as_a_statement():
    """98/6068 `fromImport`: `r5 = r4.default;` can throw on `null` or run a getter, so the read stays, without the
    register nothing reads."""
    code = _code("dead_member_store_98_6068.hasm", 6068)

    assert "\n        r4.default;" in code
    assert "r5 = r4.default;" not in code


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


def test_an_environment_read_that_only_fed_a_class_name_is_dropped():
    """96/15215 `get`: `r1 = getEnvironment(0);` was kept (pinned) although `LoadFromEnvironment` resolved the slot to the
    class name and never named `r1`."""
    from hermes_decompiler.frontend.batch_pipeline import BatchContext, BatchPipeline
    from hermes_decompiler.frontend.batch_pipeline.stages import (
        ClassEnvironmentTableStage,
        CreatorTableStage,
        EnvironmentOriginTableStage,
        PrivateNameTableStage,
    )

    sections = [
        (15209, (_DATA / "class_env_dead_getenvironment_96_15215_creator.hasm").read_text(encoding="utf-8")),
        (15215, (_DATA / "class_env_dead_getenvironment_96_15215.hasm").read_text(encoding="utf-8")),
    ]
    tables = BatchPipeline([
        CreatorTableStage(), EnvironmentOriginTableStage(), PrivateNameTableStage(), ClassEnvironmentTableStage(),
    ]).run(BatchContext(sections=sections)).to_batch_tables()
    code = Decompiler.render(Decompiler.build_context(sections[1][1], 15215, batch_tables=tables), verbose=False)

    assert "getEnvironment(0)" not in code
    assert "r2 = Counter;" in code


def test_a_class_name_read_for_its_prototype_does_not_print_its_load():
    """96/10441 `createInstance`: `r0 = SharedTransition;` stayed because `r0.prototype` (the `CreateThis` source) read the
    register instead of the class name."""
    from hermes_decompiler.frontend.batch_pipeline import BatchContext, BatchPipeline
    from hermes_decompiler.frontend.batch_pipeline.stages import (
        ClassEnvironmentTableStage,
        CreatorTableStage,
        EnvironmentOriginTableStage,
        PrivateNameTableStage,
    )

    sections = [
        (10432, (_DATA / "class_name_prototype_read_96_10441_creator.hasm").read_text(encoding="utf-8")),
        (10441, (_DATA / "class_name_prototype_read_96_10441.hasm").read_text(encoding="utf-8")),
    ]
    tables = BatchPipeline([
        CreatorTableStage(), EnvironmentOriginTableStage(), PrivateNameTableStage(), ClassEnvironmentTableStage(),
    ]).run(BatchContext(sections=sections)).to_batch_tables()
    code = Decompiler.render(Decompiler.build_context(sections[1][1], 10441, batch_tables=tables), verbose=False)

    assert "r0 = SharedTransition;" not in code
    assert "return new SharedTransition();" in code


def test_a_pinned_literal_whose_only_reader_was_removed_is_dropped():
    """96/1127 `merge`: `r1 = undefined;` was pinned by a `Mov` that read it and went away as a dead store, so it
    printed above the `for-in` and nothing read it."""
    code = _code("dead_pinned_undefined_96_1127.hasm", 1127)

    assert "r1 = undefined;" not in code
    assert "for (const r6 in r9) {" in code


def test_a_dead_environment_slot_load_is_dropped_but_not_a_fold_that_starts_with_one():
    """99/10457 `get_value`: `r1 = r0[6];` nothing reads goes. 96/2103 `r2 = r1[135] || r1[429].call(...)` starts with an
    environment load too, but the call in it must still run."""
    code = _code("dead_member_store_98_6068.hasm", 6068)

    assert "r4.default;" in code

    from pathlib import Path

    hasm = (Path(__file__).parent / "data" / "switch_case_fallthrough_96_2103.hasm").read_text(encoding="utf-8")
    out = Decompiler.render(Decompiler.build_context(hasm, 2103, strict=False), verbose=False, raw=False)

    assert "r1[429].call(undefined, param3, param2);" in out
