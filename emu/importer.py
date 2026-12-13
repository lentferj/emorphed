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

"""Reading a file into an ordered, lossless list of native records.

This is the library's reading half, not its storing half. It answers what a
file held -- every complete native record in the order it appeared, plus a
plain account of everything that was *not* one -- and leaves duplicate
policy, names and the database to callers. Two occurrences of the same
slot are two entries here on purpose: a file can legitimately carry two
different bodies for one address, and only a later duplicate policy may
decide what to do about them.

Nothing here rewrites the input. A raw stream is cut at its own frame
boundaries; an ``.sqs`` container is handed to the shared reader and its
payloads are walked once. A Standard MIDI File is walked by
:mod:`emu.smf`, event by event, because an ``F0`` event carries a
variable-length size and may continue across ``F7`` events -- its SysEx is
then handed to the same splitter a raw stream gets, so one record reader
serves all three formats.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from emu import banks, records, smf
from vinsynlib import sysex

__all__ = [
    "ImportIssue",
    "ImportSource",
    "ImportedRecord",
    "read_import",
]

#: A Standard MIDI File announces itself with this chunk id. A renamed file
#: is refused by suffix as well; content wins over the name.
_MTHD = b"MThd"

#: Names that mean "a MIDI sequencer file" to this build.
_MIDI_SUFFIXES = (".mid", ".midi")

_SYSEX_START = b"\xf0"


@dataclass(frozen=True)
class ImportedRecord:
    """One whole native record, with the address and origin it came from."""

    slot: banks.Slot
    body: bytes
    #: One-based position of the frame inside its stream or segment.
    frame_ordinal: int
    #: One-based ``FORM`` ordinal for an ``.sqs`` bank, ``None`` for a raw
    #: stream or an unbanked container prefix.
    segment_ordinal: int | None
    device_id: int
    version: int


@dataclass(frozen=True)
class ImportIssue:
    """One thing a source could not turn into a record, and where it was."""

    location: str
    category: str
    detail: str


@dataclass(frozen=True)
class ImportSource:
    """What one file held, in source order, with its diagnostics."""

    path: str
    format: str
    records: tuple[ImportedRecord, ...]
    issues: tuple[ImportIssue, ...]
    foreign_frames: int
    other_messages: int
    native_bodies: int = 0
    mixed_bodies: int = 0
    dropped: int = 0


@dataclass
class _Tally:
    """A growing account while one source is walked."""

    records: list[ImportedRecord] = field(default_factory=list)
    issues: list[ImportIssue] = field(default_factory=list)
    foreign_frames: int = 0
    other_messages: int = 0


def _not_a_midi_file(path: str, data: bytes) -> ValueError:
    """A ``.mid`` name over bytes that are not a Standard MIDI File."""
    found = "an empty file" if not data else f"{data[:8]!r}"
    return ValueError(
        f"{path}: named like a Standard MIDI File but does not begin with "
        f"MThd; it starts with {found}"
    )


def _unknown_magic(path: str, data: bytes) -> ValueError:
    found = "an empty file" if not data else f"{data[:8]!r}"
    return ValueError(
        f"{path}: not a raw SysEx stream: starts with {found}, not F0; "
        f"unknown container"
    )


def _frame_location(label: str, ordinal: int) -> str:
    return f"{label} frame {ordinal}" if label else f"frame {ordinal}"


def _add_skipped(tally: _Tally, label: str, count: int) -> None:
    tally.issues.append(
        ImportIssue(
            location=label or "stream",
            category="skipped",
            detail=f"{count} bytes outside any complete F0 ... F7 frame",
        )
    )


def _process_frame(
    tally: _Tally,
    frame: bytes,
    ordinal: int,
    segment_ordinal: int | None,
    label: str,
) -> None:
    """Classify one frame the splitter handed over, in source order."""
    decoded = records.decode_frame(frame)
    location = _frame_location(label, ordinal)
    if decoded.category == records.RECORD:
        native = cast(records.NativeRecord, decoded.record)
        tally.records.append(
            ImportedRecord(
                slot=banks.Slot(
                    region=banks.region_for(native.kind, native.index),
                    index=native.index,
                ),
                body=native.body,
                frame_ordinal=ordinal,
                segment_ordinal=segment_ordinal,
                device_id=native.device_id,
                version=native.version,
            )
        )
        return
    if decoded.category == records.OTHER:
        tally.other_messages += 1
        return
    if decoded.category == records.FOREIGN:
        tally.foreign_frames += 1
        return
    tally.issues.append(
        ImportIssue(
            location=location,
            category=decoded.category,
            detail=decoded.detail,
        )
    )


def _process_span(
    tally: _Tally,
    data: bytes,
    segment_ordinal: int | None,
    label: str,
) -> None:
    """Walk one byte span once, recovering complete frames after damage."""
    split = sysex.split_frames_resync(data)
    if split.skipped:
        _add_skipped(tally, label, split.skipped)
    for ordinal, frame in enumerate(split.frames, start=1):
        _process_frame(tally, frame.data, ordinal, segment_ordinal, label)


def _read_raw(path: str, data: bytes) -> ImportSource:
    tally = _Tally()
    _process_span(tally, data, segment_ordinal=None, label="")
    return ImportSource(
        path=path,
        format="syx",
        records=tuple(tally.records),
        issues=tuple(tally.issues),
        foreign_frames=tally.foreign_frames,
        other_messages=tally.other_messages,
    )


def _add_container_issues(tally: _Tally, source: sysex.SqsFile) -> None:
    if source.native_bodies:
        tally.issues.append(
            ImportIssue(
                location="container",
                category="native",
                detail=(
                    f"{source.native_bodies} native body/bodies without a "
                    f"complete SysEx frame were skipped"
                ),
            )
        )
    if source.dropped:
        tally.issues.append(
            ImportIssue(
                location="container",
                category="dropped",
                detail=(
                    f"{source.dropped} bytes were dropped while resyncing "
                    f"the container scan"
                ),
            )
        )
    if not source.stream:
        tally.issues.append(
            ImportIssue(
                location="container",
                category="empty",
                detail="the container carried no SysEx frames",
            )
        )


def _read_sqs(path: str, data: bytes) -> ImportSource:
    source = sysex.read_sqs_bytes(data)
    tally = _Tally()
    joined = b"".join(source.banks)
    if source.stream.endswith(joined):
        # In the listed dialect the frames before the first FORM are in
        # ``stream`` but in no bank. They are a prefix, not a second copy of
        # the banks: peel them off once, then walk each bank once. A banked
        # container has no such prefix (``joined`` is the whole stream).
        prefix = source.stream[: len(source.stream) - len(joined)]
        if prefix:
            _process_span(
                tally, prefix, segment_ordinal=None, label="unassigned"
            )
        for ordinal, bank in enumerate(source.banks, start=1):
            _process_span(
                tally,
                bank,
                segment_ordinal=ordinal,
                label=f"FORM {ordinal}",
            )
    else:
        # The payloads do not line up with the stream, so the bank
        # association cannot be trusted. Read the stream once rather than
        # guess offsets, and say what was lost.
        _process_span(tally, source.stream, segment_ordinal=None, label="")
        tally.issues.append(
            ImportIssue(
                location="container",
                category="banks",
                detail=(
                    "the bank payloads are not a suffix of the container "
                    "stream; records are unassigned to FORMs"
                ),
            )
        )
    _add_container_issues(tally, source)
    return ImportSource(
        path=path,
        format="sqs",
        records=tuple(tally.records),
        issues=tuple(tally.issues),
        foreign_frames=tally.foreign_frames,
        other_messages=tally.other_messages,
        native_bodies=source.native_bodies,
        mixed_bodies=source.mixed_bodies,
        dropped=source.dropped,
    )


def _read_midi(path: str, data: bytes) -> ImportSource:
    """A Standard MIDI File: its SysEx, walked event by event.

    The file's own accounting (a truncated track, an unterminated SysEx, an
    alien chunk) becomes an issue on the same list a raw stream uses, so a
    partly damaged file still yields the records it did carry.
    """
    try:
        parsed = smf.read_sysex(data)
    except smf.SmfError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    tally = _Tally()
    for problem in parsed.issues:
        tally.issues.append(
            ImportIssue(location="SMF", category="smf", detail=problem)
        )
    _process_span(
        tally, b"".join(parsed.chunks), segment_ordinal=None, label=""
    )
    if not parsed.chunks:
        tally.issues.append(
            ImportIssue(
                location="SMF",
                category="empty",
                detail="the file carried no SysEx events; its notes were "
                "stepped over and nothing was read",
            )
        )
    return ImportSource(
        path=path,
        format="mid",
        records=tuple(tally.records),
        issues=tuple(tally.issues),
        foreign_frames=tally.foreign_frames,
        other_messages=tally.other_messages,
    )


def read_import(path: str) -> ImportSource:
    """Read one file into ordered records and diagnostics.

    The file is read once. Content decides the format first: a Standard
    MIDI File is walked as one even under a ``.syx`` name, a MidiQuest
    container is handed to the shared ``.sqs`` reader, and anything else
    must begin with the ``F0`` of a raw SysEx stream. A malformed or
    unknown source raises :class:`ValueError` (the shared ``.sqs`` refusals
    included); a partly damaged source returns the records it could prove
    plus an issue for each refusal.
    """
    with open(path, "rb") as handle:
        data = handle.read()
    if data.startswith(_MTHD):
        return _read_midi(path, data)
    if path.lower().endswith(_MIDI_SUFFIXES):
        raise _not_a_midi_file(path, data)
    if sysex.is_sqs(data):
        return _read_sqs(path, data)
    if not data.startswith(_SYSEX_START):
        raise _unknown_magic(path, data)
    return _read_raw(path, data)
