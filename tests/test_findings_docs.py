"""The findings documents: where the measurements live and what a row of them holds (F-304 round, docs step 1)."""

import re
from pathlib import Path

_DOCS = Path(__file__).resolve().parent.parent / "docs"
_COLUMNS = ["Date", "Commit", "Change", "goto 96", "goto 98", "goto 99", "Tests", "Output diff", "Validation"]
_VALIDATION = {"Full", "Tests only", "Partial", "Not run", "Not recorded"}
_ROW = re.compile(r"^\| (\d{4}-\d{2}-\d{2}) \| (\S+) \| (.*) \| (\S+) \| (\S+) \| (\S+) \| (.*) \| (\S+) \| (.*) \|$")


def _rows() -> list[tuple[str, ...]]:
    rows = []
    for line in (_DOCS / "FINDINGS-metrics.md").read_text().split("\n"):
        if line.startswith("| 20"):
            match = _ROW.match(line)
            assert match, f"not a measurement row: {line[:80]}"
            rows.append(match.groups())
    return rows


def test_the_metrics_table_has_the_documented_columns():
    header = next(line for line in (_DOCS / "FINDINGS-metrics.md").read_text().split("\n") if line.startswith("| Date"))

    assert [cell.strip() for cell in header.strip("|").split("|")] == _COLUMNS


def test_every_measurement_row_is_complete_and_in_date_order():
    rows = _rows()

    assert len(rows) >= 109
    assert [row[0] for row in rows] == sorted(row[0] for row in rows)
    for row in rows:
        assert row[8] in _VALIDATION, row
        for goto in row[3:6]:
            assert goto == "n/a" or goto.isdigit(), row


def test_a_row_without_a_bundle_run_is_marked_not_run():
    for row in _rows():
        if "not re-run" in row[2] or "documentation only" in row[2]:
            assert row[8] == "Not run", row


def test_findings_md_no_longer_holds_the_measurement_rows():
    text = (_DOCS / "FINDINGS.md").read_text()

    assert not re.search(r"(?m)^\| 20\d\d-", text)
    assert "FINDINGS-metrics.md" in text


def test_the_protocol_does_not_claim_every_row_has_a_full_bundle_run():
    """A row can be `Not run`, so the protocol must say a full run is recorded only when it happened."""
    protocol = (_DOCS / "FINDINGS-metrics.md").read_text()

    assert "decompiled in full for every" not in protocol
    assert "single source-tree state" in protocol
    for level in ("Full", "Tests only", "Partial", "Not run", "Not recorded"):
        assert f"`{level}`" in protocol, level


def test_a_missing_goto_is_not_presented_as_correct_output():
    text = (_DOCS / "FINDINGS.md").read_text()
    section = text.split("## Open: `goto` remains")[1].split("\n## ")[0]

    assert "does not mean" in section


def test_rows_since_2026_12_09_agree_with_their_validation():
    """Older rows carry `goto` values over from the last full run; a new row measures them or says `n/a`."""
    for row in _rows():
        if row[0] < "2026-12-09":
            continue
        gotos, output_diff, validation = row[3:6], row[7], row[8]
        if validation in {"Not run", "Tests only"}:
            assert set(gotos) == {"n/a"} and output_diff == "n/a", row
        elif validation == "Full":
            assert all(goto.isdigit() for goto in gotos) and output_diff.isdigit(), row


def test_the_commit_cell_is_n_a_or_a_short_sha_and_a_row_does_not_share_one_widely():
    from collections import Counter

    rows = _rows()
    for row in rows:
        assert row[1] == "n/a" or re.fullmatch(r"[0-9a-f]{7,40}", row[1]), row

    # One commit that added many rows (0b18a8f3, 2026-12-01) says nothing about any of them.
    shared = Counter(row[1] for row in rows if row[1] != "n/a")
    assert max(shared.values()) <= 3, shared.most_common(3)
