# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Synthetic parameter frames and independent live edit buffers."""

from __future__ import annotations

import threading

import pytest

from emorphed.demo import DemoDevice
from emu import messages as m
from emu.bridge import MorpheusBridge


class _In:
    def __init__(self, *replies: bytes) -> None:
        # Each request drains the input to None before sending.
        self.messages = (item for reply in replies for item in (None, reply))

    def ignore_types(self, **_kwargs: object) -> None:
        pass

    def get_message(self) -> tuple[bytes] | None:
        message = next(self.messages, None)
        return None if message is None else (message,)


class _Out:
    def __init__(self) -> None:
        self.sent: list[list[int]] = []

    def send_message(self, message: list[int]) -> None:
        self.sent.append(list(message))


def test_parameter_data_low_seven_first() -> None:
    out = _Out()
    bridge = MorpheusBridge(_In(), out, device_id=0)
    bridge.write_parameter(8192, 5)
    bridge.write_parameter(8704, 6)
    assert [frame[-6:] for frame in out.sent] == [
        [m.Command.PARAMETER_DATA, 0, 0x40, 5, 0, 0xF7],
        [m.Command.PARAMETER_DATA, 0, 0x44, 6, 0, 0xF7],
    ]


@pytest.mark.parametrize("number", [2408, 8470, 8941])
def test_outside_ranges(number: int) -> None:
    out = _Out()
    bridge = MorpheusBridge(_In(), out, device_id=0)
    demo = DemoDevice()
    with pytest.raises(m.ProtocolError):
        bridge.write_parameter(number, 0)
    with pytest.raises(m.ProtocolError):
        bridge.read_parameter(number)
    assert not out.sent
    with pytest.raises(m.ProtocolError):
        demo.write_parameter(number, 0)
    assert demo.read_parameter(number) is None
    assert not demo.parameter_writes


def test_compare_mode_is_read_only() -> None:
    out = _Out()
    incoming = _In(m.parameter_data(326, 1, device=0))
    bridge = MorpheusBridge(incoming, out, device_id=0)
    assert bridge.read_parameter(326) == 1
    with pytest.raises(m.ProtocolError):
        bridge.write_parameter(326, 1)
    assert out.sent == [list(m.parameter_request(326, device=0))]


def test_ordered_reads_need_no_gap() -> None:
    incoming = _In(
        m.parameter_data(8192, 1234, device=0),
        m.parameter_data(8704, 5678, device=0),
    )
    bridge = MorpheusBridge(incoming, _Out(), device_id=0)
    # The reply is the pacing: no sleep is taken between the two requests.
    assert bridge.read_parameters([8192, 8704]) == [1234, 5678]


def test_cancel_stops_before_the_next_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancel = threading.Event()
    out = _Out()
    incoming = _In(m.parameter_data(8192, 5, device=0))
    bridge = MorpheusBridge(incoming, out, device_id=0)

    def read_one(param: int) -> int:
        cancel.set()
        return 5

    monkeypatch.setattr(bridge, "read_parameter", read_one)
    values = bridge.read_parameters([8192, 8704, 2048], cancel=cancel)
    assert values == [5, None, None]
    assert len(out.sent) == 0


def test_demo_edit_buffers() -> None:
    demo = DemoDevice()
    writes = [(8195, 1234), (8707, 5678), (2048, 65)]
    for number, value in writes:
        demo.write_parameter(number, value)
        assert demo.read_parameter(number) == value
    assert demo.parameter_writes == writes
    assert demo.read_parameters([8707, 2048, 8195]) == [5678, 65, 1234]


def test_demo_cancel_after_first_read() -> None:
    cancel = threading.Event()

    class _CancellingDemo(DemoDevice):
        def read_parameter(self, param: int) -> int | None:
            value = super().read_parameter(param)
            cancel.set()
            return value

    demo = _CancellingDemo()
    demo.write_parameter(8469, 7)
    values = demo.read_parameters([8469, 8940, 2407], cancel=cancel)
    assert values == [7, None, None]
    assert demo.parameter_reads == [8469]
