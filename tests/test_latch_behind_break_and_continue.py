"""The latch of a loop stays behind an `if` that skips to it when another path leaves by `break` (F-464).

The sections are compiled with hermesc from the source below; the file name says which version:

    function h2(parts) { var n = 0; var pos = null; while (parts.length > 0) { var y = parts.shift();
        if (y === "x") continue; if (y === "at") { pos = parts.shift(); break; } n++; } return [pos, n]; }
"""

import re
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


@pytest.mark.parametrize("version", [96, 99])
def test_the_statement_behind_the_break_test_is_printed_in_front_of_the_latch(version: int):
    hasm = (_DATA / f"latch_after_break_and_continue_{version}_2.hasm").read_text(encoding="utf-8")

    code = Decompiler.render(Decompiler.build_context(hasm, 2, strict=False), verbose=False, raw=False)

    increment = re.search(r"r\d+ = r\d+ \+ 1;", code)

    assert increment is not None, code
    assert code.index('"at"') < code.index("break;") < increment.start() < code.index("} while (")
