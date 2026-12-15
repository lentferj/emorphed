# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""Synthetic hyperpreset writes on ``DemoDevice``.

H-RAM only, in memory, recorded for tests to check, and no MIDI
port opened. A passing test says the demo agrees with itself; it
says nothing about a unit.
"""

from __future__ import annotations

import pytest

from emorphed.demo import DemoDevice
from emu import banks
from emu import messages as m
from emu.device import Device


def _words(seed: int = 0) -> list[int]:
    return [
        (seed * 11 + offset) & 0x3FFF for offset in range(m.HYPERPRESET_WORDS)
    ]


def _snapshot(
    device: DemoDevice,
) -> tuple[list[tuple[int, list[int]]], dict[int, list[int]]]:
    return (
        [(index, list(words)) for index, words in device.hyperpreset_writes],
        {
            index: list(words)
            for index, words in device.hyperpreset_overrides.items()
        },
    )


@pytest.mark.parametrize(
    "index",
    [
        banks.region("H-RAM").first,
        banks.slot("H-RAM", 5).index,
        banks.region("H-RAM").last,
    ],
)
def test_an_hram_hyperpreset_round_trips_and_is_recorded(index: int) -> None:
    device = DemoDevice()
    words = _words(index)
    device.send_hyperpreset(index, words, timeout=0.1)
    assert device.read_hyperpreset(index) == words
    assert device.hyperpreset_writes == [(index, words)]
    assert device.hyperpreset_overrides == {index: words}
    assert device.port is None
    assert device.recv_port is None


def test_a_second_send_replaces_the_first_and_both_are_recorded() -> None:
    device = DemoDevice()
    first = _words(1)
    second = _words(2)
    device.send_hyperpreset(0, first)
    device.send_hyperpreset(0, second)
    assert device.read_hyperpreset(0) == second
    assert device.hyperpreset_writes == [(0, first), (0, second)]


def test_the_stored_words_are_copies_not_the_callers_list() -> None:
    device = DemoDevice()
    words = _words(3)
    device.send_hyperpreset(0, words)
    words[0] = 123
    assert device.read_hyperpreset(0) == _words(3)
    returned = device.read_hyperpreset(0)
    returned[0] = 123
    assert device.read_hyperpreset(0) == _words(3)


@pytest.mark.parametrize(
    "index",
    [banks.region("H-CARD").first, banks.region("H-CARD").last],
)
def test_an_hcard_hyperpreset_is_refused_and_changes_nothing(
    index: int,
) -> None:
    device = DemoDevice(card=True)
    before = device.read_hyperpreset(index)
    snapshot = _snapshot(device)
    with pytest.raises(m.ProtocolError, match=r"H-CARD.*not writable"):
        device.send_hyperpreset(index, _words(0))
    assert _snapshot(device) == snapshot
    assert device.read_hyperpreset(index) == before


@pytest.mark.parametrize(
    "index",
    [-1, banks.region("H-CARD").last + 1, 0x3FFF, True],
)
def test_an_out_of_range_index_is_refused_and_changes_nothing(
    index: int,
) -> None:
    device = DemoDevice(card=True)
    device.send_hyperpreset(0, _words(1))
    snapshot = _snapshot(device)
    with pytest.raises(m.ProtocolError, match="only H-RAM"):
        device.send_hyperpreset(index, _words(0))
    assert _snapshot(device) == snapshot
    assert device.read_hyperpreset(0) == _words(1)


@pytest.mark.parametrize(
    "count", [0, m.HYPERPRESET_WORDS - 1, m.HYPERPRESET_WORDS + 1]
)
def test_a_body_of_the_wrong_width_is_refused_and_changes_nothing(
    count: int,
) -> None:
    device = DemoDevice()
    device.send_hyperpreset(0, _words(1))
    snapshot = _snapshot(device)
    with pytest.raises(m.ProtocolError, match="237 words"):
        device.send_hyperpreset(0, [0] * count)
    assert _snapshot(device) == snapshot
    assert device.read_hyperpreset(0) == _words(1)


def test_a_body_with_no_length_is_refused_and_changes_nothing() -> None:
    device = DemoDevice()
    device.send_hyperpreset(0, _words(1))
    snapshot = _snapshot(device)
    with pytest.raises(m.ProtocolError, match="no length"):
        device.send_hyperpreset(0, None)
    assert _snapshot(device) == snapshot
    assert device.read_hyperpreset(0) == _words(1)


@pytest.mark.parametrize("bad_word", [-0x2001, 0x4000])
def test_a_word_outside_fourteen_bits_is_refused_and_changes_nothing(
    bad_word: int,
) -> None:
    device = DemoDevice()
    device.send_hyperpreset(0, _words(1))
    snapshot = _snapshot(device)
    words = _words(0)
    words[0] = bad_word
    with pytest.raises(m.ProtocolError, match="fourteen-bit word"):
        device.send_hyperpreset(0, words)
    assert _snapshot(device) == snapshot
    assert device.read_hyperpreset(0) == _words(1)


def test_the_demo_opens_no_midi_ports() -> None:
    device = DemoDevice()
    assert device.port is None
    assert device.recv_port is None
    device.send_hyperpreset(0, _words(0))
    assert device.read_hyperpreset(0) == _words(0)
    assert device.port is None
    assert device.recv_port is None


def test_the_demo_and_the_protocol_both_offer_the_send() -> None:
    assert callable(DemoDevice.send_hyperpreset)
    assert callable(Device.send_hyperpreset)
