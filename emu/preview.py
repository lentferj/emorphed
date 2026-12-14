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

The record's first :data:`NAME_WORDS` words are its name. The load writes
them **last**, after every sound word has read back agreeing, so the name on
the unit's own display is the completion marker a user watching the LCD
sees. Whether the Morpheus refreshes that name on a Parameter Data write is
unmeasured (TODO item 12), and so is the order's freedom from side effects
(that item's B4).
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
    "Progress",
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

#: Writes sent back-to-back before the one gap. The unit already receives a
#: 566-byte Preset Data frame without an inter-byte pause, so eight
#: twelve-byte Parameter Data frames are inside what it handles; the gap
#: itself remains the old guess (TODO item 12 / B5), now charged per burst
#: rather than once per frame. The read-back, not this number, is the
#: evidence that nothing was dropped.
WRITE_BURST = 8

#: A record's name is its first twelve words (``emu.codec``). They are
#: written after every sound word and its read-back, so the LCD name marks
#: the end of the load. The name's own read-back follows within a dozen
#: small frames. Whether the unit repaints the name there is unmeasured.
NAME_WORDS = messages.NAME_CHARS

#: ``progress(phase, done, total)``, called from the worker thread. Phases
#: are ``snapshot``, ``writing``, ``checking``, ``writing name`` and
#: ``checking name``; the interface maps them to sentences and must not
#: assume a particular order beyond the one this module implements.
Progress = Callable[[str, int, int], None]


def _read(
    device: PreviewDevice,
    numbers: Sequence[int],
    *,
    cancel: threading.Event | None,
    phase: str,
    progress: Progress | None = None,
) -> list[int | None]:
    """Read in order, but stop at the first batch that holds a silent word.

    ``read_parameters`` asks every parameter and waits out one timeout per
    silent one, so a unit that is off or on the wrong ID would cost 278
    timeouts (about nine minutes at the default two seconds) before the
    caller learned anything. The result is a prefix: it ends at the first
    batch with a ``None`` in it, and a caller treats every missing offset as
    unanswered.

    The next request goes out only after the previous reply, so the reply
    itself is the pacing; this module adds no sleep between reads.
    """
    values: list[int | None] = []
    start = 0
    size = 1
    while start < len(numbers):
        batch = numbers[start : start + size]
        got = device.read_parameters(batch, cancel=cancel)
        values.extend(got)
        if progress is not None:
            progress(phase, len(values), len(numbers))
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
    progress: Progress | None = None,
) -> Snapshot:
    """Refuse a partial inverse, including a cancelled read sweep."""
    numbers = _numbers(kind)
    values = _read(
        device, numbers, cancel=cancel, phase="snapshot", progress=progress
    )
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


def _verify(  # noqa: PLR0913
    device: PreviewDevice,
    numbers: Sequence[int],
    words: Sequence[int],
    offsets: Sequence[int],
    *,
    phase: str,
    progress: Progress | None,
) -> list[int]:
    """Read back exactly ``offsets``; unreached offsets are mismatches."""
    targets = [numbers[offset] for offset in offsets]
    actual = _read(
        device, targets, cancel=None, phase=phase, progress=progress
    )
    return [
        offset
        for position, offset in enumerate(offsets)
        if position >= len(actual) or actual[position] != words[offset]
    ]


def _write(  # noqa: C901, PLR0912
    device: PreviewDevice,
    source: PreviewPlan | Snapshot,
    cancel: threading.Event | None,
    sleep: Callable[[float], None],
    progress: Progress | None,
) -> LoadResult:
    """Write sound words, verify them, then write and verify the name.

    The name is not attempted when a sound word disagreed or the read-back
    did not reach every written word: a load the unit did not take must not
    repaint the LCD name as if it had. A user cancel still stops at the next
    word and reads back what was already sent.
    """
    numbers = _numbers(source.kind)
    total = len(numbers)
    if len(source.words) != total:
        raise PreviewError(
            f"expected {total} preset words; nothing was written"
        )
    if isinstance(source, PreviewPlan) and source.params != numbers:
        raise PreviewError("invalid preset parameters; nothing was written")

    name_start = min(NAME_WORDS, total)
    body = tuple(range(name_start, total))
    name = tuple(range(name_start))
    words = source.words

    written_offsets: list[int] = []
    cancelled = False
    for done, offset in enumerate(body):
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        if done and done % WRITE_BURST == 0:
            sleep(PARAM_GAP)  # Assumed pacing, not a measurement.
        if progress is not None:
            progress("writing", done, len(body))
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        device.write_parameter(numbers[offset], words[offset])
        written_offsets.append(offset)

    # The same read-back covers everything already sent, cancelled or not.
    mismatches = _verify(
        device,
        numbers,
        words,
        written_offsets,
        phase="checking",
        progress=progress,
    )
    body_whole = not cancelled and len(written_offsets) == len(body)

    name_written: list[int] = []
    if body_whole and not mismatches:
        for done, offset in enumerate(name):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            if progress is not None:
                progress("writing name", done, len(name))
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            device.write_parameter(numbers[offset], words[offset])
            name_written.append(offset)
        if name_written:
            mismatches.extend(
                _verify(
                    device,
                    numbers,
                    words,
                    name_written,
                    phase="checking name",
                    progress=progress,
                )
            )

    written = len(written_offsets) + len(name_written)
    return LoadResult(tuple(sorted(mismatches)), cancelled, written)


def load(
    device: PreviewDevice,
    preview_plan: PreviewPlan,
    *,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: Progress | None = None,
) -> LoadResult:
    """Load a planned preset after the caller has taken a snapshot."""
    return _write(device, preview_plan, cancel, sleep, progress)


def restore(
    device: PreviewDevice,
    snapshot: Snapshot,
    *,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: Progress | None = None,
) -> LoadResult:
    """Put the original live words back and check every attempted write."""
    return _write(device, snapshot, cancel, sleep, progress)
