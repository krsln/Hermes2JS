"""Comparison of IR trees up to one consistent renaming of registers (F-304).

Hermes emits several copies of one `finally` body that differ only in which register holds a value
(96/775: `r10`, `r8`, `r5`). `alpha_equivalent` treats `rN` identifiers as bound names: two trees are
equal when a one-to-one renaming of registers turns one into the other. Every other identifier, literal
and operator must match exactly. `loc` is ignored."""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from hermes_decompiler.ir.expressions import Identifier

__all__ = ["alpha_equivalent"]

_REGISTER = re.compile(r"r\d+")


def alpha_equivalent(left: Any, right: Any, renaming: dict[str, str] | None = None) -> bool:
    """True when `left` becomes `right` under a one-to-one renaming of registers.

    `renaming` maps left registers to right registers. Pairs in it are kept and new pairs are
    added on success; on failure it is left as it was."""

    forward = dict(renaming) if renaming else {}
    backward = {b: a for a, b in forward.items()}

    if not _compare(left, right, forward, backward):
        return False

    if renaming is not None:
        renaming.update(forward)

    return True


def _compare(left: Any, right: Any, forward: dict[str, str], backward: dict[str, str]) -> bool:
    if type(left) is not type(right):
        return False

    if dataclasses.is_dataclass(left) and not isinstance(left, type):
        if isinstance(left, Identifier) and isinstance(right, Identifier) and _REGISTER.fullmatch(left.name):
            return _bind(left.name, right.name, forward, backward)

        return all(
            _compare(getattr(left, f.name), getattr(right, f.name), forward, backward)
            for f in dataclasses.fields(left)
            if f.name != "loc"
        )

    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(_compare(a, b, forward, backward) for a, b in zip(left, right))

    return bool(left == right)


def _bind(left: str, right: str, forward: dict[str, str], backward: dict[str, str]) -> bool:
    if _REGISTER.fullmatch(right) is None:
        return False

    if forward.get(left, right) != right or backward.get(right, left) != left:
        return False

    forward[left] = right
    backward[right] = left
    return True
