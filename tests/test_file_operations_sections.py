"""`FileOperations.get_section_files`: which section files are decompiled (F-390)."""

from hermes_decompiler.io.FileOperations import FileOperations


def test_a_section_file_without_a_function_name_is_still_listed(tmp_path):
    """99 has two functions named `_` whose sections are `function_10499.hasm`: they were skipped without a word."""
    for name in ("function_1_alpha.hasm", "function_10499.hasm", "function_x.hasm", "notes.txt", "function_7_.hasm"):
        (tmp_path / name).write_text("=> [Function #1]\n")

    files = FileOperations.get_section_files(str(tmp_path), str(tmp_path / "out"))

    assert files == [("function_1_alpha.hasm", 1), ("function_7_.hasm", 7), ("function_10499.hasm", 10499)]
