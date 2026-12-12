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

"""The Morpheus's half of the sysex library's record contract.

What the shared store cannot know: how wide a preset, hyperpreset or midimap
body is, where its name sits, and which bits a "same sound" comparison may
ignore. The answers are deliberately conservative:

* the name is the first twelve fourteen-bit words;
* the sound mask clears exactly those name bits and nothing else;
* there is no FX-only and no remap tier. Two records that differ anywhere
  but the name are two different stored sounds as far as this build can
  honestly say.
"""

from __future__ import annotations

from emu import messages as m
from emu import records
from vinsynlib.syxdb import KindSpec, Mask, RecordCodec

__all__ = ["EmuCodec"]


class EmuCodec(RecordCodec):
    """Name and fingerprint the three numbered Morpheus record bodies."""

    kinds: dict[str, KindSpec] = {  # noqa: RUF012
        kind: KindSpec(
            name=kind,
            record_bytes=records.BODY_BYTES[kind],
            help=f"one native Morpheus {kind} body",
        )
        for kind in records.COMMAND_BY_KIND
    }

    def name(self, record: bytes, kind: str) -> str:
        """The instrument's own twelve-character name for one body."""
        data = records.validate_body(record, kind)
        return m.decode_name(m.from_words(data))

    def sound_mask(self, kind: str) -> Mask:
        """The name bits, and only the name bits."""
        if kind not in self.kinds:
            known = ", ".join(sorted(self.kinds))
            raise ValueError(f"unknown record kind {kind!r}; have {known}")
        return Mask((0, m.NAME_CHARS * 2 * 8))

    def sound_mask_for(self, record: bytes, kind: str) -> Mask:
        """Validate the body before answering its mask.

        The shared store skips :meth:`name` when the caller supplies one, so
        validating only there would leave a direct insert able to store bytes
        this build cannot read. Every digest path asks this method.
        """
        records.validate_body(record, kind)
        return self.sound_mask(kind)
