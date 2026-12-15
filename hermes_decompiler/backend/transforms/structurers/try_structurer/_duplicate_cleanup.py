"""Finds the copies of one cleanup that Hermes makes for a `finally` (F-304, not wired into `TryStructurer` yet).

Babel's `for ... of` close compiles to several copies of `try { cleanup } finally { if (_d) throw _e }`, one per
way out of the loop, each with its own handler. Their try bodies are the same code up to a renaming of registers
(each copy has its own iterator register); their handlers are not (a copy folds `_d` or ends differently), so the
test is on the try bodies alone.
"""

from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import TryRegion
from hermes_decompiler.ir.alpha_equivalence import alpha_equivalent


def _cleanup_block(region: TryRegion) -> tuple[BasicBlock | None, list]:
    """The values of the try body's largest block (the cleanup `if (!_n && it.return != null) ...`); the blocks
    around it (the jump on, the exit tails) differ from copy to copy, so they are not part of the comparison."""

    best: list = []
    best_block = None

    for block in sorted(region.try_body.covered_blocks, key=lambda block: block.address):
        values = [i.value for i in block.instructions if i.value is not None]

        if len(values) > len(best):
            best, best_block = values, block

    return best_block, best


def find_duplicate_cleanup_pairs(processed: list[tuple[dict, TryRegion]]) -> list[tuple[tuple[dict, TryRegion], tuple[dict, TryRegion]]]:
    """`(kept, duplicate)` pairs of regions whose cleanup blocks are alpha-equivalent.

    The copy with the lower handler target is kept: for a `for ... of` it is the one reached by falling out of the
    `catch`, the other is reached through the wide handler. A cleanup of fewer than three values is not compared (a
    lone `Mov` or `Ret` is equal to many things)."""

    ordered = sorted(processed, key=lambda pair: pair[0]["target"])
    cleanups = [_cleanup_block(region) for _, region in ordered]
    values = [cleanup[1] for cleanup in cleanups]
    pairs = []
    taken: set[int] = set()

    for first in range(len(ordered)):
        if first in taken or len(values[first]) < 3:
            continue

        for second in range(first + 1, len(ordered)):
            # Two handlers that protect the same blocks (the wide handler and its twin entry) share the block, a
            # copy is another block.
            if second in taken or cleanups[second][0] is cleanups[first][0]:
                continue

            if len(values[first]) == len(values[second]) and alpha_equivalent(values[first], values[second]):
                pairs.append((ordered[first], ordered[second]))
                taken.add(second)

    return pairs
