"""Builds `docs/FINDINGS-INDEX.md` from `docs/FINDINGS.md` and `docs/FINDINGS-archive.md`.

    python scripts/findings_index.py           # rewrite the index
    python scripts/findings_index.py --check   # exit 1 when the committed index is stale

An entry is a list item that starts `- **F-<n> ` or a heading `### F-<n> \u2014 <title>`. The status comes from where it stands: an open finding in
`FINDINGS.md`, a resolved one in the archive's entry list, a non-reproducible one in the archive's section
"Entries that no longer reproduce". Appendices of the archive hold history rows, not entries, and are skipped.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
INDEX = DOCS / "FINDINGS-INDEX.md"

_ENTRY = re.compile(r"^- \*\*(F-(\d+)(?:[a-z]|\([a-z]\))?)(?: |\*)")
_HEADING = re.compile(r"^### (F-(\d+)(?:[a-z]|\([a-z]\))?) \u2014 (.+)$")
STATUSES = {"Open", "Investigating", "In progress", "Resolved", "Won't fix", "Non-reproducible"}
PRIORITIES = {"P0", "P1", "P2", "P3"}
CATEGORIES = {
    "Control Flow", "Register and Data Flow", "Exception Handling", "Iterator and Destructuring",
    "Generator and Async", "Expression Reconstruction", "Bytecode Compatibility", "Code Structure", "Performance",
}
_PART = re.compile(r"\b(part|remainder)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Entry:
    id: str
    number: int
    status: str
    group: str
    title: str
    file: str
    line: int


def parse(path: Path, resolved_status: str | None) -> list[Entry]:
    """The entries of one document. `resolved_status` is the status of entries outside any `##` section
    (None for `FINDINGS.md`, whose entries are all open and are grouped by their `## Open:` heading)."""

    lines = path.read_text().split("\n")
    entries: list[Entry] = []
    section = ""

    for number, line in enumerate(lines, start=1):
        if line.startswith("## "):
            section = line[3:].strip()
            continue

        match = _ENTRY.match(line)
        heading = _HEADING.match(line)
        if match is None and heading is None:
            continue

        entry_id, entry_number = (match or heading).group(1), int((match or heading).group(2))  # type: ignore[union-attr]

        if resolved_status is None:
            status, group = "Open", section.removeprefix("Open: ")
        elif not section:
            status, group = resolved_status, ""
        elif section.startswith("Entries that no longer reproduce"):
            status, group = "Non-reproducible", ""
        else:
            continue

        title = _cut(heading.group(3).strip()) if heading else _title(lines, number - 1, entry_id)
        entries.append(Entry(entry_id, entry_number, status, group, title, path.name, number))

    return entries


def _title(lines: list[str], at: int, entry_id: str) -> str:
    """The bold span after the id, up to the closing `**` (it can run over the next lines), cut at 110 characters."""

    first = lines[at].strip()
    if re.match(r"- \*\*" + re.escape(entry_id) + r"\*\*", first):
        # Only the id is bold: the title is the rest of this line.
        return _cut(first.split("**", 2)[2].strip().rstrip("."))

    text = " ".join(part.strip() for part in lines[at:at + 3])
    span = re.match(r"- \*\*" + re.escape(entry_id) + r"\s*(.*?)\*\*\s*(.*)", text)
    title = (span.group(1) or span.group(2)) if span else text[len(entry_id) + 5:]
    return _cut(title.strip().rstrip("."))


def _cut(title: str) -> str:
    return title if len(title) <= 110 else title[:107].rstrip() + "..."


def field_tables(path: Path) -> dict[str, dict[str, str]]:
    """`{id: {field: value}}` for every `### F-n` entry that has a `| Field | Value |` table."""

    tables: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None

    for line in path.read_text().split("\n"):
        heading = _HEADING.match(line)
        if heading:
            current = {}
            tables[heading.group(1)] = current
        elif line.startswith("#"):
            current = None
        elif current is not None and line.startswith("| ") and not line.startswith(("| Field", "|---")):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|", 1)]
            if len(cells) == 2:
                current[cells[0]] = cells[1]

    return {entry_id: fields for entry_id, fields in tables.items() if fields}


def all_entries() -> list[Entry]:
    return parse(DOCS / "FINDINGS.md", None) + parse(DOCS / "FINDINGS-archive.md", "Resolved")


def next_free_id(entries: list[Entry]) -> int:
    """The highest id mentioned anywhere in the two documents, plus one."""

    mentioned = [
        int(n) for name in ("FINDINGS.md", "FINDINGS-archive.md")
        for n in re.findall(r"\bF-(\d+)\b", (DOCS / name).read_text())
    ]

    return max(mentioned + [entry.number for entry in entries]) + 1


def repeated_without_part(entries: list[Entry]) -> list[Entry]:
    """Entries that repeat an id of the same file without saying they are a part or a remainder."""

    seen: set[tuple[str, str]] = set()
    bad = []

    for entry in entries:
        key = (entry.file, entry.id)
        if key in seen and not _PART.search(entry.title):
            bad.append(entry)
        seen.add(key)

    return bad


def fixed_but_open(entries: list[Entry]) -> list[Entry]:
    """Open entries whose title says `fixed` (not `partly fixed`): a fixed finding moves to the archive."""

    return [
        e for e in entries
        if e.status == "Open" and re.search(r"\((?:[^)]*, )?fixed\b", e.title) and "partly" not in e.title
    ]


def broken_links(docs: Path) -> list[str]:
    """`file -> target` for every Markdown link to a local `.md` file that does not exist (links in code spans
    and web links are not checked)."""

    broken = []
    for doc in sorted(docs.glob("*.md")):
        text = re.sub(r"`[^`\n]*`", "", doc.read_text())
        for target in re.findall(r"\]\(([^)\s#]+\.md)(?:#[^)]*)?\)", text):
            if not target.startswith("http") and not (doc.parent / target).exists():
                broken.append(f"{doc.name} -> {target}")

    return broken


def render(entries: list[Entry]) -> str:
    def cell(text: str) -> str:
        return text.replace("|", "\\|")

    out = [
        "# Findings index",
        "",
        "Generated by `python scripts/findings_index.py` from [`FINDINGS.md`](FINDINGS.md) and "
        "[`FINDINGS-archive.md`](FINDINGS-archive.md); do not edit it by hand. Finding ids are permanent and are "
        "never reused. A part or remainder of a finding repeats its id.",
        "",
        f"Next free id: **F-{next_free_id(entries)}**.",
        "",
    ]
    by_status: dict[str, list[Entry]] = {}
    for entry in entries:
        by_status.setdefault(entry.status, []).append(entry)

    out += ["## By status", "", "| Status | Entries | Where |", "|---|---|---|"]
    where = {"Open": "FINDINGS.md", "Resolved": "FINDINGS-archive.md", "Non-reproducible": "FINDINGS-archive.md"}
    for status in ("Open", "Resolved", "Non-reproducible"):
        out.append(f"| {status} | {len(by_status.get(status, []))} | `{where[status]}` |")
    out.append("")

    for status in ("Open", "Resolved", "Non-reproducible"):
        group = sorted(by_status.get(status, []), key=lambda e: (e.number, e.line))
        out += [f"## {status}", "", "| Id | Group | Title |", "|---|---|---|"]
        out += [
            f"| {e.id} | {cell(e.group)} | {cell(e.title)} |" for e in group
        ]
        out.append("")

    return "\n".join(out)


def main(argv: list[str]) -> int:
    text = render(all_entries())

    if "--check" in argv:
        if not INDEX.exists() or INDEX.read_text() != text:
            print("docs/FINDINGS-INDEX.md is stale: run python scripts/findings_index.py")
            return 1
        return 0

    INDEX.write_text(text)
    print(f"wrote {INDEX} ({len(all_entries())} entries)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
