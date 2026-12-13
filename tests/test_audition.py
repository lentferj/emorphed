# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# ruff: noqa: PLR2004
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

"""The audition phrase: three frame builders and the sequence that plays it.

Synthetic throughout. A passing test says these pieces agree with each
other; it says nothing about a unit, which has never seen this phrase from
emorphed (TODO item 1's standing caveat).
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from emorphed.demo import DemoDevice
from emu import bridge as b
from emu import messages as m


class _In:
    """A MIDI input double. An audition never reads, so it says nothing."""

    def ignore_types(self, **_kwargs: object) -> None:
        return None

    def get_message(self) -> tuple[bytes] | None:
        return None


class _Out:
    """A MIDI output double that keeps every frame it is handed."""

    def __init__(self) -> None:
        self.sent: list[list[int]] = []

    def send_message(self, message: list[int]) -> None:
        self.sent.append(list(message))


class _FlakyOut(_Out):
    """A port that raises on the second note-on, as a broken cable might.

    Only a note-on is countable as "the second", so the note-offs sent on
    the way out of the failure are not what breaks it.
    """

    def __init__(self) -> None:
        super().__init__()
        self.note_ons = 0

    def send_message(self, message: list[int]) -> None:
        if message[0] & 0xF0 == 0x90:
            self.note_ons += 1
            if self.note_ons == 2:
                raise RuntimeError("the port went away mid-phrase")
        super().send_message(message)


def _no_sleep(_seconds: float) -> None:
    return None


def _made(*, channel: int = 3) -> tuple[b.MorpheusBridge, _Out]:
    """A bridge on a recording fake, never opened on a port."""
    out = _Out()
    return b.MorpheusBridge(_In(), out, device_id=0, channel=channel), out


# --- the three frame builders ----------------------------------------------


def test_note_on_channel_zero() -> None:
    assert m.note_on(60) == bytes([0x90, 60, 96])


def test_note_on_channel_fifteen() -> None:
    assert m.note_on(72, velocity=100, channel=15) == bytes([0x9F, 72, 100])


def test_note_off_channel_zero() -> None:
    assert m.note_off(64) == bytes([0x80, 64, 0])


def test_note_off_channel_fifteen() -> None:
    assert m.note_off(67, channel=15) == bytes([0x8F, 67, 0])


def test_all_notes_off_channel_zero() -> None:
    assert m.all_notes_off() == bytes([0xB0, 123, 0])


def test_all_notes_off_channel_fifteen() -> None:
    assert m.all_notes_off(channel=15) == bytes([0xBF, 123, 0])


@pytest.mark.parametrize(
    ("build", "kwargs"),
    [
        (m.note_on, {"note": -1}),
        (m.note_on, {"note": 128}),
        (m.note_on, {"velocity": 0}),
        (m.note_on, {"velocity": 128}),
        (m.note_on, {"channel": -1}),
        (m.note_on, {"channel": 16}),
        (m.note_off, {"note": -1}),
        (m.note_off, {"note": 128}),
        (m.note_off, {"channel": -1}),
        (m.note_off, {"channel": 16}),
    ],
)
def test_builders_refuse_out_of_range(
    build: Callable[..., bytes], kwargs: dict[str, int]
) -> None:
    with pytest.raises(m.ProtocolError):
        build(**{"note": 60, **kwargs})


def test_all_notes_off_refuses_a_bad_channel() -> None:
    with pytest.raises(m.ProtocolError):
        m.all_notes_off(channel=16)


# --- the phrase ------------------------------------------------------------


def test_audition_sends_the_phrase_on_the_bridge_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", _no_sleep)
    bridge, out = _made()
    bridge.audition()
    assert out.sent == [
        [0x93, 60, 96],
        [0x83, 60, 0],
        [0x93, 64, 96],
        [0x83, 64, 0],
        [0x93, 67, 96],
        [0x83, 67, 0],
        [0x93, 72, 96],
        [0x83, 72, 0],
        # every note stopped again, then All Notes Off
        [0x83, 60, 0],
        [0x83, 64, 0],
        [0x83, 67, 0],
        [0x83, 72, 0],
        [0xB3, 123, 0],
    ]


def test_audition_notes_and_velocity_can_be_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", _no_sleep)
    bridge, out = _made()
    bridge.audition(channel=0, notes=(60,), velocity=1)
    assert out.sent[0] == [0x90, 60, 1]
    assert out.sent[-1] == [0xB0, 123, 0]


@pytest.mark.parametrize("channel", [-1, 16, 128])
def test_audition_refuses_a_bad_channel(
    monkeypatch: pytest.MonkeyPatch, channel: int
) -> None:
    monkeypatch.setattr(time, "sleep", _no_sleep)
    bridge, out = _made()
    with pytest.raises(ValueError):
        bridge.audition(channel=channel)
    assert out.sent == []


@pytest.mark.parametrize("velocity", [0, 128])
def test_audition_refuses_a_bad_velocity(
    monkeypatch: pytest.MonkeyPatch, velocity: int
) -> None:
    monkeypatch.setattr(time, "sleep", _no_sleep)
    bridge, out = _made()
    with pytest.raises(ValueError):
        bridge.audition(velocity=velocity)
    assert out.sent == []


def test_audition_stops_every_note_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", _no_sleep)
    out = _FlakyOut()
    flaky = b.MorpheusBridge(_In(), out, device_id=0, channel=3)
    with pytest.raises(RuntimeError):
        flaky.audition()
    # The second note-on raised, so the phrase got one note started and
    # stopped; the finally still names every note and the controller.
    assert out.sent == [
        [0x93, 60, 96],
        [0x83, 60, 0],
        [0x83, 60, 0],
        [0x83, 64, 0],
        [0x83, 67, 0],
        [0x83, 72, 0],
        [0xB3, 123, 0],
    ]


# --- the demo --------------------------------------------------------------


def test_demo_audition_records_the_phrase_and_sleeps_nowhere() -> None:
    demo = DemoDevice()
    demo.audition()
    assert demo.audition_log == [(0, (60, 64, 67, 72))]
