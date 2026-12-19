"""`scripts/decompile_sections.py` answers a wrong argument with an error line and exit 1, not a traceback (F-407)."""
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "decompile_sections.py"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args, "--log-level", "ERROR"],
        capture_output=True, text=True, cwd=_ROOT, env={"PYTHONPATH": str(_ROOT), "PATH": ""},
    )


def _assert_clean_failure(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "ERROR" in result.stderr


def test_an_output_path_that_cannot_be_created_is_an_error_line(tmp_path):
    (tmp_path / "in").mkdir()
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")

    _assert_clean_failure(_run("-i", str(tmp_path / "in"), "-o", str(blocker / "out")))


def test_an_input_that_is_a_file_is_an_error_line(tmp_path):
    a_file = tmp_path / "in.hasm"
    a_file.write_text("x")

    _assert_clean_failure(_run("-i", str(a_file), "-o", str(tmp_path / "out")))


def test_a_start_after_the_end_is_an_error_line(tmp_path):
    (tmp_path / "in").mkdir()

    _assert_clean_failure(_run("-i", str(tmp_path / "in"), "-o", str(tmp_path / "out"), "--start", "5", "--end", "1"))
