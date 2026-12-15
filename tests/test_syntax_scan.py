"""`scripts/audit/syntax_scan.js`: parses printed files the way `node --check` does (F-307)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_SCAN = Path(__file__).resolve().parent.parent / "scripts" / "audit" / "syntax_scan.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _scan(directory: Path) -> tuple[dict, list[str]]:
    out = subprocess.run(["node", str(_SCAN), str(directory)], capture_output=True, text=True, check=True).stdout
    first, *rest = out.strip().split("\n")
    return json.loads(first), rest


def test_the_scan_counts_valid_goto_and_failing_files_and_skips_raw_files(tmp_path):
    (tmp_path / "function_1_ok.js").write_text("function ok() {\n    return 1;\n}\n")
    (tmp_path / "function_2_goto.js").write_text("function g() {\n    goto label_1;\n}\n")
    (tmp_path / "function_3_bad.js").write_text("function b() {\n    return this.#x;\n}\n")
    (tmp_path / "function_4_bad.js").write_text("function c( {\n")
    (tmp_path / "function_1_ok.raw.js").write_text("this is not javascript\n")

    counts, kinds = _scan(tmp_path)

    assert counts == {"dir": str(tmp_path), "total": 4, "goto": 1, "ok": 1, "failed": 2}
    assert len(kinds) == 2
    assert any("Private field" in kind for kind in kinds)
