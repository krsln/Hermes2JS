"""The statement behind a nested `if` with a `continue` in it runs on every path that reaches it (F-443).

The sections are compiled with hermesc from the sources quoted below; the file name says which version.
"""

import re
from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"

# rest (99/1 and 96/1): function rest(n) { var t = 5; for (var i = 0; i < n; i++) { if (i > 0) {
#     if (i === 1) continue; if (i === 4) return -t; } t += i; } return t; }
# breaks (98/2): the same with `break` in place of `return -t`.


@pytest.mark.parametrize("version, function_id", [(99, 1), (96, 1), (98, 2)])
def test_the_rest_of_the_body_follows_the_if(version, function_id):
    hasm = (_DATA / f"rest_after_nested_exit_{version}_{function_id}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)
    code = " ".join(code.split())

    # the `continue` is there, behind the register copies its way runs in front of the next iteration
    assert re.search(r"=== 1\) \{ (?:r\d+ = r\d+; )*continue; \}", code)
    # one `if` around both exits, and no `else` arm that alone would hold `t += i`
    assert "else" not in code


def test_a_continue_makes_the_copies_the_end_of_the_body_makes():
    # React Native 96 bundle, createCompositeKeyForObject: the body ends in `r3 = r14; r2 = r16; r1 = r15; r0 = r3;`
    hasm = (_DATA / "continue_latch_copies_96_5130.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, 5130, strict=False), verbose=False, raw=False)
    code = " ".join(code.split())

    assert "if (!r17) { r3 = r14; r2 = r16; r1 = r15; r0 = r3; continue; }" in code
