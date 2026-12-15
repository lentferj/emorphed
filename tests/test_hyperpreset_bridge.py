# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The guarded hyperpreset send on the bridge: H-RAM only, one 0x45
frame, and nothing sent at all when the index or the body is refused."""

from __future__ import annotations

import pytest

from emu import banks, records
from emu import bridge as b
from emu import messages as m
from emu.device import Device


def _words(seed: int = 0) -> list[int]:
    return [
        (seed * 11 + offset) & 0x3FFF for offset in range(m.HYPERPRESET_WORDS)
    ]


class _In:
    def ignore_types(self, **_kwargs: object) -> None:
        return None

    def get_message(self) -> tuple[bytes] | None:
        return None

    def close_port(self) -> None:
        return None

    def delete(self) -> None:
        return None


class _Out:
    def __init__(self) -> None:
        self.sent: list[list[int]] = []

    def send_message(self, message: list[int]) -> None:
        self.sent.append(list(message))

    def close_port(self) -> None:
        return None

    def delete(self) -> None:
        return None


def _bridge(device_id: int = 0) -> tuple[b.MorpheusBridge, _Out]:
    out = _Out()
    return b.MorpheusBridge(_In(), out, device_id=device_id), out


@pytest.mark.parametrize(
    "index",
    [banks.region("H-RAM").first, banks.region("H-RAM").last],
)
def test_an_hram_hyperpreset_is_one_frame(index: int) -> None:
    unit, out = _bridge(device_id=3)
    words = _words(index)
    unit.send_hyperpreset(index, words)
    assert len(out.sent) == 1
    frame = bytes(out.sent[0])
    assert frame == m.hyperpreset_data(words, index, device=3)
    assert frame[4] == m.Command.HYPERPRESET_DATA == 0x45  # noqa: PLR2004
    decoded = records.decode_frame(frame)
    assert decoded.category == records.RECORD
    assert decoded.record is not None
    assert decoded.record.index == index
    assert decoded.record.device_id == 3  # noqa: PLR2004
    assert decoded.record.body == m.to_words(words)


def test_a_mid_hram_hyperpreset_round_trips() -> None:
    unit, out = _bridge()
    words = _words(5)
    unit.send_hyperpreset(5, words, timeout=0.1)
    assert len(out.sent) == 1
    packet = m.parse(bytes(out.sent[0]))
    assert packet is not None
    assert packet.command == m.Command.HYPERPRESET_DATA
    assert packet.number == 5  # noqa: PLR2004
    assert packet.words() == words


@pytest.mark.parametrize(
    "index",
    [banks.region("H-CARD").first, banks.region("H-CARD").last],
)
def test_an_hcard_hyperpreset_is_refused_without_sending(
    index: int,
) -> None:
    unit, out = _bridge()
    with pytest.raises(m.ProtocolError, match=r"H-CARD.*not writable"):
        unit.send_hyperpreset(index, _words(0))
    assert out.sent == []


@pytest.mark.parametrize(
    "index",
    [-1, banks.region("H-CARD").last + 1, 0x3FFF, True],
)
def test_an_out_of_range_index_is_refused_without_sending(
    index: int,
) -> None:
    unit, out = _bridge()
    with pytest.raises(m.ProtocolError, match="only H-RAM"):
        unit.send_hyperpreset(index, _words(0))
    assert out.sent == []


@pytest.mark.parametrize(
    "count", [0, m.HYPERPRESET_WORDS - 1, m.HYPERPRESET_WORDS + 1]
)
def test_a_body_of_the_wrong_width_is_refused_without_sending(
    count: int,
) -> None:
    unit, out = _bridge()
    with pytest.raises(m.ProtocolError, match="237 words"):
        unit.send_hyperpreset(0, [0] * count)
    assert out.sent == []


@pytest.mark.parametrize("bad_word", [-0x2001, 0x4000])
def test_a_word_outside_fourteen_bits_is_refused_without_sending(
    bad_word: int,
) -> None:
    unit, out = _bridge()
    words = _words(0)
    words[0] = bad_word
    with pytest.raises(m.ProtocolError, match="fourteen-bit word"):
        unit.send_hyperpreset(0, words)
    assert out.sent == []


def test_a_body_with_no_length_is_refused_without_sending() -> None:
    unit, out = _bridge()
    with pytest.raises(m.ProtocolError, match="no length"):
        unit.send_hyperpreset(0, None)
    assert out.sent == []


def test_a_refusal_after_a_send_sends_nothing_more() -> None:
    unit, out = _bridge()
    unit.send_hyperpreset(0, _words(0))
    assert len(out.sent) == 1
    with pytest.raises(m.ProtocolError, match="not writable"):
        unit.send_hyperpreset(banks.region("H-CARD").first, _words(0))
    assert len(out.sent) == 1


def test_the_bridge_and_the_protocol_both_offer_the_send() -> None:
    assert callable(b.MorpheusBridge.send_hyperpreset)
    assert callable(Device.send_hyperpreset)
