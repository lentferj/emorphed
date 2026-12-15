# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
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

"""Selection, device-only capture, and the bridge's raw-frame checks.

Every byte here is invented. A passing test says these synthetic pieces
agree with each other; it says nothing about a unit.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from emorphed.demo import DemoDevice, demo_name
from emu import banks, records
from emu import bridge as b
from emu import capture as cap
from emu import messages as m


def _words(kind: str, index: int, *, name: str | None = None) -> list[int]:
    """A deterministic invented record for one kind and index."""
    label = f"Invented{index:03d}" if name is None else name
    words = m.encode_name(label)
    words.extend(
        (index * 131 + offset * 7) & 0x3FFF
        for offset in range(records.WORD_COUNT[kind] - m.NAME_CHARS)
    )
    return words


def _frame(
    kind: str,
    index: int,
    *,
    name: str | None = None,
    device: int = 0,
) -> bytes:
    """One whole invented native frame, checksum included."""
    body = m.to_words(_words(kind, index, name=name))
    return bytes(
        [
            m.SYSEX_START,
            m.EMU_ID,
            m.MORPHEUS_ID,
            device,
            records.COMMAND_BY_KIND[kind],
            records.SUPPORTED_VERSION,
            index & 0x7F,
            (index >> 7) & 0x7F,
            *body,
            m.checksum(body),
            m.SYSEX_END,
        ]
    )


def _no_sleep(_seconds: float) -> None:
    return None


class _FakeIn:
    """The first ``get_message`` is the drain and must be empty."""

    def __init__(self, frames: list[bytes]) -> None:
        self._frames = list(frames)
        self._drained = False

    def ignore_types(self, **_kwargs: object) -> None:
        return None

    def get_message(self) -> tuple[bytes] | None:
        if not self._drained:
            self._drained = True
            return None
        if not self._frames:
            return None
        return (self._frames.pop(0),)


class _FakeOut:
    def __init__(self) -> None:
        self.sent: list[list[int]] = []

    def send_message(self, message: list[int]) -> None:
        self.sent.append(list(message))


class _FakeDevice:
    """A device that records every call, including the thread it ran on."""

    description: str = "fake"
    device_id: int = 0
    channel: int = 0
    current_midimap: int | None = None
    port: str | None = None
    recv_port: str | None = None

    def __init__(self, *, fail: Any = None, hook: Any = None) -> None:
        self.calls: list[tuple[str, int]] = []
        self.timeouts: list[tuple[str, float | None]] = []
        self.thread_ids: list[int] = []
        self.selects: list[banks.Slot] = []
        self.midimap_selects: list[int] = []
        self.parameter_writes: list[tuple[int, int]] = []
        self.stores: list[tuple[int, list[int]]] = []
        self.closed = False
        self._fail = fail or {}
        self._hook = hook

    def _call(
        self, name: str, index: int, *, timeout: float | None = None
    ) -> list[int]:
        self.calls.append((name, index))
        self.timeouts.append((name, timeout))
        self.thread_ids.append(threading.get_ident())
        if self._hook is not None:
            self._hook(name, index)
        failure = self._fail.get(index)
        if failure is not None:
            raise failure
        kind = {
            "read_preset": banks.Kind.PRESET,
            "read_hyperpreset": banks.Kind.HYPERPRESET,
            "read_midimap": banks.Kind.MIDIMAP,
        }[name]
        return _words(kind, index)

    def read_preset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        return self._call("read_preset", index, timeout=timeout)

    def send_preset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        """Record a preset write; the capture tests never call this."""
        self.calls.append(("send_preset", index))

    def send_hyperpreset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        """Record a hyperpreset write; the capture tests never call this.

        Present only to satisfy the expanded ``Device`` protocol. It does
        no I/O and holds no body -- a stray call shows up in ``calls``.
        """
        self.calls.append(("send_hyperpreset", index))

    def read_hyperpreset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        return self._call("read_hyperpreset", index, timeout=timeout)

    def read_midimap(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        return self._call("read_midimap", index, timeout=timeout)

    def version(self) -> list[int]:
        return [1, 0, 0]

    def configuration(self) -> list[int]:
        return [0]

    def names(self, kind: str) -> list[str]:
        return []

    def read_parameter(self, param: int) -> int | None:
        return None

    def read_parameters(
        self,
        param_numbers: Any,
        *,
        cancel: Any = None,
        sleep: Any = None,
    ) -> list[int | None]:
        """Answer each request from the fake's own state, honouring cancel.

        Fills the rest with ``None`` once ``cancel`` is set, the same
        contract the bridge uses; the capture tests never call this.
        """
        out: list[int | None] = []
        for number in param_numbers:
            if cancel is not None and cancel.is_set():
                out.append(None)
                continue
            out.append(self.read_parameter(number))
        return out

    def read_scratch_params(self) -> list[int | None]:
        return []

    def select(self, target: banks.Slot) -> None:
        self.selects.append(target)

    def select_midimap(self, number: int) -> None:
        self.midimap_selects.append(number)

    def write_parameter(
        self, param: int, value: int, *, timeout: float | None = None
    ) -> None:
        self.parameter_writes.append((param, value))

    def send_midimap(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        self.stores.append((index, list(words)))

    def close(self) -> None:
        self.closed = True


class TestSelection:
    def test_it_requires_at_least_one_region(self) -> None:
        with pytest.raises(ValueError, match="at least one region"):
            cap.selection(())

    def test_an_unknown_region_is_refused(self) -> None:
        with pytest.raises(LookupError, match="no region"):
            cap.selection(("NOPE",))

    def test_a_whole_region_is_selected_in_index_order(self) -> None:
        entry = banks.region("M-RAM")
        chosen = cap.selection(("M-RAM",))
        assert len(chosen) == entry.count
        assert [slot.index for slot in chosen] == list(
            range(entry.first, entry.first + entry.count)
        )
        assert all(slot.kind == entry.kind for slot in chosen)

    def test_repeated_regions_collapse_in_stable_order(self) -> None:
        rom = banks.region("P-ROM")
        ram = banks.region("P-RAM")
        chosen = cap.selection(("P-ROM", "P-RAM", "P-ROM"))
        assert len(chosen) == rom.count + ram.count
        assert [slot.index for slot in chosen] == list(
            range(rom.first, rom.first + rom.count)
        ) + list(range(ram.first, ram.first + ram.count))

    def test_slot_numbers_sort_and_collapse(self) -> None:
        chosen = cap.selection(("P-RAM",), (5, 2, 5, 0))
        assert [slot.index for slot in chosen] == [0, 2, 5]
        assert all(slot.region.id == "P-RAM" for slot in chosen)

    def test_a_slot_needs_exactly_one_distinct_region(self) -> None:
        with pytest.raises(ValueError, match="one distinct region"):
            cap.selection(("P-RAM", "P-ROM"), (0,))
        # Repeating the same region is still one distinct region.
        assert len(cap.selection(("P-RAM", "P-RAM"), (0,))) == 1

    def test_a_slot_number_outside_the_region_is_refused(self) -> None:
        entry = banks.region("M-RAM")
        with pytest.raises(LookupError, match="holds"):
            cap.selection(("M-RAM",), (entry.count,))
        with pytest.raises(LookupError, match="holds"):
            cap.selection(("M-RAM",), (-1,))

    def test_a_bool_is_not_a_slot_number(self) -> None:
        with pytest.raises(ValueError, match="not a slot number"):
            cap.selection(("P-RAM",), (True,))


class TestLocalNumbering:
    def test_p_rom_numbers_are_not_wire_indices(self) -> None:
        rom = banks.region("P-ROM")
        chosen = cap.selection(("P-ROM",), (0, 5))
        assert [slot.index for slot in chosen] == [rom.first, rom.first + 5]
        assert [slot.number for slot in chosen] == [0, 5]

    def test_p_card_includes_all_128_slots(self) -> None:
        card = banks.region("P-CARD")
        chosen = cap.selection(("P-CARD",), (0, card.count - 1))
        assert [slot.index for slot in chosen] == [card.first, card.last]

    def test_midimaps_use_their_own_local_numbers(self) -> None:
        ram = banks.region("M-RAM")
        card = banks.region("M-CARD")
        chosen = cap.selection(("M-RAM",), (0, ram.count - 1))
        chosen += cap.selection(("M-CARD",), (0, card.count - 1))
        assert [slot.index for slot in chosen] == [
            ram.first,
            ram.last,
            card.first,
            card.last,
        ]


class TestCaptureIsReadOnly:
    def test_it_reads_by_kind_and_never_selects_or_writes(self) -> None:
        chosen = (
            cap.selection(("P-RAM",), (0,))
            + cap.selection(("H-RAM",), (0,))
            + cap.selection(("M-RAM",), (0,))
        )
        device = _FakeDevice()
        outcome = cap.capture(device, chosen, sleep=_no_sleep)
        assert device.calls == [
            ("read_preset", 0),
            ("read_hyperpreset", 0),
            ("read_midimap", 0),
        ]
        assert outcome.attempted == len(chosen)
        assert device.selects == []
        assert device.midimap_selects == []
        assert device.parameter_writes == []
        assert device.stores == []
        assert not device.closed
        # The sweep runs synchronously on its caller's thread.
        assert set(device.thread_ids) == {threading.get_ident()}

    def test_bodies_are_the_validated_kind_widths(self) -> None:
        chosen = (
            cap.selection(("P-RAM",), (0,))
            + cap.selection(("H-RAM",), (0,))
            + cap.selection(("M-RAM",), (0,))
        )
        outcome = cap.capture(_FakeDevice(), chosen, sleep=_no_sleep)
        assert [len(record.body) for record in outcome.records] == [
            records.BODY_BYTES[slot.kind] for slot in chosen
        ]
        assert [record.slot for record in outcome.records] == list(chosen)

    def test_exact_requested_indices_for_rom_and_card(self) -> None:
        rom = banks.region("P-ROM")
        card = banks.region("P-CARD")
        chosen = cap.selection(("P-ROM",), (0, 5))
        chosen += cap.selection(("P-CARD",), (0, 7))
        device = _FakeDevice()
        cap.capture(device, chosen, sleep=_no_sleep)
        assert device.calls == [
            ("read_preset", rom.first),
            ("read_preset", rom.first + 5),
            ("read_preset", card.first),
            ("read_preset", card.first + 7),
        ]

    def test_exact_requested_indices_for_midimaps(self) -> None:
        ram = banks.region("M-RAM")
        card = banks.region("M-CARD")
        chosen = cap.selection(("M-RAM",), (0, ram.count - 1))
        chosen += cap.selection(("M-CARD",), (0, card.count - 1))
        device = _FakeDevice()
        cap.capture(device, chosen, sleep=_no_sleep)
        assert device.calls == [
            ("read_midimap", ram.first),
            ("read_midimap", ram.last),
            ("read_midimap", card.first),
            ("read_midimap", card.last),
        ]


class TestCaptureOutcomes:
    def test_a_short_body_is_a_failure_not_a_record(self) -> None:
        class _TruncatingDevice(_FakeDevice):
            def read_preset(
                self, index: int, *, timeout: float | None = None
            ) -> list[int]:
                words = super().read_preset(index, timeout=timeout)
                return words[:-1] if index == 0 else words

        chosen = cap.selection(("P-RAM",), (0, 1))
        device = _TruncatingDevice()
        outcome = cap.capture(device, chosen, sleep=_no_sleep)
        assert [record.slot.index for record in outcome.records] == [1]
        assert [failure.slot.index for failure in outcome.failures] == [0]
        assert (
            str(records.BODY_BYTES[banks.Kind.PRESET])
            in outcome.failures[0].reason
        )

    def test_timeout_abandons_the_region_and_the_next_one_proceeds(
        self,
    ) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        chosen += cap.selection(("P-ROM",), (0,))
        device = _FakeDevice(fail={1: TimeoutError("silent")})
        outcome = cap.capture(device, chosen, sleep=_no_sleep)
        assert outcome.planned == 4
        # The timed-out slot was requested; the next region's first slot
        # was requested too, so attempted counts three real requests.
        assert outcome.attempted == 3
        assert not outcome.cancelled
        assert [record.slot.index for record in outcome.records] == [
            0,
            banks.region("P-ROM").first,
        ]
        assert [failure.slot.index for failure in outcome.failures] == [1]
        assert outcome.failures[0].reason == "silent"
        assert outcome.unattempted == (banks.slot("P-RAM", 2),)

    def test_midimap_reads_are_bounded_not_the_bank_timeout(self) -> None:
        """A capture reads one stored object, not a whole bank reply.

        ``read_midimap``'s own default is :data:`emu.bridge.BANK_TIMEOUT`
        (40 s); left unbounded here, a no-card card-midimap sweep would
        wait 40 s per slot, far longer than the app's shutdown grace
        period. Capture must pass an explicit, ordinary request timeout.
        """
        chosen = cap.selection(("M-RAM",), (0,))
        device = _FakeDevice()
        cap.capture(device, chosen, sleep=_no_sleep)
        assert device.timeouts == [("read_midimap", b.DEFAULT_TIMEOUT)]

    def test_cancellation_before_the_sweep_attempts_nothing(self) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        event = threading.Event()
        event.set()
        device = _FakeDevice()
        outcome = cap.capture(device, chosen, cancel=event, sleep=_no_sleep)
        assert outcome.cancelled
        assert outcome.attempted == 0
        assert outcome.records == ()
        assert outcome.failures == ()
        assert outcome.unattempted == chosen
        assert device.calls == []

    def test_cancellation_during_the_sweep_keeps_what_was_read(self) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        event = threading.Event()

        def hook(_name: str, index: int) -> None:
            if index == 0:
                event.set()

        device = _FakeDevice(hook=hook)
        outcome = cap.capture(device, chosen, cancel=event, sleep=_no_sleep)
        assert outcome.cancelled
        assert outcome.attempted == 1
        assert [record.slot.index for record in outcome.records] == [0]
        assert outcome.unattempted == (
            banks.slot("P-RAM", 1),
            banks.slot("P-RAM", 2),
        )
        assert device.calls == [("read_preset", 0)]

    def test_cancellation_during_the_last_request_still_cancels(
        self,
    ) -> None:
        """A cancel set while the final read is in flight is not a no-op.

        Checking only before the next iteration would let this case run
        the loop to its natural end and report ``cancelled=False``, as
        though the user's cancel had arrived a moment too late to matter.
        """
        chosen = cap.selection(("P-RAM",), (0, 1))
        event = threading.Event()

        def hook(_name: str, index: int) -> None:
            if index == 1:
                event.set()

        device = _FakeDevice(hook=hook)
        outcome = cap.capture(device, chosen, cancel=event, sleep=_no_sleep)
        assert outcome.cancelled
        assert outcome.attempted == 2
        assert [record.slot.index for record in outcome.records] == [0, 1]
        assert outcome.unattempted == ()

    def test_progress_reports_attempted_over_planned(self) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        seen: list[tuple[int, int, int]] = []

        def progress(
            slot: banks.Slot,
            attempted: int,
            planned: int,
            **_counts: int,
        ) -> None:
            seen.append((slot.index, attempted, planned))

        cap.capture(
            _FakeDevice(),
            chosen,
            progress=progress,
            sleep=_no_sleep,
        )
        assert seen == [(0, 1, 3), (1, 2, 3), (2, 3, 3)]

    def test_progress_carries_the_failures_known_at_that_moment(self) -> None:
        """The counts are the sweep's, not a display's guess at zero."""
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        seen: list[tuple[int, int, int]] = []

        def progress(
            _slot: banks.Slot,
            attempted: int,
            _planned: int,
            *,
            failures: int,
            unattempted: int,
        ) -> None:
            seen.append((attempted, failures, unattempted))

        cap.capture(
            _FakeDevice(fail={0: m.ProtocolError("damaged frame")}),
            chosen,
            progress=progress,
            sleep=_no_sleep,
        )
        # The first report precedes the first read, so it knows of nothing;
        # the second already knows the one failure and still no skips.
        assert seen == [(1, 0, 0), (2, 1, 0), (3, 1, 0)]

    def test_progress_counts_an_abandoned_region_as_unattempted(self) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        seen: list[tuple[int, int]] = []

        def progress(
            _slot: banks.Slot,
            _attempted: int,
            _planned: int,
            *,
            failures: int,
            unattempted: int,
        ) -> None:
            seen.append((failures, unattempted))

        cap.capture(
            _FakeDevice(fail={0: TimeoutError("silent")}),
            chosen,
            progress=progress,
            sleep=_no_sleep,
        )
        # Nothing follows the timeout, because its region is abandoned.
        assert seen == [(0, 0)]

    def test_a_malformed_reply_fails_one_slot_and_continues(self) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1, 2))
        device = _FakeDevice(fail={1: m.ProtocolError("damaged frame")})
        outcome = cap.capture(device, chosen, sleep=_no_sleep)
        assert outcome.attempted == 3
        assert [record.slot.index for record in outcome.records] == [0, 2]
        assert [failure.slot.index for failure in outcome.failures] == [1]
        assert outcome.failures[0].reason == "damaged frame"
        assert outcome.unattempted == ()
        assert device.calls == [
            ("read_preset", 0),
            ("read_preset", 1),
            ("read_preset", 2),
        ]

    def test_a_transport_error_fails_one_slot_and_continues(self) -> None:
        chosen = cap.selection(("P-RAM",), (0, 1))
        device = _FakeDevice(fail={0: OSError("port gone")})
        outcome = cap.capture(device, chosen, sleep=_no_sleep)
        assert [failure.slot.index for failure in outcome.failures] == [0]
        assert [record.slot.index for record in outcome.records] == [1]

    def test_one_documented_gap_paces_every_kind(self) -> None:
        chosen = cap.selection(("P-RAM",), (0,)) + cap.selection(
            ("M-RAM",), (0,)
        )
        waits: list[float] = []
        cap.capture(_FakeDevice(), chosen, sleep=waits.append)
        assert waits == [b.PRESET_GAP]


class TestBridgeValidatesNumberedReplies:
    def test_a_bad_checksum_raises_instead_of_returning_words(self) -> None:
        index = banks.region("P-RAM").first
        raw = bytearray(_frame(banks.Kind.PRESET, index))
        raw[-2] ^= 0x01
        bridge = b.MorpheusBridge(
            _FakeIn([bytes(raw)]), _FakeOut(), device_id=0
        )
        with pytest.raises(m.ProtocolError, match="checksum"):
            bridge.request(
                m.preset_request(index),
                m.Command.PRESET_DATA,
                expected_number=index,
            )

    def test_a_valid_reply_returns_its_words(self) -> None:
        index = banks.region("P-RAM").first
        fake_out = _FakeOut()
        bridge = b.MorpheusBridge(
            _FakeIn([_frame(banks.Kind.PRESET, index)]),
            fake_out,
            device_id=0,
        )
        assert bridge.read_preset(index) == _words(banks.Kind.PRESET, index)
        assert fake_out.sent == [list(m.preset_request(index))]

    def test_a_damaged_late_reply_for_another_number_is_skipped(self) -> None:
        """A corrupt frame that names another slot is not this read's reply.

        A bad checksum still carries the slot it belongs to, so a late
        damaged reply for slot 1 must not fail a read of slot 0 that is
        still waiting for its own answer.
        """
        index = banks.region("P-RAM").first
        damaged = bytearray(_frame(banks.Kind.PRESET, index + 1))
        damaged[-2] ^= 0x01
        bridge = b.MorpheusBridge(
            _FakeIn([bytes(damaged), _frame(banks.Kind.PRESET, index)]),
            _FakeOut(),
            device_id=0,
        )
        assert bridge.read_preset(index) == _words(banks.Kind.PRESET, index)

    def test_a_damaged_reply_for_this_number_still_raises(self) -> None:
        index = banks.region("P-RAM").first
        damaged = bytearray(_frame(banks.Kind.PRESET, index))
        damaged[-2] ^= 0x01
        bridge = b.MorpheusBridge(
            _FakeIn([bytes(damaged)]), _FakeOut(), device_id=0
        )
        with pytest.raises(m.ProtocolError, match="checksum"):
            bridge.read_preset(index)

    def test_a_damaged_frame_with_no_number_still_raises(self) -> None:
        """A wrong width names no slot, so it cannot be skipped as a late
        reply; it is an error for the requested read."""
        index = banks.region("P-RAM").first
        whole = _frame(banks.Kind.PRESET, index)
        padded = whole[:-1] + b"\x00" + whole[-1:]
        bridge = b.MorpheusBridge(_FakeIn([padded]), _FakeOut(), device_id=0)
        with pytest.raises(m.ProtocolError, match="566 bytes"):
            bridge.read_preset(index)

    def test_a_late_reply_for_another_number_is_skipped(self) -> None:
        index = banks.region("P-RAM").first
        bridge = b.MorpheusBridge(
            _FakeIn(
                [
                    _frame(banks.Kind.PRESET, index + 1),
                    _frame(banks.Kind.PRESET, index),
                ]
            ),
            _FakeOut(),
            device_id=0,
        )
        assert bridge.read_preset(index) == _words(banks.Kind.PRESET, index)

    def test_a_reply_from_another_device_is_skipped(self) -> None:
        index = banks.region("P-RAM").first
        bridge = b.MorpheusBridge(
            _FakeIn(
                [
                    _frame(
                        banks.Kind.PRESET,
                        index,
                        name="WrongDev",
                        device=1,
                    ),
                    _frame(
                        banks.Kind.PRESET,
                        index,
                        name="RightDev",
                        device=0,
                    ),
                ]
            ),
            _FakeOut(),
            device_id=0,
        )
        words = bridge.read_preset(index)
        assert m.decode_name(words[: m.NAME_CHARS]).rstrip() == "RightDev"

    def test_hyperpreset_asks_44_low_seven_first_and_returns_237(
        self,
    ) -> None:
        index = banks.region("H-CARD").first + 1
        fake_out = _FakeOut()
        bridge = b.MorpheusBridge(
            _FakeIn([_frame(banks.Kind.HYPERPRESET, index)]),
            fake_out,
            device_id=0,
        )
        words = bridge.read_hyperpreset(index)
        request = fake_out.sent[0]
        assert request == list(m.hyperpreset_request(index))
        assert request[4] == m.Command.HYPERPRESET_REQUEST
        assert request[5] == (index & 0x7F)
        assert request[6] == (index >> 7)
        assert len(words) == records.WORD_COUNT[banks.Kind.HYPERPRESET]
        assert words == _words(banks.Kind.HYPERPRESET, index)

    def test_hyperpreset_refuses_an_index_past_the_card(self) -> None:
        fake_out = _FakeOut()
        bridge = b.MorpheusBridge(_FakeIn([]), fake_out, device_id=0)
        with pytest.raises(m.ProtocolError, match="0-255"):
            bridge.read_hyperpreset(256)
        assert fake_out.sent == []

    def test_a_wrong_width_midimap_still_raises_the_short_dump(self) -> None:
        index = banks.region("M-RAM").first
        body = m.to_words([1, 2, 3])
        short = bytes(
            [
                m.SYSEX_START,
                m.EMU_ID,
                m.MORPHEUS_ID,
                0,
                m.Command.MIDIMAP_DATA,
                records.SUPPORTED_VERSION,
                index & 0x7F,
                (index >> 7) & 0x7F,
                *body,
                m.checksum(body),
                m.SYSEX_END,
            ]
        )
        bridge = b.MorpheusBridge(_FakeIn([short]), _FakeOut(), device_id=0)
        with pytest.raises(
            b.MorpheusBridge._ShortMidimapDump, match="possible meaning"
        ):
            bridge.read_midimap(index)


class TestDemoHyperpreset:
    def test_it_returns_237_words_with_a_name_and_other_data(self) -> None:
        device = DemoDevice()
        words = device.read_hyperpreset(3)
        assert len(words) == records.WORD_COUNT[banks.Kind.HYPERPRESET]
        assert m.decode_name(words[: m.NAME_CHARS]).rstrip() == (
            demo_name("H-RAM", 3).rstrip()
        )
        # Not just a name: the invented tail carries values too.
        assert words[m.NAME_CHARS :] != [0] * (len(words) - m.NAME_CHARS)
        assert words != device.read_hyperpreset(4)

    def test_a_card_index_is_a_timeout_when_no_card_is_fitted(self) -> None:
        with pytest.raises(TimeoutError, match="card"):
            DemoDevice().read_hyperpreset(banks.region("H-CARD").first)
        assert (
            len(
                DemoDevice(card=True).read_hyperpreset(
                    banks.region("H-CARD").first
                )
            )
            == records.WORD_COUNT[banks.Kind.HYPERPRESET]
        )
