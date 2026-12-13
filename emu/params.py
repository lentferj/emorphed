# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Morpheus parameter numbers, not record indices.

The E-mu Morpheus Operation Manual (p.250) lists the version 1 ranges
2048-2407 (Midimap), 8192-8469 (Preset) and 8704-8940 (Hyper). Counts
below are derived from those inclusive endpoints. Preset Data (p.229)
says to add the Preset Parameter Base to the word's parameter number.
"""

from __future__ import annotations

from dataclasses import dataclass

from emu import banks, records

__all__ = [
    "COMPARE_MODE",
    "HYPERPRESET",
    "KINDS",
    "MIDIMAP",
    "PRESET",
    "RANGES",
    "ParamRange",
    "kind_of",
    "param_for",
    "range_for",
]


@dataclass(frozen=True)
class ParamRange:
    """One record kind's contiguous block of parameter numbers."""

    kind: str
    base: int
    count: int
    citation: str

    @property
    def last(self) -> int:
        """The inclusive upper endpoint in the parameter chart."""
        return self.base + self.count - 1


MIDIMAP = ParamRange(
    banks.Kind.MIDIMAP,
    2048,
    360,
    "Morpheus manual p.250, Midimap Vers. 1 Parms",
)
PRESET = ParamRange(
    banks.Kind.PRESET,
    8192,
    278,
    "Morpheus manual p.229 and p.250, Preset Vers. 1 Parms",
)
HYPERPRESET = ParamRange(
    banks.Kind.HYPERPRESET,
    8704,
    237,
    "Morpheus manual p.250, Hyper Vers. 1 Parms",
)

RANGES: tuple[ParamRange, ...] = (MIDIMAP, PRESET, HYPERPRESET)
KINDS: tuple[str, ...] = tuple(block.kind for block in RANGES)
for _block in RANGES:
    if _block.count != records.WORD_COUNT[_block.kind]:
        raise AssertionError(f"{_block.kind} parameter and word counts differ")

# Master parameters, Morpheus Operation Manual p.250: Compare Mode 0-1.
COMPARE_MODE = 326


def range_for(kind: str) -> ParamRange:
    """Return the documented range or raise LookupError for an unknown kind."""
    for block in RANGES:
        if block.kind == kind:
            return block
    raise LookupError(f"unknown parameter kind: {kind!r}")


def param_for(kind: str, offset: int) -> int:
    """Translate a zero-based record word offset to a parameter number."""
    block = range_for(kind)
    if (
        not isinstance(offset, int)
        or isinstance(offset, bool)
        or not 0 <= offset < block.count
    ):
        raise ValueError(
            f"{kind} offset must be an integer in 0-{block.count - 1}, "
            f"got {offset!r}"
        )
    return block.base + offset


def kind_of(param: int) -> str | None:
    """Return the record kind, or None for other or invalid parameters."""
    if not isinstance(param, int) or isinstance(param, bool):
        return None
    for block in RANGES:
        if block.base <= param <= block.last:
            return block.kind
    return None
