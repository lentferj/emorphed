# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# The frame layout is transcribed as data from E-mu's MIDI Specification,
# pages 225-250 of the Morpheus Operation Manual (1993).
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

"""One native Morpheus record, checked before anyone stores it.

A numbered data frame is::

    F0 18 product device command version index_lo index_hi <body> cs F7

The ten bytes around the body are :data:`NUMBERED_FRAME_OVERHEAD`; the body
is what the sysex library stores. Nothing here writes to an instrument and
nothing here decides whether a sound is good -- it only says whether these
bytes are, in fact, one whole native record.

Three outcomes are deliberately kept apart:

* a **record**: a whole native Morpheus preset, hyperpreset or midimap;
* **other**: a whole E-mu message of a command this library does not store
  (configuration, a name list, a parameter read) -- recognised, not a
  record, and never mistaken for a damaged one;
* **foreign**: somebody else's SysEx, which a shared MIDI port carries all
  the time and which is not an error.

A fourth outcome, **malformed** or **unsupported**, names the candidate that
*looked* like a record and failed a check. The distinction matters: a bad
checksum is a damaged record; a Proteus product ID is a different record
layout that this build refuses to reinterpret; a Configuration Data frame is
neither.
"""

from __future__ import annotations

from dataclasses import dataclass

from emu import banks
from emu import messages as m

__all__ = [
    "BODY_BYTES",
    "COMMAND_BY_KIND",
    "DEVICE_IDS",
    "FRAME_BYTES",
    "KIND_BY_COMMAND",
    "NUMBERED_FRAME_OVERHEAD",
    "SUPPORTED_VERSION",
    "WORD_COUNT",
    "DecodedFrame",
    "NativeRecord",
    "decode_frame",
    "validate_body",
]

#: Manufacturer, product, device, command, version, two index bytes,
#: checksum and end-of-exclusive -- everything that is not the body.
NUMBERED_FRAME_OVERHEAD = 10

#: The one data-format version this build stores. Local native dumps carry
#: it; the manual does not describe any other, so another version is refused
#: rather than guessed at.
SUPPORTED_VERSION = 0x01

#: A SysEx device ID is 0-15 on the wire. It is not a MIDI channel and not
#: the manual's one-higher panel number.
DEVICE_IDS = range(16)

KIND_BY_COMMAND: dict[int, str] = {
    m.Command.PRESET_DATA: banks.Kind.PRESET,
    m.Command.HYPERPRESET_DATA: banks.Kind.HYPERPRESET,
    m.Command.MIDIMAP_DATA: banks.Kind.MIDIMAP,
}

COMMAND_BY_KIND: dict[str, int] = {
    kind: command for command, kind in KIND_BY_COMMAND.items()
}

#: Whole frame sizes, from the constants the protocol module already pins.
FRAME_BYTES: dict[str, int] = {
    banks.Kind.PRESET: m.PRESET_DATA_BYTES,
    banks.Kind.HYPERPRESET: m.HYPERPRESET_DATA_BYTES,
    banks.Kind.MIDIMAP: m.MIDIMAP_DATA_BYTES,
}

#: Stored-body sizes: the frame without its header and checksum.
BODY_BYTES: dict[str, int] = {
    kind: size - NUMBERED_FRAME_OVERHEAD for kind, size in FRAME_BYTES.items()
}

#: Body size in fourteen-bit words. Every one of these is even.
WORD_COUNT: dict[str, int] = {
    kind: size // 2 for kind, size in BODY_BYTES.items()
}

# Decoded-frame categories. Strings rather than an enum so a report reads
# plainly and a caller can print one without a lookup table.
RECORD = "record"
OTHER = "other"
FOREIGN = "foreign"
MALFORMED = "malformed"
UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class NativeRecord:
    """One whole native record, with the header facts kept beside it."""

    kind: str
    index: int
    body: bytes
    device_id: int
    version: int


@dataclass(frozen=True)
class DecodedFrame:
    """What one complete frame turned out to be.

    ``record`` is set only for :data:`RECORD`. ``detail`` explains every
    other outcome and is empty for a record; ``kind`` and ``index`` are
    filled where they are known, so a report can name the slot even when the
    bytes were refused.
    """

    category: str
    record: NativeRecord | None = None
    kind: str = ""
    index: int | None = None
    detail: str = ""


def _malformed(kind: str, index: int | None, detail: str) -> DecodedFrame:
    return DecodedFrame(MALFORMED, kind=kind, index=index, detail=detail)


