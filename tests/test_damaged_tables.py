"""Damaged table entries are bytecode errors, not bare `IndexError` / `ValueError` (F-409)."""
import pytest

from hermes_disassembler.core.Exceptions import HermesBytecodeError
from hermes_disassembler.format import FunctionHeader, StringTable


def test_a_function_header_with_an_unknown_kind_is_a_bytecode_error():
    raw = bytes(11) + bytes([0b1100_0000])  # kind bits 11: no such FunctionKind

    with pytest.raises(HermesBytecodeError):
        FunctionHeader._decode_v98(0, raw)


def test_a_string_entry_pointing_past_the_overflow_table_is_a_bytecode_error():
    raw = (0xFF << 24) | (5 << 1)  # overflow sentinel, overflow index 5

    with pytest.raises(HermesBytecodeError):
        StringTable._resolve_entry(raw, [])
