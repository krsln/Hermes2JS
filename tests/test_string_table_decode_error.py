"""A string-table entry whose bytes do not decode is a bytecode error, not a bare `UnicodeDecodeError` (F-408)."""
import pytest

from hermes_disassembler.core.Exceptions import HermesBytecodeError
from hermes_disassembler.format.StringTable import StringKindRun, StringTable, StringTableEntry


def _table(raw: bytes, is_utf16: bool) -> StringTable:
    length = len(raw) // 2 if is_utf16 else len(raw)
    return StringTable(
        entries=(StringTableEntry(is_utf16=is_utf16, offset=0, length=length, is_overflowed=False),),
        storage=raw,
        string_kinds=(StringKindRun(is_identifier=False, count=1),),
        literal_value_buffer_offset=0,
        object_key_buffer_offset=0,
        object_value_or_shape_table_offset=0,
        bigint_table_offset=0,
    )


def test_an_ascii_entry_with_a_high_byte_is_a_bytecode_error():
    with pytest.raises(HermesBytecodeError):
        _table(b"ab\xe2", is_utf16=False).resolve(0)


def test_a_utf16_entry_with_a_lone_surrogate_is_a_bytecode_error():
    with pytest.raises(HermesBytecodeError):
        _table(b"\x00\xd8", is_utf16=True).resolve(0)


def test_a_function_that_reads_outside_the_tables_is_a_bytecode_error(monkeypatch):
    """`format_bundle` names the function and raises `HermesBytecodeError` for what a damaged operand does."""
    from types import SimpleNamespace

    from hermes_disassembler.emit import HasmWriter
    from hermes_disassembler.format import FunctionHeader

    monkeypatch.setattr(FunctionHeader, "parse_function_headers", lambda data, header: [object()])
    monkeypatch.setattr(
        HasmWriter, "resolve_overflowed_headers",
        lambda data, header, entries: [SimpleNamespace(offset=0, bytecode_size_in_bytes=0)],
    )
    monkeypatch.setattr(HasmWriter, "decode_function", lambda *args: [])

    def damaged(*args):
        raise IndexError("tuple index out of range")

    monkeypatch.setattr(HasmWriter, "format_function", damaged)

    with pytest.raises(HermesBytecodeError, match="function #0"):
        HasmWriter.format_bundle(b"", None, None, 96)
