"""`docs/FINDINGS-INDEX.md` and the rules the findings documents keep (ids are permanent; F-304 round, docs step 2)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import findings_index  # noqa: E402


def test_the_index_is_up_to_date():
    assert findings_index.INDEX.read_text() == findings_index.render(findings_index.all_entries()), (
        "run: python scripts/findings_index.py"
    )


def test_an_id_repeats_only_as_a_part_or_a_remainder():
    assert findings_index.repeated_without_part(findings_index.all_entries()) == []


def test_every_entry_has_a_known_status_and_a_title():
    entries = findings_index.all_entries()

    assert len(entries) >= 181
    for entry in entries:
        assert entry.status in {"Open", "Resolved", "Non-reproducible"}, entry
        assert entry.title, entry


def test_the_next_free_id_is_above_every_entry():
    entries = findings_index.all_entries()

    assert findings_index.next_free_id(entries) > max(entry.number for entry in entries)


def test_an_entry_line_is_parsed_with_its_letter_suffix(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("- **F-153a 98/2216 `getScriptURL` stored the wrong value** (resolved).\n- **F-9 plain.** x\n")

    parsed = findings_index.parse(path, "Resolved")

    assert [(e.id, e.number) for e in parsed] == [("F-153a", 153), ("F-9", 9)]


def test_a_heading_entry_is_parsed(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("## Open: x\n\n### F-304 \u2014 Babel helper\n\ntext\n\n- **F-9 plain.** x\n")

    parsed = findings_index.parse(path, None)

    assert [(e.id, e.title, e.group) for e in parsed] == [("F-304", "Babel helper", "x"), ("F-9", "plain", "x")]


def test_a_heading_entry_has_valid_status_priority_and_category():
    tables = findings_index.field_tables(findings_index.DOCS / "FINDINGS.md")

    assert {"F-304", "F-383"} <= set(tables)
    for entry_id, fields in tables.items():
        assert fields["Status"] in findings_index.STATUSES, (entry_id, fields["Status"])
        assert fields["Priority"].split(" ")[0] in findings_index.PRIORITIES, (entry_id, fields["Priority"])
        assert fields["Category"] in findings_index.CATEGORIES, (entry_id, fields["Category"])


def test_status_is_a_bare_value_and_progress_has_its_own_field():
    tables = findings_index.field_tables(findings_index.DOCS / "FINDINGS.md")

    for entry_id, fields in tables.items():
        assert "(" not in fields["Status"], entry_id
        assert "Progress" in fields, entry_id


def test_a_field_table_is_read_from_the_heading_to_the_next_heading(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text(
        "### F-1 \u2014 One\n\n| Field | Value |\n|---|---|\n| Status | Open |\n| Progress | none |\n\n"
        "### F-2 \u2014 Two\n\n| Field | Value |\n|---|---|\n| Status | Resolved |\n"
    )

    assert findings_index.field_tables(path) == {
        "F-1": {"Status": "Open", "Progress": "none"}, "F-2": {"Status": "Resolved"},
    }


def test_no_open_entry_says_it_is_fixed():
    """A finding whose title says `fixed` belongs in the archive (F-379 to F-402 stayed here for days)."""
    assert findings_index.fixed_but_open(findings_index.all_entries()) == []


def test_fixed_but_open_finds_a_fixed_entry_and_leaves_partly_fixed_alone(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text(
        "- **F-1 Done (fixed 2026-12-01).** x\n- **F-2 Half (partly fixed).** y\n- **F-3 Open (open).** z\n"
        "- **F-4 Both (fixed 2026-12-04, cause is F-5).** w\n"
    )

    found = findings_index.fixed_but_open(findings_index.parse(path, None))

    assert [e.id for e in found] == ["F-1", "F-4"]


def test_the_findings_documents_have_no_broken_links():
    assert findings_index.broken_links(findings_index.DOCS) == []


def test_broken_links_names_a_missing_file_and_ignores_code_and_web_links(tmp_path):
    (tmp_path / "a.md").write_text(
        "[ok](b.md) [gone](missing.md) [web](https://example.org/x.md) `[code](nothing.md)`\n"
    )
    (tmp_path / "b.md").write_text("text\n")

    assert findings_index.broken_links(tmp_path) == ["a.md -> missing.md"]
