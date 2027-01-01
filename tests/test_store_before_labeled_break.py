"""What is stored right before a labelled `break` is read where the jump lands, so it stays (F-455).

The section is function 963 of a hermesc 99 bundle: an `_interopRequireWildcard` call that takes the module itself
when it is an ES module.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def test_the_value_taken_by_the_break_is_assigned():
    hasm = (_DATA / "store_before_labeled_break_99_963.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, 963, strict=False), verbose=False, raw=False)

    assert "r4 = r7; if (r7.__esModule) break" in " ".join(code.split())
