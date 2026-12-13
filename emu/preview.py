# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Preview a preset in the live edit buffer, never in a stored slot.

Take a complete snapshot before the first load and keep it for restore.
Parameter Data has no acknowledgement: only an agreeing Parameter Request
read-back is evidence that a word took (manual p.234). Both directions use
only the preset parameter range (pp.229, 250), never a store message.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from emu import banks, messages, params, records
from emu.bridge import PARAM_GAP

__all__ = [
    "LoadResult",
    "PreviewDevice",
    "PreviewError",
    "PreviewPlan",
    "Snapshot",
    "load",
    "plan",
    "restore",
    "snapshot",
]


class PreviewDevice(Protocol):
    def read_parameters(
        self,
        param_numbers: Sequence[int],
        *,
        cancel: threading.Event | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> list[int | None]: ...

    def write_parameter(self, param: int, value: int) -> None: ...


class PreviewError(ValueError):
    """A preview refusal or an incomplete snapshot."""


@dataclass(frozen=True)
class PreviewPlan:
    kind: str
    base: int
    words: tuple[int, ...]
    params: tuple[int, ...]
    count: int


@dataclass(frozen=True)
class Snapshot:
    kind: str
    words: tuple[int, ...]


@dataclass(frozen=True)
class LoadResult:
    """Written counts attempts; mismatches are silent or differing offsets."""

    mismatches: tuple[int, ...]
    cancelled: bool
    written: int


#: Reads per request batch after the first. The first batch is one word: a
#: unit that does not answer is found by one timeout, not by 278 of them.
READ_BATCH = 8


def _read(
    device: PreviewDevice,
    numbers: Sequence[int],
    *,
    cancel: threading.Event | None,
    sleep: Callable[[float], None],
) -> list[int | None]:
    """Read in order, but stop at the first batch that holds a silent word.

    ``read_parameters`` asks every parameter and waits out one timeout per
    silent one, so a unit that is off or on the wrong ID would cost 278
    timeouts (about nine minutes at the default two seconds) before the
    caller learned anything. The result is a prefix: it ends at the first
    batch with a ``None`` in it, and a caller treats every missing offset as
    unanswered.
    """
    values: list[int | None] = []
    start = 0
    size = 1
    while start < len(numbers):
        batch = numbers[start : start + size]
        got = device.read_parameters(batch, cancel=cancel, sleep=sleep)
        values.extend(got)
        if len(got) < len(batch) or any(value is None for value in got):
            break
        start += len(batch)
        size = READ_BATCH
    return values


def _numbers(kind: str) -> tuple[int, ...]:
    if kind != banks.Kind.PRESET:
        raise PreviewError(
            "preview covers presets in this version; hyperpreset and midimap "
            "preview are not offered"
        )
    return tuple(params.param_for(kind, i) for i in range(params.PRESET.count))


def plan(record: bytes, kind: str) -> PreviewPlan:
    """Check the entire library body before any device exchange."""
    numbers = _numbers(kind)
    try:
        body = records.validate_body(record, kind)
    except messages.ProtocolError as exc:
        raise PreviewError(str(exc)) from exc
    words = tuple(messages.from_words(body))
    return PreviewPlan(kind, numbers[0], words, numbers, len(numbers))


def snapshot(
    device: PreviewDevice,
    kind: str,
    *,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Snapshot:
    """Refuse a partial inverse, including a cancelled read sweep."""
    numbers = _numbers(kind)
    values = _read(device, numbers, cancel=cancel, sleep=sleep)
    words = []
    for offset in range(len(numbers)):
        value = values[offset] if offset < len(values) else None
        if value is None:
            reason = "the unit did not answer"
            if cancel is not None and cancel.is_set():
                reason = "snapshot cancelled"
            raise PreviewError(
                f"{reason} at offset {offset}; nothing was written"
            )
        words.append(value)
    return Snapshot(kind, tuple(words))


def _write(
    device: PreviewDevice,
    source: PreviewPlan | Snapshot,
    cancel: threading.Event | None,
    sleep: Callable[[float], None],
    progress: Callable[[int, int], None] | None,
) -> LoadResult:
    numbers = _numbers(source.kind)
    total = len(numbers)
    if len(source.words) != total:
        raise PreviewError(
            f"expected {total} preset words; nothing was written"
        )
    if isinstance(source, PreviewPlan) and source.params != numbers:
        raise PreviewError("invalid preset parameters; nothing was written")

    written = 0
    for number in numbers:
        if cancel is not None and cancel.is_set():
            break
        if written:
            sleep(PARAM_GAP)  # Assumed pacing, not a measurement.
        if progress is not None:
            progress(written, total)
        if cancel is not None and cancel.is_set():
            break
        device.write_parameter(number, source.words[written])
        written += 1

    # Cancellation stops writes, not the evidence for those already sent.
    # A silent unit ends the read-back at its first silent batch; every
    # offset it did not reach counts as a mismatch, never as agreement.
    actual = _read(device, numbers[:written], cancel=None, sleep=sleep)
    mismatches = tuple(
        i
        for i in range(written)
        if i >= len(actual) or actual[i] != source.words[i]
    )
    return LoadResult(mismatches, written < total, written)


def load(
    device: PreviewDevice,
    preview_plan: PreviewPlan,
    *,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[int, int], None] | None = None,
) -> LoadResult:
    """Load a planned preset after the caller has taken a snapshot."""
    return _write(device, preview_plan, cancel, sleep, progress)


def restore(
    device: PreviewDevice,
    snapshot: Snapshot,
    *,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> LoadResult:
    """Put the original live words back and check every attempted write."""
    return _write(device, snapshot, cancel, sleep, None)
