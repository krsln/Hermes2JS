"""The printed signature declares every parameter the body reads (F-413).

The header's parameter count is the `length` of the source function: it stops before the first default or rest
parameter, although the body loads the ones behind it with `LoadParam`.
"""

from pathlib import Path

import pytest

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


@pytest.mark.parametrize(
    "name, function_id, header",
    [
        ("default_parameters_96_2", 2, "function paramDefaults(param1, param2) {"),
        ("default_and_rest_parameters_99_10432", 10432, "function defaultWithRestTest(param1) {"),
    ],
)
def test_a_parameter_behind_a_default_is_in_the_signature(name, function_id, header):
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")
    code = Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)

    assert header in code
