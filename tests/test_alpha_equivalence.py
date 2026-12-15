"""`alpha_equivalent`: IR trees equal up to one consistent renaming of registers (F-304).

The three copies of one `finally` that Hermes emits (96/775) differ only in which register holds the iterator
(`r10`, `r8`, `r5`), so a comparison that takes the registers as they are never matches them."""

from hermes_decompiler.ir.alpha_equivalence import alpha_equivalent
from hermes_decompiler.ir.expressions import (
    BinaryExpression, CallExpression, Identifier, MemberExpression, NumericLiteral, StringLiteral,
)


def _return_call(register: str):
    """`rN.return()`"""
    return CallExpression(MemberExpression(Identifier(register), Identifier("return")))


def _plus(left, right):
    return BinaryExpression(left, "+", right)


def test_copies_that_differ_in_their_register_are_equal():
    assert alpha_equivalent(_return_call("r5"), _return_call("r10"))


def test_identifiers_that_are_not_registers_must_match():
    # `globalThis.Object` against `globalThis.Array`: only rN names may be renamed.
    left = MemberExpression(Identifier("globalThis"), Identifier("Object"))
    right = MemberExpression(Identifier("globalThis"), Identifier("Array"))

    assert alpha_equivalent(left, left)
    assert not alpha_equivalent(left, right)


def test_a_register_never_equals_a_name():
    assert not alpha_equivalent(Identifier("r1"), Identifier("foo"))
    assert not alpha_equivalent(Identifier("foo"), Identifier("r1"))


def test_the_renaming_is_one_to_one_in_both_directions():
    # r1 + r1 against r2 + r3: r1 would be both r2 and r3.
    assert not alpha_equivalent(_plus(Identifier("r1"), Identifier("r1")), _plus(Identifier("r2"), Identifier("r3")))
    # r1 + r2 against r3 + r3: r1 and r2 would both be r3.
    assert not alpha_equivalent(_plus(Identifier("r1"), Identifier("r2")), _plus(Identifier("r3"), Identifier("r3")))
    assert alpha_equivalent(_plus(Identifier("r1"), Identifier("r2")), _plus(Identifier("r7"), Identifier("r4")))


def test_a_sequence_shares_one_renaming():
    # [r4.return(), r4 + 1] against [r9.return(), r9 + 1]: same renaming in both items.
    one = NumericLiteral(1)
    left = [_return_call("r4"), _plus(Identifier("r4"), one)]

    assert alpha_equivalent(left, [_return_call("r9"), _plus(Identifier("r9"), one)])
    assert not alpha_equivalent(left, [_return_call("r9"), _plus(Identifier("r8"), one)])


def test_a_renaming_given_in_advance_is_kept_and_extended():
    renaming = {"r5": "r10"}

    assert not alpha_equivalent(_return_call("r5"), _return_call("r8"), renaming)
    assert renaming == {"r5": "r10"}

    assert alpha_equivalent(_plus(Identifier("r5"), Identifier("r6")), _plus(Identifier("r10"), Identifier("r2")), renaming)
    assert renaming == {"r5": "r10", "r6": "r2"}


def test_a_failed_comparison_leaves_the_given_renaming_alone():
    renaming = {"r1": "r2"}

    assert not alpha_equivalent(_plus(Identifier("r3"), Identifier("r1")), _plus(Identifier("r4"), Identifier("r9")), renaming)
    assert renaming == {"r1": "r2"}


def test_literals_operators_and_node_types_must_match():
    assert alpha_equivalent(StringLiteral("a"), StringLiteral("a"))
    assert not alpha_equivalent(StringLiteral("a"), StringLiteral("b"))
    assert not alpha_equivalent(NumericLiteral(1), StringLiteral("1"))
    assert not alpha_equivalent(_plus(Identifier("r1"), Identifier("r2")), BinaryExpression(Identifier("r1"), "-", Identifier("r2")))
    assert not alpha_equivalent([Identifier("r1")], [Identifier("r1"), Identifier("r2")])
