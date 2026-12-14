# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Grouping one parsed file's presets by the region they came from.

This is the reading half of a file send: pure, no MIDI, and no files
opened here beyond the caller's already-read source. It turns an
:class:`emu.importer.ImportSource` into the source groups a caller can
offer, the per-group :class:`emu.loadplan.SourceItem` lists a planner
can take, and a whole-bank mapping onto P-RAM. It decides no destination
policy and refuses nothing on a caller's behalf: whether a group may be
sent, and where, is for the caller and the fence downstream.

A file can carry presets from RAM, ROM and a card in one stream, and the
same slot twice, with a different body the second time. Both facts are
kept: groups are in first-appearance order, their numbers are in file
order, and duplicates are records, not mistakes to tidy away. A group's
``count`` is therefore a record count, not the number of distinct slots.
Names are decoded from each body itself, exactly as the library import
decodes them; no name is invented for a body that has none.
"""

from __future__ import annotations

from dataclasses import dataclass

from emu import banks
from emu import syxdb as libdb
from emu.importer import ImportedRecord, ImportSource
from emu.loadplan import SourceItem

__all__ = [
    "REGION_ID",
    "SourceGroup",
    "groups",
    "items_for",
    "non_preset_count",
    "preset_records",
    "whole_bank_mapping",
]

#: The destination region a whole-bank mapping aims at: writable RAM.
REGION_ID = "P-RAM"


@dataclass(frozen=True)
class SourceGroup:
    """One source region a file's preset records came from."""

    region_id: str
    numbers: tuple[int, ...]  # the source display numbers in file order

    @property
    def label(self) -> str:
        """The region's display label, e.g. ``Presets, ROM``."""
        return banks.region(self.region_id).label

    @property
    def count(self) -> int:
        """How many preset records the file holds for this region."""
        return len(self.numbers)

    def choice_label(self) -> str:
        """One line naming the region and how much of it the file holds."""
        return f"{self.region_id} — {self.count} preset(s)"


def preset_records(source: ImportSource) -> tuple[ImportedRecord, ...]:
    """The source's preset records, in file order, duplicates kept."""
    return tuple(
        record
        for record in source.records
        if record.slot.kind == banks.Kind.PRESET
    )


def non_preset_count(source: ImportSource) -> int:
    """How many of the source's records are not presets."""
    return sum(
        1 for record in source.records if record.slot.kind != banks.Kind.PRESET
    )


def groups(source: ImportSource) -> tuple[SourceGroup, ...]:
    """One group per preset region, in first-appearance order.

    The numbers are each record's display number within its region, in
    file order and with duplicates kept, so ``count`` is a record count
    rather than a count of distinct slots.
    """
    by_region: dict[str, list[int]] = {}
    for record in preset_records(source):
        by_region.setdefault(record.slot.region.id, []).append(
            record.slot.number
        )
    return tuple(
        SourceGroup(region_id, tuple(numbers))
        for region_id, numbers in by_region.items()
    )


def items_for(source: ImportSource, region_id: str) -> tuple[SourceItem, ...]:
    """The file's preset records from one region, as planner items.

    ``source_slot`` and the number in ``source_label`` are the record's
    display number within its region (``Slot.number``), never its SysEx
    index: a ROM preset at wire index 128 is ``P-ROM 000``. Raises
    :class:`ValueError` naming the region when the file holds none of
    it.
    """
    records = tuple(
        record
        for record in preset_records(source)
        if record.slot.region.id == region_id
    )
    if not records:
        raise ValueError(f"no {region_id} preset records in {source.path}")
    return tuple(
        SourceItem(
            body=bytes(record.body),
            name=libdb.CODEC.name(record.body, record.slot.kind).rstrip(),
            source_label=f"{region_id} {record.slot.number:03d}",
            source_slot=record.slot.number,
        )
        for record in records
    )


def whole_bank_mapping(count: int) -> tuple[tuple[int, int], ...]:
    """Pair the first ``count`` items onto P-RAM slots in file order.

    A source larger than P-RAM yields only the first 128 assignments.
    The caller must compare ``len(mapping)`` with ``count`` and say so
    when they differ; this function never silently claims to place
    everything.
    """
    slots = banks.region(REGION_ID).count
    return tuple((i, i) for i in range(min(count, slots)))
