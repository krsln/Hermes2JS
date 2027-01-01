"""F-31: a branch test after a join prints the member read the skipping path carries."""

from __future__ import annotations

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def test_the_write_a_test_consumed_prints_when_the_join_read_names_the_register():
    """96/2706 `getNodeFromInstance`: `r1 = r4._nativeTag` is folded into `undefined === r4._nativeTag`, an `if` arm
    rewrites `r1`, and `if (r1)` after the join read a register that no statement had written on the skipping path."""
    hasm = (_DATA / "skipped_member_read_96_2706.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, 2706, strict=False), verbose=False, raw=False)

    assert "r1 = r4._nativeTag;" in code
