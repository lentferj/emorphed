# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""The SysEx inside a Standard MIDI File, without interpreting the music.

A Standard MIDI File is a header chunk (``MThd``) and one or more track
chunks (``MTrk``). A track is a stream of ``delta-time``, ``event`` pairs,
and a SysEx event's payload is **not** a raw ``F0`` ... ``F7`` message: the
status byte is the event type, the payload follows a variable-length size,
and the terminating ``F7`` may arrive in a *separate* event -- with a
different delta time -- or inside an ``F7`` "escape" event that carries
arbitrary bytes. Scanning such a file for ``F0`` ... ``F7`` would merge two
messages that merely sit next to each other and would drop one split across
events, so this module walks the events instead.

What it returns is exactly what a raw stream would have carried: the
complete SysEx messages, in file order, plus the escaped byte strings an
``F7`` escape event held. Interpreting those bytes as E-mu records is
:mod:`emu.records`' job, not this one's. Nothing here checks a checksum,
rewrites an event or drops a note: the notes are simply stepped over.

The layout is the one the MIDI 1.0 specification gives in its Standard
MIDI File chapter; no E-mu document is involved, and nothing here is
verified against a unit.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["SmfError", "SmfSysEx", "read_sysex"]

#: The two chunk ids a Standard MIDI File may carry.
HEADER_ID = b"MThd"
TRACK_ID = b"MTrk"

#: A header chunk is at least six bytes: format, tracks, division.
HEADER_BYTES = 6

#: A variable-length quantity is at most four bytes (MIDI 1.0).
MAX_VLQ_BYTES = 4

#: Data bytes after a channel status byte, by the message's high nibble.
#: ``C0`` (program change) and ``D0`` (channel pressure) take one.
_CHANNEL_DATA_BYTES = {0xC0: 1, 0xD0: 1}

#: Data bytes after a system-common status byte. Real-time bytes (``F8``
#: and above) take none.
_SYSTEM_DATA_BYTES = {0xF1: 1, 0xF2: 2, 0xF3: 1}

#: The meta event that ends a track.
_META_END_OF_TRACK = 0x2F


class SmfError(ValueError):
    """A file that cannot be walked as a Standard MIDI File."""


