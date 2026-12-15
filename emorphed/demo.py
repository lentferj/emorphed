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

"""A Morpheus that is not there.

**Every name here is invented**, from a word pool chosen to be obviously
not E-mu's, so that a screenshot taken in demo mode cannot be mistaken
for a real machine's contents. It opens no MIDI port and constructs no
bridge, so it is safe beside a session driving hardware.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any

from emu import banks, params, records
from emu import messages as m
from emu import midimap as mm
from emu.bridge import MorpheusBridge

__all__ = ["DemoDevice", "demo_name"]

#: Deliberately not anybody's product names. The three-letter prefix
#: mimics the *shape* of this instrument's naming, which is a category
#: abbreviation and a colon, without borrowing any of its words.
_TAGS = ("Zzz", "Qrk", "Vlt", "Nmb", "Wob", "Pfft")
_HEADS = (
    "Tin",
    "Glass",
    "Chalk",
    "Copper",
    "Velvet",
    "Cork",
    "Willow",
    "Pewter",
    "Basalt",
    "Linen",
)
_TAILS = ("Bell", "Drone", "Wash", "Sweep", "Hum", "Comb", "Gust", "Loom")


def demo_name(region_id: str, number: int) -> str:
    seed = sum(ord(c) for c in region_id) * 7 + number * 13
    tag = _TAGS[seed % len(_TAGS)]
    head = _HEADS[(seed // len(_TAGS)) % len(_HEADS)]
    tail = _TAILS[(seed // 31) % len(_TAILS)]
    return f"{tag}:{head}{tail}"[: m.NAME_CHARS].ljust(m.NAME_CHARS)


#: The name the demo midimap carries. Twelve characters, invented, and
#: deliberately not anybody's product, so a screenshot of the editor cannot
#: be mistaken for a real unit's map.
_MIDIMAP_NAME = "Demo Midimap"


def _channel_word(channel: int, label: str) -> int:
    """The offset of ``label`` in channel ``channel`` (1-16).

    The manual lays sixteen identical twenty-word channel blocks end to end
    (manual p.232, "... for 16 channels (20 parms each)"), so the
    ``channel``-th occurrence of a label in :data:`emu.midimap.PARAMS` *is*
    that channel's word. Reading the offset off the table keeps this seed
    from carrying a second copy of the layout that could drift from it.
    """
    seen = 0
    for param in mm.PARAMS:
        if param.label == label:
            seen += 1
            if seen == channel:
                return param.offset
    raise ValueError(f"no {label!r} in channel {channel}")


def _choice_value(param: mm.Param, label: str) -> int:
    """The wire value a choices parameter gives ``label``.

    The value comes from the table's own pairing
    (:func:`emu.midimap.choices_for`), not from the label's screen position:
    an effect type's number is a unique ID, not an index (manual p.242).
    """
    for value, name in mm.choices_for(param):
        if name == label:
            return value
    raise ValueError(f"{label!r} is not a choice of {param.label}")


def _seed_midimap() -> list[int]:
    """A deterministic, plausible midimap for the demo unit.

    The editor used to open on ``[0] * 360`` -- every value zero and a name
    of ``????????????`` -- which reads as a broken screen rather than an
    empty map. This builds one worth looking at, and takes every value from
    the manual's own table so nothing here can drift from it: channel words
    by their label (:func:`_channel_word`), enumerated values by their name
    (:func:`_choice_value`), and the effect's parameter range from
    :func:`emu.midimap.fx_params_for`. Channels 1 and 2 carry different
    programs and volumes; channels 3-16 stay disabled; the A effect is a
    room reverb.
    """
    words = mm.set_name([0] * 360, _MIDIMAP_NAME)

    def put(channel: int, label: str, value: int) -> None:
        words[_channel_word(channel, label)] = value

    def choice(channel: int, label: str, name: str) -> int:
        return _choice_value(mm.param_at(_channel_word(channel, label)), name)

    # Channel 1: a RAM preset, loud, with the routing switches on.
    put(1, "Ch. Program", 0)
    put(1, "Ch. Bank", choice(1, "Ch. Bank", "RAM Presets"))
    put(1, "Ch. Volume", 100)
    put(1, "Ch. Pan", choice(1, "Ch. Pan", "0"))
    # Ch. Mix Bus is 0 here -- the table spells 0 "Main"; the manual's
    # "Preset" is -1 on the wire (signed values, CLAUDE.md).
    put(1, "Ch. Mix Bus", choice(1, "Ch. Mix Bus", "Main"))
    put(1, "Ch. Enable", 1)
    put(1, "Ch. ProgChg Enbl", 1)
    put(1, "Ch. BankChg Enbl", 1)
    put(1, "Ch. VolCtl Enbl", 1)

    # Channel 2: a different program and volume, so its summary row does
    # not read the same as channel 1's.
    put(2, "Ch. Program", 1)
    put(2, "Ch. Bank", choice(2, "Ch. Bank", "RAM Presets"))
    put(2, "Ch. Volume", 90)
    put(2, "Ch. Pan", choice(2, "Ch. Pan", "0"))
    put(2, "Ch. Mix Bus", choice(2, "Ch. Mix Bus", "Main"))
    put(2, "Ch. Enable", 1)
    put(2, "Ch. ProgChg Enbl", 1)

    # Channels 3-16 keep the zero map they started as: disabled, which is
    # what "at most" wants and why the seed starts from zero.

    # Global / Effects: a room reverb on the A processor, its first
    # parameter at the middle of the range the manual gives that type.
    fx_a_type = mm.offset_of("FX A Type")
    type_value = _choice_value(mm.param_at(fx_a_type), "Room")
    words[fx_a_type] = type_value
    fx_a_params = mm.fx_params_for(type_value)
    if fx_a_params:
        _label, low, high, _choices = fx_a_params[0]
        words[mm.offset_of("FX A Parm Vals")] = (low + high) // 2

    return words


class DemoDevice:
    """Answers the subset of the protocol emorphed speaks."""

    def __init__(
        self,
        *,
        latency: float = 0.0,
        device_id: int = 0,
        channel: int = 0,
        card: bool = False,
    ) -> None:
        self.description = "demo (no MIDI ports opened)"
        self.device_id = device_id
        self.channel = channel
        self.timeout = 1.0
        self.latency = latency
        #: Whether a card is pretended to be fitted. Off by default,
        #: because a request for a card region is ignored outright when
        #: there is none and a demo that always had one would hide that.
        self.card = card
        self.port: str | None = None
        self.recv_port: str | None = None
        self.selected: banks.Slot | None = None
        self.selected_log: list[tuple[banks.Slot, int]] = []
        self.selected_midimaps: list[int] = []
        #: Auditions requested, in order: (channel, notes). The demo makes
        #: no sound and opens no port, so this is the whole of what an
        #: audition does here -- recorded for tests to check.
        self.audition_log: list[tuple[int, tuple[int, ...]]] = []
        self.current_midimap: int | None = None
        #: Parameter requests observed, in order: param. Mirrors the
        #: scratch read's round trips so tests can count them.
        self.parameter_reads: list[int] = []
        #: Invented live buffers, independent of stored preset dumps.
        self._preset_buffer: list[int] = [
            (offset + 1) * 7 for offset in range(params.PRESET.count)
        ]
        self._hyper_buffer: list[int] = [
            (offset + 1) * 11 for offset in range(params.HYPERPRESET.count)
        ]
        #: Parameter writes observed, in order: (param, value).
        self.parameter_writes: list[tuple[int, int]] = []
        #: Midimap stores observed, in order: (index, words).
        self.midimap_stores: list[tuple[int, list[int]]] = []
        #: Midimap *reads* (command 0x46 dump) observed, in order: index.
        #: A parameter round trip never touches this, so a test can prove
        #: "no stored dump happened" by checking it stayed empty.
        self.midimap_reads: list[int] = []
        #: Presets written through :meth:`send_preset`, in order:
        #: (index, words). ``read_preset`` answers from these afterwards,
        #: so a demo send can be read back like a real one.
        self.preset_writes: list[tuple[int, list[int]]] = []
        #: The words a written preset slot now holds, keyed by index; a
        #: slot never written answers from the generator below.
        self.preset_overrides: dict[int, list[int]] = {}
        #: Hyperpresets written through :meth:`send_hyperpreset`, in
        #: order: (index, words). ``read_hyperpreset`` answers from
        #: these afterwards, so a demo send can be read back like a
        #: real one.
        self.hyperpreset_writes: list[tuple[int, list[int]]] = []
        #: The words a written hyperpreset slot now holds, keyed by
        #: index; a slot never written answers from the generator.
        self.hyperpreset_overrides: dict[int, list[int]] = {}
        #: The *scratch* midimap edits land in: a parameter write (command
        #: 0x03) edits this, so the live read (command 0x02,
        #: :meth:`read_parameter`) sees the new value. It starts as a
        #: plausible map, not a wall of zeroes (:func:`_seed_midimap`), so
        #: the editor has something worth showing.
        seed = _seed_midimap()
        self._midimap: list[int] = list(seed)
        #: The *stored* midimap a command 0x46/0x47 dump returns. A
        #: parameter write does NOT touch this, so ``read_midimap`` keeps
        #: reporting the previously stored map -- the scratch/stored
        #: distinction the manual draws on p.232. It starts as the same
        #: seed, as loading a stored map into the current one does.
        self._stored_midimap: list[int] = list(seed)
        self._closed = False

    def close(self) -> None:
        self._closed = True

    def _tick(self) -> None:
        if self._closed:
            raise RuntimeError(
                "this demo device is closed; a real bridge would be a "
                "closed port and would fail less clearly"
            )
        if self.latency:
            time.sleep(self.latency)

    # --- reading ------------------------------------------------------------

    def version(self, *, timeout: float | None = None) -> list[int]:
        self._tick()
        return [1, 0, 0]

    def configuration(self, *, timeout: float | None = None) -> list[int]:
        self._tick()
        return [1 if self.card else 0]

    def _regions(self, kind: str) -> Iterator[banks.Region]:
        for region in banks.regions(kind):
            if region.needs_card and not self.card:
                continue
            yield region

    def names(
        self, kind: str = banks.Kind.PRESET, *, timeout: float | None = None
    ) -> list[str]:
        self._tick()
        out: list[str] = []
        for region in self._regions(kind):
            for number in range(region.count):
                out.append(demo_name(region.id, number))
        return out

    def read_preset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        self._tick()
        for region in self._regions(banks.Kind.PRESET):
            if region.first <= index <= region.last:
                override = self.preset_overrides.get(index)
                if override is not None:
                    return list(override)
                number = index - region.first
                words = m.encode_name(demo_name(region.id, number))
                # Non-name invented values, so demo presets are not all one
                # sound differing only in their labels.
                words.extend(
                    (index * 197 + offset * 11) & 0x3FFF
                    for offset in range(
                        records.WORD_COUNT[banks.Kind.PRESET] - m.NAME_CHARS
                    )
                )
                return words
        raise TimeoutError(
            f"no preset {index}: a request for a card region is ignored "
            f"outright when no card is fitted"
        )

    def send_preset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        """Accept a Preset Data write into the in-memory demo slot.

        The same region check the real bridge makes: only a writable
        preset region can be replaced. Nothing here touches a port or a
        file, so ``--demo`` stays port-free.
        """
        self._tick()
        region = banks.region_for(banks.Kind.PRESET, index)
        if not region.writable:
            raise m.ProtocolError(
                f"preset {index} is in {region.id}, which is not writable"
            )
        values = list(words)
        if len(values) != m.PRESET_WORDS:
            raise m.ProtocolError(
                f"a preset body is {m.PRESET_WORDS} words; got {len(values)}"
            )
        self.preset_overrides[index] = [value & 0x3FFF for value in values]
        self.preset_writes.append((index, list(self.preset_overrides[index])))

    def read_hyperpreset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        """One hyperpreset, as 237 fourteen-bit words. Silent.

        The first twelve words are the invented demo name. The rest are
        deterministic invented values keyed by the index, so a hyperpreset
        is not merely its name: two demo slots differ past the name too.
        """
        self._tick()
        card = banks.region("H-CARD")
        if not 0 <= index <= card.last:
            raise m.ProtocolError(
                f"hyperpreset {index} is outside 0-{card.last} "
                f"(128 RAM + 128 card)"
            )
        if index >= card.first and not self.card:
            raise TimeoutError(
                f"hyperpreset {index}: no card fitted, so the request is "
                f"ignored outright"
            )
        for region in self._regions(banks.Kind.HYPERPRESET):
            if region.first <= index <= region.last:
                override = self.hyperpreset_overrides.get(index)
                if override is not None:
                    return list(override)
                number = index - region.first
                words = m.encode_name(demo_name(region.id, number))
                words.extend(
                    (index * 131 + offset * 7) & 0x3FFF
                    for offset in range(
                        records.WORD_COUNT[banks.Kind.HYPERPRESET]
                        - m.NAME_CHARS
                    )
                )
                return words
        raise TimeoutError(
            f"no hyperpreset {index}: a request for a card region is "
            f"ignored outright when no card is fitted"
        )

    def send_hyperpreset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        """Accept a Hyperpreset Data write into the in-memory demo slot.

        The same bounds the real bridge makes: only H-RAM -- the
        region :mod:`emu.banks` marks writable -- can be replaced,
        and the body must be the 237-word hyperpreset body with every
        word in the fourteen-bit range. A refused write changes
        nothing, recorded or stored. Nothing here touches a port or
        a file, so ``--demo`` stays port-free.
        """
        self._tick()
        try:
            region = banks.region_for(banks.Kind.HYPERPRESET, index)
        except LookupError as exc:
            raise m.ProtocolError(
                f"hyperpreset {index!r} is outside H-RAM (0-127) and "
                f"H-CARD (128-255); only H-RAM can be sent"
            ) from exc
        if region.id != "H-RAM" or not region.writable:
            raise m.ProtocolError(
                f"hyperpreset {index} is in {region.id}, which is not "
                f"writable here: only H-RAM can be replaced"
            )
        try:
            width = len(words)
        except TypeError as exc:
            raise m.ProtocolError(
                "a hyperpreset body is "
                f"{m.HYPERPRESET_WORDS} words; got a body with no length"
            ) from exc
        if width != m.HYPERPRESET_WORDS:
            raise m.ProtocolError(
                f"a hyperpreset body is {m.HYPERPRESET_WORDS} words; "
                f"got {width}"
            )
        values = list(words)
        # Validate every word fits the fourteen-bit (signed) range,
        # the same check the wire framing applies, before anything
        # is stored or recorded.
        m.to_words(values)
        stored = [value & 0x3FFF for value in values]
        self.hyperpreset_overrides[index] = stored
        self.hyperpreset_writes.append((index, list(stored)))

    # --- the one thing that makes a sound ----------------------------------

    def select(self, target: banks.Slot) -> None:
        """Select a preset. **This changes what the unit is playing.**"""
        self._tick()
        banks.select_messages(target, self.channel)  # same refusals
        self.selected = target
        self.selected_log.append((target, self.channel))

    # --- selecting a midimap over SysEx ------------------------------

    def select_midimap(self, number: int) -> None:
        """Make a midimap current. **This changes what plays.**"""
        self._tick()
        if not 0 <= number <= 31:  # noqa: PLR2004
            raise m.ProtocolError(
                f"midimap {number} is outside 0-31 (16 RAM + 16 card)"
            )
        self.selected_midimaps.append(number)
        self.current_midimap = number

    # --- the audition phrase ------------------------------------------

    def audition(
        self,
        *,
        channel: int | None = None,
        notes: tuple[int, ...] | None = None,
        velocity: int | None = None,
    ) -> None:
        """Record an audition. **The demo makes no sound.**

        The same phrase and the same defaults as
        :meth:`emu.bridge.MorpheusBridge.audition`, but nothing is sent and
        nothing sleeps: the request is appended to :attr:`audition_log` as
        ``(channel, notes)``. ``velocity`` is accepted for symmetry and is
        not recorded -- the log is what a caller can check, and nothing
        here plays.
        """
        self._tick()
        chan = self.channel if channel is None else channel
        phrase: tuple[int, ...] = (
            MorpheusBridge.AUDITION_NOTES if notes is None else tuple(notes)
        )
        self.audition_log.append((chan, tuple(phrase)))

    # --- midimap reading and parameter writes -------------------------

    def read_midimap(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        self._tick()
        if not 0 <= index <= 31:  # noqa: PLR2004
            raise m.ProtocolError(
                f"midimap {index} is outside 0-31 (16 RAM + 16 card)"
            )
        if index >= 16 and not self.card:  # noqa: PLR2004
            raise TimeoutError(
                f"midimap {index}: no card fitted, so the request is "
                f"ignored outright"
            )
        self.midimap_reads.append(index)
        return list(self._stored_midimap)

    def _parameter_buffer(self, param: int) -> tuple[list[int], int] | None:
        kind = params.kind_of(param)
        if kind == params.PRESET.kind:
            return self._preset_buffer, param - params.PRESET.base
        if kind == params.HYPERPRESET.kind:
            return self._hyper_buffer, param - params.HYPERPRESET.base
        if kind == params.MIDIMAP.kind:
            return self._midimap, param - params.MIDIMAP.base
        return None

    def write_parameter(
        self, param: int, value: int, *, timeout: float | None = None
    ) -> None:
        self._tick()
        target = self._parameter_buffer(param)
        if target is None:
            raise m.ProtocolError(
                f"param {param} is outside the midimap (2048-2407), preset "
                "(8192-8469) and hyperpreset (8704-8940) ranges (manual p.250)"
            )
        if not -0x2000 <= value <= 0x3FFF:  # noqa: PLR2004
            raise m.ProtocolError(
                f"value {value} is outside the fourteen-bit range 0-0x3FFF "
                f"(16383)"
            )
        buffer, offset = target
        buffer[offset] = value
        self.parameter_writes.append((param, value))

    def read_parameter(self, param: int) -> int | None:
        self._tick()
        self.parameter_reads.append(param)
        if param == params.COMPARE_MODE:
            return 0  # Compare Off
        target = self._parameter_buffer(param)
        if target is None:
            return None
        buffer, offset = target
        return buffer[offset]

    def read_parameters(
        self,
        param_numbers: Sequence[int],
        *,
        cancel: threading.Event | None = None,
    ) -> list[int | None]:
        """No pacing in demo mode; cancelled reads still occupy None slots."""
        values: list[int | None] = [None] * len(param_numbers)
        for index, number in enumerate(param_numbers):
            if cancel is not None and cancel.is_set():
                break
            values[index] = self.read_parameter(number)
        return values

    def read_scratch_params(self) -> list[int | None]:
        self._tick()
        out: list[int | None] = []
        for offset in range(len(self._midimap)):
            # Answer from the scratch map, via read_parameter, so a
            # synthetic test counting read_parameter calls sees 360.
            out.append(self.read_parameter(mm.PARAM_BASE + offset))
        return out

    def send_midimap(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        self._tick()
        if not 0 <= index <= 31:  # noqa: PLR2004
            raise m.ProtocolError(
                f"midimap {index} is outside 0-31 (16 RAM + 16 card)"
            )
        if len(words) != 360:  # noqa: PLR2004
            raise m.ProtocolError(
                f"a midimap body is 360 words; got {len(words)}"
            )
        # Validate every word fits the fourteen-bit (signed) range, the same
        # check the wire framing applies, so a bad map is refused here too.
        m.to_words(words)
        stored = list(words)
        self.midimap_stores.append((index, stored))
        #: A store makes this map the live (scratch) map when its location
        #: is the current one, so both sides move together.
        self._stored_midimap = list(stored)
        self._midimap = list(stored)
