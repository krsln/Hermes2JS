"""A negated ordering comparison keeps its `!` (F-411).

With `NaN` or `undefined` on either side all four orderings are false, so `!(a >= b)` is not `a < b`. The
sections are compiled with hermesc 96 from the sources quoted above each test.
"""

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler
from hermes_decompiler.backend.emit.printer.ExpressionPrinter import ExpressionPrinter
from hermes_decompiler.backend.transforms.shared import negate_condition
from hermes_decompiler.ir.Operators import BinaryOperator, UnaryOperator
from hermes_decompiler.ir.expressions import BinaryExpression, ConditionalExpression, Identifier, UnaryExpression

_DATA = Path(__file__).parent / "data"


def _decompile(name: str, function_id: int) -> str:
    hasm = (_DATA / f"{name}.hasm").read_text(encoding="utf-8")

    return Decompiler.render(Decompiler.build_context(hasm, function_id, strict=False), verbose=False, raw=False)


def test_an_ordering_comparison_is_negated_with_a_not_and_an_equality_by_flipping():
    a, b = Identifier(name="a"), Identifier(name="b")

    ordering = BinaryExpression(left=a, operator=BinaryOperator.GREATER_EQUAL, right=b)
    negated = negate_condition(ordering)

    assert isinstance(negated, UnaryExpression)
    assert negated.operator == UnaryOperator.LOGICAL_NOT
    assert negate_condition(negated).structurally_equal(ordering)
    # A new node, as a flipped comparison was: the passes tell readers apart by the node.
    assert negated.operand is not ordering

    equality = BinaryExpression(left=a, operator=BinaryOperator.STRICT_EQUAL, right=b)

    assert negate_condition(equality).structurally_equal(
        BinaryExpression(left=a, operator=BinaryOperator.STRICT_NOT_EQUAL, right=b))


def test_an_if_without_an_else_keeps_the_not():
    # function c(x, y) { var r = []; if (x < y) { r.push("lt"); } else { r.push("ge"); } if (x <= y) r.push("le");
    #                    if (!(x >= y)) r.push("nge"); if (!(x <= y)) r.push("nle"); return r; }
    code = _decompile("negated_ordering_96_3", 3)

    assert "if (!(param1 >= param2)) {" in code
    assert "if (!(param1 <= param2)) {" in code
    assert "if (param1 < param2) {" in code

    # function d(x, g) { return !(x > 0) && g ? "n" : "p"; }
    assert "if (!(param1 > 0)) {" in _decompile("negated_ordering_96_4", 4)


def test_a_ternary_over_a_negated_ordering_swaps_its_arms():
    test = BinaryExpression(left=Identifier(name="a"), operator=BinaryOperator.LESS_THAN, right=Identifier(name="b"))
    node = ConditionalExpression(
        test=UnaryExpression(UnaryOperator.LOGICAL_NOT, test),
        consequent=Identifier(name="x"),
        alternate=Identifier(name="y"),
    )

    assert ExpressionPrinter().print(node) == "a < b ? y : x"
