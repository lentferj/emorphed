# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""Invented native frames and bodies for the library tests.

Nothing here is E-mu's content: names come from the demo word pool and every
other word is a deterministic filler. A test that needs a real name or a real
dump is a test this project must not have.
"""

from __future__ import annotations

from emu import banks, records
from emu import messages as m

__all__ = ["body_for", "frame_for", "word_count"]


def word_count(kind: str) -> int:
    return records.WORD_COUNT[kind]


def body_for(kind: str, name: str, *, seed: int = 0, fill: int = 0) -> bytes:
    """One invented body: the name first, then deterministic filler words."""
    words = m.encode_name(name)
    for offset in range(word_count(kind) - len(words)):
        if fill:
            words.append(fill & 0x3FFF)
        else:
            # A value that is stable for one (seed, offset) and different
            # from its neighbours, so two seeds are genuinely different
            # records and not a run of zeroes.
            words.append((seed * 131 + offset * 7) & 0x3FFF)
    return m.to_words(words)


def frame_for(  # noqa: PLR0913 -- a builder's knobs are its signature
    kind: str,
    index: int,
    body: bytes | None = None,
    *,
    name: str = "Invented",
    device: int = 0,
    version: int = records.SUPPORTED_VERSION,
    product: int = m.MORPHEUS_ID,
    command: int | None = None,
    checksum: int | None = None,
    overlong: int = 0,
) -> bytes:
    """One whole native frame around an invented body.

    ``overlong`` appends bytes inside the fences, which the frame decoder
    must reject as the wrong width. ``checksum`` overrides the correct one.
    """
    if body is None:
        body = body_for(kind, name)
    command = command if command is not None else records.COMMAND_BY_KIND[kind]
    check = m.checksum(body) if checksum is None else checksum
    return bytes(
        [
            m.SYSEX_START,
            m.EMU_ID,
            product,
            device,
            command,
            version,
            index & 0x7F,
            (index >> 7) & 0x7F,
            *body,
            *([0] * overlong),
            check,
            m.SYSEX_END,
        ]
    )


def region_first(kind: str) -> int:
    return banks.regions(kind)[0].first
