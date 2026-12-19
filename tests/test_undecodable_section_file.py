"""A section file that is not UTF-8 text must not take the whole batch down (F-406)."""
from hermes_decompiler.io import FileOperations


def _write(directory, name, data: bytes) -> str:
    path = directory / name
    path.write_bytes(data)
    return str(path)


def test_build_batch_tables_skips_a_file_that_cannot_be_decoded(tmp_path):
    _write(tmp_path, "function_1_a.hasm", b"garbage\x00\xff")

    FileOperations.build_batch_tables(str(tmp_path), [("function_1_a.hasm", 1)])


def test_process_section_reports_a_file_that_cannot_be_decoded_as_a_failure(tmp_path):
    path = _write(tmp_path, "function_1_a.hasm", b"garbage\x00\xff")

    assert FileOperations.process_section(1, path, str(tmp_path / "out"), "function_1_a", False, False, False) is False
