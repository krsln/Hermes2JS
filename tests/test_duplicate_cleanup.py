"""F-304: the copies of one cleanup are found by their try bodies (not wired into `TryStructurer` yet)."""

from __future__ import annotations

from pathlib import Path

from hermes_decompiler.Decompiler import Decompiler
from hermes_decompiler.backend.transforms.structurers.try_structurer._duplicate_cleanup import (
    find_duplicate_cleanup_pairs,
)
from hermes_decompiler.backend.transforms.structurers.try_structurer.try_structurer import TryStructurer


def test_the_post_catch_copy_and_the_exception_copy_of_96_775_are_a_pair(monkeypatch):
    """`0x1cd` (post-`catch` copy, `0x196`) is kept, `0x224` (exception copy, `0x1ed`) is the duplicate; the
    return-path copy (`0x171`) is a `_d`-folded body and pairs with nothing."""
    found: dict = {}

    def run(self):
        processed = []

        for handler in sorted(self.cfg.exception_handlers, key=lambda h: h["end"]):
            region = self._handler_builder.build(handler)

            if region is not None:
                processed.append((handler, region))

        found["pairs"] = [(a[0]["target"], b[0]["target"]) for a, b in find_duplicate_cleanup_pairs(processed)]

    monkeypatch.setattr(TryStructurer, "run", run)
    hasm = (Path(__file__).parent / "data" / "iterator_close_finally_copies_96_775.hasm").read_text()
    Decompiler.render(Decompiler.build_context(hasm, 775, strict=False), verbose=False, raw=False)

    assert found["pairs"] == [(0x1CD, 0x224)]
