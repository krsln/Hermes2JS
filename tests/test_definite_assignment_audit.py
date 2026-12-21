"""`scripts/audit/definite_assignment.py`: a `for` update clause runs after the body."""
from scripts.audit import definite_assignment as audit

_LOOP = """function f() {
    for (i = 0; i < 5; i = r6) {
        r6 = i + 1;
    }
}"""


def test_a_for_update_reading_a_body_assignment_is_not_reported() -> None:
    assert audit.check(_LOOP) == []


def test_a_for_update_reading_a_register_nothing_assigns_is_reported() -> None:
    text = _LOOP.replace("r6 = i + 1;", "i = i + 1;")

    assert [register for register, _ in audit.check(text)] == ["r6"]
