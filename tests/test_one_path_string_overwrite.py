"""A string that only one path wrote over another value is not what a later read holds (F-31).

`one_path_string_overwrite_96_14160.hasm` has the shape of 96/14160 `SceneView` (and 98/6770, 99/6144): `r1` holds a
member read, `JStrictNotEqual r0, r2` skips `r1 = "card"`, and later reads of `r1` (a test, a copy) inlined the last
write, `"card"`, although on the skipping path `r1` still holds the member read. The skipping jump tests other
registers, so this is not a default (`r = a; if (r === undefined) r = "x"`), whose read still folds into a `?:`."""
from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def test_reads_after_a_one_path_string_write_name_the_register():
    hasm = (_DATA / "one_path_string_overwrite_96_14160.hasm").read_text(encoding="utf-8")

    js = Decompiler.convert(hasm, 0, verbose=False)

    assert 'if (r1 !== "card") {' in js
    assert "r4 = r1;" in js
    assert 'r4 = "card"' not in js
