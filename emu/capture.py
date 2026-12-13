# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.
#
# emorphed is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.

"""A device-only sweep that reads stored records.

The selection is frozen before any request goes out and the sweep touches
nothing but the three ``read_*`` methods: no file, database, UI or
favourites access, and no selection or write. Every reply has already been
checked by :mod:`emu.bridge`; the body is validated once more here, at the
domain boundary, because this is what a later library insert receives.

Pacing is a **policy, not a measurement**: :data:`emu.bridge.PRESET_GAP` is
a guess transcribed from the manual's advice about preset data in the other
direction, and it is applied conservatively to every kind rather than
inventing a faster hyperpreset or midimap timing. Tests inject a no-op
sleep, because no clock here has been measured against a unit.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from emu import banks, records
from emu import messages as m
from emu.bridge import DEFAULT_TIMEOUT, PRESET_GAP
from emu.device import Device

__all__ = [
    "CaptureFailure",
    "CaptureOutcome",
    "CapturedRecord",
    "capture",
    "selection",
]


@dataclass(frozen=True)
class CapturedRecord:
    """One validated body and the slot it was read from."""

    slot: banks.Slot
    body: bytes


@dataclass(frozen=True)
class CaptureFailure:
    """One slot that was requested and did not yield a record."""

    slot: banks.Slot
    reason: str


@dataclass(frozen=True)
class CaptureOutcome:
    """What a sweep did, including what it never attempted."""

    records: tuple[CapturedRecord, ...]
    failures: tuple[CaptureFailure, ...]
    cancelled: bool
    planned: int
    attempted: int
    unattempted: tuple[banks.Slot, ...]


def selection(
    regions: Sequence[str],
    slots: Sequence[int] = (),
) -> tuple[banks.Slot, ...]:
    """Freeze exactly which slots a sweep will request.

    At least one region is required; there is deliberately no default
    sweep. Repeating a region collapses to its first appearance. When
    ``slots`` is given it must name exactly one distinct region, and its
    numbers are that region's zero-based local numbers. Numbers are
    deduplicated and sorted within the one region; without ``slots`` the
    whole region is selected in index order.
    """
    if not regions:
        raise ValueError("choose at least one region; there is no default")
    ordered: list[banks.Region] = []
    seen: set[str] = set()
    for region_id in regions:
        entry = banks.region(region_id)  # LookupError for an unknown id
        if entry.id not in seen:
            seen.add(entry.id)
            ordered.append(entry)
    if slots:
        if len(ordered) != 1:
            raise ValueError(
                "a slot number needs exactly one distinct region; got "
                + ", ".join(entry.id for entry in ordered)
            )
        entry = ordered[0]
        chosen: list[banks.Slot] = []
        for number in sorted(set(slots)):
            if isinstance(number, bool) or not isinstance(number, int):
                raise ValueError(f"{number!r} is not a slot number")
            if not 0 <= number < entry.count:
                raise LookupError(
                    f"{entry.label} holds {entry.count}, so {number} is "
                    f"not one of them"
                )
            chosen.append(banks.Slot(entry, entry.first + number))
        return tuple(chosen)
    chosen = [
        banks.Slot(entry, entry.first + number)
        for entry in ordered
        for number in range(entry.count)
    ]
    return tuple(chosen)


@dataclass(frozen=True)
class _ReadOutcome:
    """One slot's result: a record, a failure, or both absent on success."""

    record: CapturedRecord | None
    failure: CaptureFailure | None
    abandon_region: bool


def _read_slot(device: Device, slot: banks.Slot) -> _ReadOutcome:
    """Read one slot, turning every expected failure into an outcome.

    A short midimap dump inherits both ``ProtocolError`` and
    ``TimeoutError``; it is a malformed reply, so it is treated as one
    failure rather than as proof that the region is absent, and only a
    bare ``TimeoutError`` asks the caller to abandon the rest of the
    region.
    """
    try:
        words = _read_words(device, slot)
        body = records.validate_body(m.to_words(words), slot.kind)
    except m.ProtocolError as exc:
        return _ReadOutcome(None, CaptureFailure(slot, str(exc)), False)
    except TimeoutError as exc:
        return _ReadOutcome(None, CaptureFailure(slot, str(exc)), True)
    except OSError as exc:
        return _ReadOutcome(None, CaptureFailure(slot, str(exc)), False)
    return _ReadOutcome(CapturedRecord(slot, body), None, False)


def _read_words(device: Device, slot: banks.Slot) -> list[int]:
    """One stored record, by the read method its kind calls for.

    ``read_midimap``'s own default timeout is :data:`emu.bridge.BANK_TIMEOUT`
    (40 s), sized for a whole-bank reply; a capture asks for one stored
    object at a time, so it is bounded here to the ordinary single-request
    timeout instead, the same bound a preset or hyperpreset read already
    gets implicitly. Without this a card-midimap sweep with no card fitted
    would wait 40 s per slot, far past the shutdown grace period.
    """
    if slot.kind == banks.Kind.PRESET:
        return device.read_preset(slot.index)
    if slot.kind == banks.Kind.HYPERPRESET:
        return device.read_hyperpreset(slot.index)
    if slot.kind == banks.Kind.MIDIMAP:
        return device.read_midimap(slot.index, timeout=DEFAULT_TIMEOUT)
    raise ValueError(f"no capture reader for kind {slot.kind!r}")


def capture(
    device: Device,
    selected: Sequence[banks.Slot],
    *,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> CaptureOutcome:
    """Read every selected slot, returning records and bounded failures.

    Cancellation is cooperative between requests, **and is also checked
    right after the request in flight when this call started**: a cancel
    set while the last selected slot's read was still in progress must
    still cancel the sweep, not be mistaken for a sweep that simply ran to
    completion a moment before the user stopped it. A timeout records the
    failing slot, abandons the rest of that slot's region and moves on to
    the next selected region; a protocol or transport error records one
    failure and continues with the next slot. Programming errors are not
    caught. ``attempted`` counts requests actually made and ``planned`` is
    the length of ``selected``; unattempted slots are named explicitly, so
    a partial sweep cannot look complete.

    ``progress`` is called just before each request as
    ``progress(slot, attempted, planned, *, failures, unattempted)``, the
    two keyword counts being what is known at that moment. They are passed
    rather than recomputed by the caller because only the sweep knows
    them, and a progress display that showed a made-up zero would be worse
    than one that showed nothing.
    """
    planned = len(selected)
    found: list[CapturedRecord] = []
    failures: list[CaptureFailure] = []
    unattempted: list[banks.Slot] = []
    abandoned: set[str] = set()
    requested = 0
    cancelled = False

    for position, slot in enumerate(selected):
        if cancel is not None and cancel.is_set():
            cancelled = True
            unattempted.extend(selected[position:])
            break
        if slot.region.id in abandoned:
            unattempted.append(slot)
            continue
        if requested:
            sleep(PRESET_GAP)
        requested += 1
        if progress is not None:
            progress(
                slot,
                requested,
                planned,
                failures=len(failures),
                unattempted=len(unattempted),
            )
        outcome = _read_slot(device, slot)
        if outcome.record is not None:
            found.append(outcome.record)
        if outcome.failure is not None:
            failures.append(outcome.failure)
        if outcome.abandon_region:
            abandoned.add(slot.region.id)
        if cancel is not None and cancel.is_set():
            cancelled = True
            unattempted.extend(selected[position + 1 :])
            break

    return CaptureOutcome(
        records=tuple(found),
        failures=tuple(failures),
        cancelled=cancelled,
        planned=planned,
        attempted=requested,
        unattempted=tuple(unattempted),
    )