#: F0, 18, 0C, device, command, F7 -- the shortest complete message.
MIN_FRAME_BYTES = 6


def _header_verdict(  # noqa: PLR0911 -- one refusal per distinct check
    data: bytes,
) -> DecodedFrame | None:
    """Checks every message shares, before any command is considered."""
    if len(data) < MIN_FRAME_BYTES:
        return _malformed(
            "", None, f"{len(data)} bytes is too short for a frame"
        )
    if data[0] != m.SYSEX_START or data[-1] != m.SYSEX_END:
        return _malformed("", None, "not an F0...F7 frame")
    if data[1] != m.EMU_ID:
        return DecodedFrame(FOREIGN, detail=f"manufacturer {data[1]:#04x}")
    if data[2] == m.PROTEUS_ID:
        return DecodedFrame(
            UNSUPPORTED,
            detail=(
                "Proteus product ID 04: a different preset layout, not "
                "reinterpreted as a Morpheus record"
            ),
        )
    if data[2] != m.MORPHEUS_ID:
        return DecodedFrame(FOREIGN, detail=f"product {data[2]:#04x}")
    # Everything between the fences is a seven-bit byte. A data byte with
    # bit 7 set is a corrupted transfer, not a record.
    for offset, value in enumerate(data[1:-1], start=1):
        if value & 0x80:
            return _malformed(
                "",
                None,
                f"byte {offset} is {value:#04x}, beyond seven bits",
            )
    device = data[3]
    if device not in DEVICE_IDS:
        return _malformed("", None, f"device ID {device} is outside 0-15")
    return None


def _record_verdict(data: bytes, kind: str) -> DecodedFrame:
    """The checks only a numbered record command can fail."""
    expected = FRAME_BYTES[kind]
    if len(data) != expected:
        return _malformed(
            kind,
            None,
            f"a {kind} frame is {expected} bytes, not {len(data)}",
        )
    version = data[5]
    index = data[6] | (data[7] << 7)
    body = data[8:-2]
    if len(body) != BODY_BYTES[kind]:
        return _malformed(
            kind, index, f"a {kind} body is {BODY_BYTES[kind]} bytes"
        )
    if version != SUPPORTED_VERSION:
        return DecodedFrame(
            UNSUPPORTED,
            kind=kind,
            index=index,
            detail=(
                f"data-format version {version:#04x} is not the one "
                f"version this build stores ({SUPPORTED_VERSION:#04x})"
            ),
        )
    if m.checksum(body) != data[-2]:
        return _malformed(
            kind,
            index,
            f"checksum {data[-2]:#04x}, computed {m.checksum(body):#04x}",
        )
    try:
        banks.region_for(kind, index)
    except LookupError as exc:
        return _malformed(kind, index, str(exc))
    return DecodedFrame(
        RECORD,
        record=NativeRecord(
            kind=kind,
            index=index,
            body=body,
            device_id=data[3],
            version=version,
        ),
        kind=kind,
        index=index,
    )


def decode_frame(frame: bytes) -> DecodedFrame:
    """Classify one whole ``F0``...``F7`` frame.

    A structurally incomplete slice is :data:`MALFORMED`, not foreign: the
    frame splitter has already found the boundaries, so a caller that hands
    this function half a message is reporting a bug, and saying so is
    better than counting it as somebody else's traffic.
    """
    data = bytes(frame)
    verdict = _header_verdict(data)
    if verdict is not None:
        return verdict
    command = data[4]
    kind = KIND_BY_COMMAND.get(command)
    if kind is None:
        return DecodedFrame(OTHER, detail=m.Command.name(command))
    return _record_verdict(data, kind)


def validate_body(body: bytes, kind: str) -> bytes:
    """One stored body, checked for width and seven-bit cleanliness.

    This is the check a direct library insert gets: a caller cannot bypass
    the codec by naming the record itself. A body has already lost its
    checksum and its product/version header, so this cannot re-prove either
    -- only the frame decoder can.
    """
    if kind not in BODY_BYTES:
        known = ", ".join(sorted(BODY_BYTES))
        raise m.ProtocolError(f"unknown record kind {kind!r}; have {known}")
    data = bytes(body)
    expected = BODY_BYTES[kind]
    if len(data) != expected:
        raise m.ProtocolError(
            f"a {kind} body is {expected} bytes, not {len(data)}"
        )
    for offset, value in enumerate(data):
        if value & 0x80:
            raise m.ProtocolError(
                f"{kind} body byte {offset} is {value:#04x}; SysEx data "
                f"must be seven-bit"
            )
    return data
