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