@dataclass(frozen=True)
class SmfSysEx:
    """What a Standard MIDI File carried, in file order.

    ``chunks`` holds complete SysEx messages (each begins ``F0`` and ends
    ``F7``) and the raw bytes of any ``F7`` escape event, which may carry a
    whole message, part of one, or something else entirely. ``issues``
    names every place the walk could not follow the file; a file that
    needed one still returns the chunks before it.
    """

    format: int
    division: int
    tracks: int
    chunks: tuple[bytes, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass
class _Walk:
    """An account while one track is stepped through."""

    chunks: list[bytes] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def _vlq(data: bytes, position: int, what: str) -> tuple[int, int]:
    """One variable-length quantity: seven bits a byte, high bit continues."""
    value = 0
    for _ in range(MAX_VLQ_BYTES):
        if position >= len(data):
            raise SmfError(
                f"a {what} runs past the end of its track at byte {position}"
            )
        byte = data[position]
        position += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, position
    raise SmfError(
        f"a {what} at byte {position} is longer than four bytes, which no "
        f"valid file has"
    )


def _take(
    data: bytes, position: int, count: int, what: str
) -> tuple[bytes, int]:
    end = position + count
    if end > len(data):
        raise SmfError(
            f"a {what} wants {count} byte(s) at byte {position}; the track "
            f"ends at {len(data)}"
        )
    return data[position:end], end


def _walk_track(walk: _Walk, data: bytes, number: int) -> None:
    """Step one track's events, collecting SysEx and nothing else.

    ``walk`` is the caller's account, not a fresh one: a track that cannot
    be followed to its end still leaves every message found before the
    damage on it. The :class:`SmfError` that stops the walk reaches the
    caller, which records it and keeps those messages.
    """
    position = 0
    status: int | None = None
    pending: bytearray | None = None
    while position < len(data):
        _, position = _vlq(data, position, f"delta time in track {number}")
        if position >= len(data):
            raise SmfError(
                f"track {number} ends after a delta time at byte {position}"
            )
        byte = data[position]
        if byte == 0xFF:  # noqa: PLR2004 -- a meta event
            position += 1
            kind_bytes, position = _take(data, position, 1, "meta event type")
            size, position = _vlq(
                data, position, f"meta event size in track {number}"
            )
            # A meta event's payload is text, a tempo, a name -- never
            # SysEx -- so it is stepped over, not read.
            _, position = _take(
                data, position, size, f"meta event in track {number}"
            )
            if kind_bytes[0] == _META_END_OF_TRACK:
                break
            continue
        if byte in (0xF0, 0xF7):
            position += 1
            size, position = _vlq(
                data, position, f"SysEx size in track {number}"
            )
            payload, position = _take(
                data, position, size, f"SysEx event in track {number}"
            )
            pending = _add_sysex(walk, byte, payload, pending, number)
            continue
        if byte >= 0xF0:  # noqa: PLR2004 -- system common/realtime
            position += 1
            count = _SYSTEM_DATA_BYTES.get(byte, 0)
            _, position = _take(
                data, position, count, f"system message in track {number}"
            )
            continue
        # A channel message, possibly under running status: a data byte
        # where a status is expected repeats the last status byte.
        if byte >= 0x80:  # noqa: PLR2004
            status = byte
            position += 1
        elif status is None:
            raise SmfError(
                f"track {number} has data byte {byte:#04x} at byte "
                f"{position} with no status byte to run under"
            )
        count = _CHANNEL_DATA_BYTES.get((status or 0) & 0xF0, 2)
        _, position = _take(
            data, position, count, f"channel message in track {number}"
        )
    if pending is not None:
        walk.issues.append(
            f"track {number}: a SysEx event was never terminated with F7; "
            f"{len(pending)} byte(s) were dropped"
        )


def _add_sysex(
    walk: _Walk,
    status: int,
    payload: bytes,
    pending: bytearray | None,
    number: int,
) -> bytearray | None:
    """Fold one SysEx event into the message being assembled.

    An ``F0`` event opens a message (or, if one is already open, is that
    message's continuation). An ``F7`` event continues an open message, or
    -- with none open -- carries escaped bytes that are passed through
    untouched, because an escape may hold a whole message of its own.
    """
    if status == 0xF0:  # noqa: PLR2004
        if pending is not None:
            walk.issues.append(
                f"track {number}: a new F0 event began before the previous "
                f"SysEx ended; {len(pending)} byte(s) were dropped"
            )
        pending = bytearray(b"\xf0") + payload
    elif pending is not None:
        pending += payload
    else:
        if payload:
            walk.chunks.append(bytes(payload))
        return None
    if pending.endswith(b"\xf7"):
        walk.chunks.append(bytes(pending))
        return None
    return pending


def read_sysex(data: bytes) -> SmfSysEx:
    """Walk a Standard MIDI File and return its SysEx, in order.

    Raises :class:`SmfError` for a file that is not a Standard MIDI File or
    whose header is unusable; a track that ends mid-event is reported in
    ``issues`` with everything found before it.
    """
    if not data.startswith(HEADER_ID):
        found = f"{len(data)} bytes" if data else "an empty file"
        raise SmfError(
            f"not a Standard MIDI File: it begins with {found}, not MThd"
        )
    if len(data) < 8:  # noqa: PLR2004 -- chunk id and its size
        raise SmfError("the header chunk is cut off before its size")
    size = int.from_bytes(data[4:8], "big")
    if size < HEADER_BYTES:
        raise SmfError(
            f"the header chunk declares {size} byte(s); a Standard MIDI "
            f"File header is at least {HEADER_BYTES}"
        )
    header, _ = _take(data, 8, size, "header chunk")
    smf_format = int.from_bytes(header[0:2], "big")
    declared_tracks = int.from_bytes(header[2:4], "big")
    division = int.from_bytes(header[4:6], "big")

    chunks: list[bytes] = []
    issues: list[str] = []
    position = 8 + size
    tracks = 0
    while position + 8 <= len(data):
        ident = data[position : position + 4]
        length = int.from_bytes(data[position + 4 : position + 8], "big")
        body = data[position + 8 : position + 8 + length]
        position += 8 + length
        if ident != TRACK_ID:
            issues.append(
                f"chunk {ident!r} at byte {position - length - 8} is not a "
                f"track; it was skipped"
            )
            continue
        tracks += 1
        if len(body) != length:
            issues.append(
                f"track {tracks} declares {length} byte(s) and holds "
                f"{len(body)}; what is there was read"
            )
        walk = _Walk()
        try:
            _walk_track(walk, body, tracks)
        except SmfError as exc:
            # A track that cannot be followed keeps what it already found:
            # a damaged event does not unmake the records before it.
            issues.append(str(exc))
        chunks.extend(walk.chunks)
        issues.extend(walk.issues)
    if position < len(data):
        issues.append(
            f"{len(data) - position} byte(s) after the last complete chunk "
            f"were not read"
        )
    if tracks != declared_tracks:
        issues.append(
            f"the header declares {declared_tracks} track(s); "
            f"{tracks} were found"
        )
    return SmfSysEx(
        format=smf_format,
        division=division,
        tracks=tracks,
        chunks=tuple(chunks),
        issues=tuple(issues),
    )
