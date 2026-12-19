"""A line the parser could not read, right behind a conditional branch (F-405).

`unparsed_line_after_branch_96_12624.hasm` is 96/12624 with the `NewObject` line after the first `JmpTrue` cut to
`==> 0000` (a damaged listing). The `// Unparsed` placeholder lands in the branch's block, behind the branch, so the
branch is no longer the block's last instruction. The `if` builder found that out only after moving the arms and
raised `StructurerInvariantError` - a "decompiler bug" report for what is a damaged input. The branch now stays a
branch (a labeled `break`) and the placeholder stays in the output."""
from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler

_DATA = Path(__file__).parent / "data"


def test_an_unparsed_line_behind_a_branch_is_not_an_invariant_error():
    hasm = (_DATA / "unparsed_line_after_branch_96_12624.hasm").read_text(encoding="utf-8")

    js = Decompiler.convert(hasm, 0, verbose=False)

    assert "if (param1) break label_" in js
    assert "// Unparsed: ==> 0000" in js
    assert "return r0;" in js
