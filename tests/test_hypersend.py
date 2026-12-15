# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The hyperpreset send: plan, safety copy, write, read back, stop."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import library_fixtures as fx
import pytest

from emorphed.demo import DemoDevice
from emu import backup, banks, hypersend, records
from emu import messages as m


def _words(index: int) -> list[int]:
    """The invented words a fake unit already holds at ``index``."""
    words = m.encode_name(f"Stored{index:03d}")
    words.extend(
        (index * 17 + offset * 3) & 0x3FFF
        for offset in range(m.HYPERPRESET_WORDS - m.NAME_CHARS)
    )
    return words


def _row(  # noqa: PLR0913 -- a builder's knobs are its signature
    slot: int | None = None,
    *,
    label: str = "H-RAM",
    kind: str = banks.Kind.HYPERPRESET,
    seed: int = 0,
    name: str = "Invented",
    use_source_slot: bool = False,
) -> Any:
    kwargs: dict[str, Any] = {
        "kind": kind,
        "record": fx.body_for(kind, name, seed=seed),
        "name": name,
        "source_label": label,
    }
    if use_source_slot:
        kwargs["source_slot"] = slot
    else:
        kwargs["slot"] = slot
    return SimpleNamespace(**kwargs)


class _Device:
    """A device whose stored hyperpresets can be read, written and broken."""

    description = "fake"
    device_id = 2
    channel = 0
    current_midimap: int | None = None
    port: str | None = None
    recv_port: str | None = None

    def __init__(  # noqa: PLR0913 -- one knob per breakage the tests need
        self,
        *,
        fail_read: dict[int, BaseException] | None = None,
        fail_write: dict[int, BaseException] | None = None,
        disagree_at: int | None = None,
        fail_readback_at: int | None = None,
        short_readback_at: int | None = None,
        short_safety_at: int | None = None,
        on_read: Callable[[int], None] | None = None,
        on_write: Callable[[int], None] | None = None,
    ) -> None:
        self.hyperpresets = {
            index: _words(index) for index in range(banks.HYPERS_PER_BANK)
        }
        self.reads: list[int] = []
        self.writes: list[int] = []
        self._fail_read = fail_read or {}
        self._fail_write = fail_write or {}
        self._disagree_at = disagree_at
        self._fail_readback_at = fail_readback_at
        self._short_readback_at = short_readback_at
        self._short_safety_at = short_safety_at
        self._short_safety_done = False
        self._next_read_fails = False
        self._next_read_short = False
        self._on_read = on_read
        self._on_write = on_write

    def read_hyperpreset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        self.reads.append(index)
        if self._on_read is not None:
            self._on_read(index)
        if self._next_read_fails:
            self._next_read_fails = False
            raise TimeoutError("silent")
        if self._next_read_short:
            self._next_read_short = False
            return list(self.hyperpresets[index])[:-1]
        failure = self._fail_read.get(index)
        if failure is not None:
            raise failure
        if index == self._short_safety_at and not self._short_safety_done:
            self._short_safety_done = True
            return list(self.hyperpresets[index])[:-1]
        return list(self.hyperpresets[index])

    def send_hyperpreset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        self.writes.append(index)
        if self._on_write is not None:
            self._on_write(index)
        failure = self._fail_write.get(index)
        if failure is not None:
            raise failure
        self.hyperpresets[index] = [int(word) & 0x3FFF for word in words]
        if index == self._disagree_at:
            self.hyperpresets[index][5] ^= 0x01
        if index == self._fail_readback_at:
            self._next_read_fails = True
        if index == self._short_readback_at:
            self._next_read_short = True


class TestTheHyperpresetDataFrame:
    def test_the_frame_round_trips_through_the_decoder(self) -> None:
        words = _words(3)
        frame = m.hyperpreset_data(words, 5, device=2)
        assert len(frame) == m.HYPERPRESET_DATA_BYTES
        assert frame[:6] == bytes(
            [m.SYSEX_START, m.EMU_ID, m.MORPHEUS_ID, 2, 0x45, 0x01]
        )
        assert frame[6] == 5  # noqa: PLR2004
        assert frame[-1] == m.SYSEX_END
        decoded = records.decode_frame(frame)
        assert decoded.category == records.RECORD
        assert decoded.record is not None
        assert decoded.record.kind == banks.Kind.HYPERPRESET
        assert decoded.record.index == 5  # noqa: PLR2004
        assert decoded.record.body == m.to_words(words)


class TestPlan:
    def test_a_ram_row_targets_its_own_slot(self) -> None:
        targets = hypersend.plan([_row(5)])
        assert [target.index for target in targets] == [5]

    def test_a_database_row_targets_its_source_slot(self) -> None:
        targets = hypersend.plan([_row(73, use_source_slot=True)])
        assert [target.index for target in targets] == [73]

    def test_an_sqs_label_is_read_to_its_region(self) -> None:
        targets = hypersend.plan([_row(2, label="FORM 1 / H-RAM")])
        assert [target.index for target in targets] == [2]

    def test_a_file_label_with_a_number_is_read_to_its_region(self) -> None:
        targets = hypersend.plan(
            [_row(3, label="H-RAM 003", use_source_slot=True)]
        )
        assert [target.index for target in targets] == [3]

    def test_a_slot_object_row_targets_its_own_slot(self) -> None:
        row = SimpleNamespace(
            slot=banks.slot("H-RAM", 9),
            body=fx.body_for(banks.Kind.HYPERPRESET, "Invented"),
            name="Invented",
        )
        targets = hypersend.plan([row])
        assert [target.index for target in targets] == [9]
        assert targets[0].source_label == "H-RAM 009"

    def test_a_card_row_is_refused(self) -> None:
        with pytest.raises(hypersend.HyperSendError, match="not writable"):
            hypersend.plan([_row(0, label="H-CARD")])

    def test_a_card_file_row_is_refused(self) -> None:
        with pytest.raises(hypersend.HyperSendError, match="not writable"):
            hypersend.plan([_row(0, label="H-CARD 000", use_source_slot=True)])

    def test_a_card_slot_object_is_refused(self) -> None:
        row = SimpleNamespace(
            slot=banks.slot("H-CARD", 0),
            body=fx.body_for(banks.Kind.HYPERPRESET, "Invented"),
        )
        with pytest.raises(
            hypersend.HyperSendError,
            match=r"not writable|not a hyperpreset",
        ):
            hypersend.plan([row])

    def test_an_unlabelled_card_index_is_refused(self) -> None:
        with pytest.raises(
            hypersend.HyperSendError, match="refusing to write"
        ):
            hypersend.plan([_row(128, label="")])

    def test_a_preset_region_row_is_refused(self) -> None:
        with pytest.raises(
            hypersend.HyperSendError, match="not a hyperpreset"
        ):
            hypersend.plan([_row(0, label="P-RAM")])

    def test_a_preset_row_is_refused(self) -> None:
        with pytest.raises(hypersend.HyperSendError, match="only hyperpreset"):
            hypersend.plan([_row(0, kind=banks.Kind.PRESET)])

    def test_a_midimap_row_is_refused(self) -> None:
        with pytest.raises(hypersend.HyperSendError, match="only hyperpreset"):
            hypersend.plan([_row(0, kind=banks.Kind.MIDIMAP)])

    def test_two_rows_for_one_slot_are_refused(self) -> None:
        with pytest.raises(
            hypersend.HyperSendError,
            match=r"hyperpreset 004: 'First' and 'Second'.*refusing",
        ):
            hypersend.plan(
                [
                    _row(4, name="First"),
                    _row(4, seed=1, name="Second"),
                ]
            )

    def test_a_row_colliding_with_an_allocated_slot_is_refused(
        self,
    ) -> None:
        with pytest.raises(hypersend.HyperSendError, match="two rows target"):
            hypersend.plan([_row(None), _row(0, seed=1)])

    def test_rows_without_a_slot_are_allocated_in_order(self) -> None:
        targets = hypersend.plan(
            [_row(None), _row(None, seed=1), _row(None, seed=2)]
        )
        assert [target.index for target in targets] == [0, 1, 2]

    def test_an_overrun_is_refused(self) -> None:
        with pytest.raises(hypersend.HyperSendError, match="refusing"):
            hypersend.plan([_row(127), _row(None, seed=1)])

    def test_a_bad_body_is_refused(self) -> None:
        row = _row(0)
        row.record = b"\x00" * 4
        with pytest.raises(hypersend.HyperSendError, match="body"):
            hypersend.plan([row])

    def test_a_body_with_a_high_bit_set_is_refused(self) -> None:
        row = _row(0)
        body = bytearray(row.record)
        body[20] = 0x80
        row.record = bytes(body)
        with pytest.raises(hypersend.HyperSendError, match="seven-bit"):
            hypersend.plan([row])

    def test_an_empty_selection_is_refused(self) -> None:
        with pytest.raises(hypersend.HyperSendError, match="nothing to send"):
            hypersend.plan([])


class TestExecute:
    def test_every_target_is_read_before_any_write(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == (3, 4)
        assert outcome.uncertain == ()
        assert outcome.unattempted == ()
        assert outcome.failures == ()
        assert outcome.attempted == 2  # noqa: PLR2004
        assert device.writes == [3, 4]
        # Two safety reads, then one read-back after each write.
        assert device.reads == [3, 4, 3, 4]
        assert outcome.previous == (
            (3, tuple(_words(3))),
            (4, tuple(_words(4))),
        )

    def test_the_safety_copies_use_the_hyperpreset_region(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        before = {index: list(device.hyperpresets[index]) for index in (3, 4)}
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        saved = backup.list_backups(str(tmp_path))
        assert len(saved) == 2  # noqa: PLR2004
        by_number: dict[int, backup.DeviceRestoreRecord] = {}
        for record in saved:
            assert record.kind == backup.KIND_DEVICE
            assert record.id
            path = os.path.join(str(tmp_path), record.id)
            restored_records = backup.device_restore_plan(path)
            assert len(restored_records) == 1
            restored = restored_records[0]
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
            assert set(payload["blocks"]) == {f"H-RAM:{restored.number:03d}"}
            by_number[restored.number] = restored
        assert set(by_number) == {3, 4}
        for index in (3, 4):
            assert by_number[index].region == "H-RAM"
            assert by_number[index].kind == banks.Kind.HYPERPRESET
            assert list(by_number[index].words) == before[index]

    def test_a_failed_safety_read_writes_nothing(self, tmp_path: Any) -> None:
        device = _Device(fail_read={4: TimeoutError("silent")})
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        with pytest.raises(hypersend.HyperSendError, match="nothing sent"):
            hypersend.execute(
                device,
                targets,
                directory=str(tmp_path),
                sleep=lambda _s: None,
            )
        assert device.writes == []

    def test_a_short_safety_read_writes_nothing(self, tmp_path: Any) -> None:
        device = _Device(short_safety_at=4)
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        with pytest.raises(
            hypersend.HyperSendError, match="not 237; nothing sent"
        ):
            hypersend.execute(
                device,
                targets,
                directory=str(tmp_path),
                sleep=lambda _s: None,
            )
        assert device.writes == []

    def test_a_failed_safety_backup_writes_nothing(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("emu.backup.save_device", refuse)
        device = _Device()
        targets = hypersend.plan([_row(3)])
        with pytest.raises(
            hypersend.HyperSendError, match="nothing sent: disk full"
        ):
            hypersend.execute(
                device,
                targets,
                directory=str(tmp_path),
                sleep=lambda _s: None,
            )
        assert device.writes == []

    def test_a_safety_backup_failing_halfway_writes_nothing(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = backup.save_device
        calls = 0

        def fail_second(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 2:  # noqa: PLR2004
                raise OSError("disk full")
            return real(*args, **kwargs)

        monkeypatch.setattr("emu.backup.save_device", fail_second)
        device = _Device()
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        with pytest.raises(
            hypersend.HyperSendError,
            match=r"safety backup.*nothing sent",
        ):
            hypersend.execute(
                device,
                targets,
                directory=str(tmp_path),
                sleep=lambda _s: None,
            )
        assert device.writes == []
        # The first copy was persisted; it simply was never used to write.
        assert len(backup.list_backups(str(tmp_path))) == 1

    def test_a_read_back_that_disagrees_is_uncertain_and_stops(
        self, tmp_path: Any
    ) -> None:
        device = _Device(disagree_at=4)
        targets = hypersend.plan([_row(3), _row(4, seed=1), _row(5, seed=2)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == (3,)
        assert outcome.uncertain == (4,)
        assert outcome.unattempted == (5,)
        assert outcome.attempted == 2  # noqa: PLR2004
        assert len(outcome.failures) == 1
        assert outcome.failures[0].index == 4  # noqa: PLR2004
        assert outcome.failures[0].uncertain
        assert "disagreed (236/237 words agree)" in (
            outcome.failures[0].reason
        )
        assert device.writes == [3, 4]
        # Only the agreeing write carries its pre-write words for undo.
        assert outcome.previous == ((3, tuple(_words(3))),)

    def test_a_timeout_on_send_is_uncertain_and_stops(
        self, tmp_path: Any
    ) -> None:
        device = _Device(fail_write={3: TimeoutError("silent")})
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == ()
        assert outcome.uncertain == (3,)
        assert outcome.unattempted == (4,)
        assert outcome.failures[0].uncertain
        assert device.writes == [3]

    def test_a_protocol_error_on_send_also_stops_the_sweep(
        self, tmp_path: Any
    ) -> None:
        device = _Device(fail_write={3: m.ProtocolError("bad frame")})
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == ()
        assert outcome.uncertain == (3,)
        assert outcome.unattempted == (4,)
        assert device.writes == [3]

    def test_a_timeout_on_read_back_is_uncertain_and_stops(
        self, tmp_path: Any
    ) -> None:
        device = _Device(fail_readback_at=3)
        targets = hypersend.plan([_row(3), _row(4, seed=1), _row(5, seed=2)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == ()
        assert outcome.uncertain == (3,)
        assert outcome.unattempted == (4, 5)
        assert outcome.previous == ()

    def test_a_short_read_back_is_uncertain_and_stops(
        self, tmp_path: Any
    ) -> None:
        device = _Device(short_readback_at=3)
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == ()
        assert outcome.uncertain == (3,)
        assert outcome.unattempted == (4,)
        assert "236/237" in outcome.failures[0].reason

    def test_cancel_before_the_first_write_sends_nothing(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        cancel = threading.Event()
        cancel.set()
        outcome = hypersend.execute(
            device,
            targets,
            directory=str(tmp_path),
            cancel=cancel,
            sleep=lambda _s: None,
        )
        assert outcome.cancelled
        assert outcome.sent == ()
        assert outcome.uncertain == ()
        assert outcome.unattempted == (3, 4)
        assert device.reads == []
        assert device.writes == []

    def test_cancel_during_the_safety_read_stops_at_once(
        self, tmp_path: Any
    ) -> None:
        cancel = threading.Event()
        device = _Device(on_read=lambda _index: cancel.set())
        targets = hypersend.plan([_row(3), _row(4, seed=1), _row(5, seed=2)])
        outcome = hypersend.execute(
            device,
            targets,
            directory=str(tmp_path),
            cancel=cancel,
            sleep=lambda _s: None,
        )
        assert outcome.cancelled
        assert device.reads == [3]
        assert device.writes == []
        assert outcome.unattempted == (3, 4, 5)
        assert outcome.uncertain == ()

    def test_cancel_during_the_safety_copy_writes_nothing(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cancel = threading.Event()
        real = backup.save_device

        def save_then_cancel(*args: Any, **kwargs: Any) -> Any:
            result = real(*args, **kwargs)
            cancel.set()
            return result

        monkeypatch.setattr("emu.backup.save_device", save_then_cancel)
        device = _Device()
        targets = hypersend.plan([_row(3), _row(4, seed=1)])
        outcome = hypersend.execute(
            device,
            targets,
            directory=str(tmp_path),
            cancel=cancel,
            sleep=lambda _s: None,
        )
        assert outcome.cancelled
        assert device.writes == []
        assert outcome.unattempted == (3, 4)
        assert outcome.uncertain == ()
        assert outcome.backup_dir
        assert backup.list_backups(outcome.backup_dir)

    def test_cancel_between_writes_keeps_the_agreeing_write(
        self, tmp_path: Any
    ) -> None:
        cancel = threading.Event()
        device = _Device(on_write=lambda _index: cancel.set())
        targets = hypersend.plan([_row(3), _row(4, seed=1), _row(5, seed=2)])
        outcome = hypersend.execute(
            device,
            targets,
            directory=str(tmp_path),
            cancel=cancel,
            sleep=lambda _s: None,
        )
        assert outcome.cancelled
        assert outcome.sent == (3,)
        assert outcome.uncertain == ()
        assert outcome.unattempted == (4, 5)
        assert device.writes == [3]


class TestExecuteValidation:
    """Targets built by hand get the same fences as planned rows."""

    def test_a_card_target_is_refused_before_any_read(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        card_first = banks.region("H-CARD").first
        target = hypersend.SendTarget(
            index=card_first,
            body=fx.body_for(banks.Kind.HYPERPRESET, "Invented"),
            name="Invented",
            source_label="H-CARD",
        )
        with pytest.raises(hypersend.HyperSendError, match="not writable"):
            hypersend.execute(device, [target], directory=str(tmp_path))
        assert device.reads == []
        assert device.writes == []

    def test_duplicate_targets_are_refused_before_any_read(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        first = hypersend.SendTarget(
            index=3,
            body=fx.body_for(banks.Kind.HYPERPRESET, "First"),
            name="First",
            source_label="H-RAM",
        )
        second = hypersend.SendTarget(
            index=3,
            body=fx.body_for(banks.Kind.HYPERPRESET, "Second", seed=1),
            name="Second",
            source_label="H-RAM",
        )
        with pytest.raises(hypersend.HyperSendError, match="two rows target"):
            hypersend.execute(device, [first, second], directory=str(tmp_path))
        assert device.reads == []
        assert device.writes == []

    def test_a_bad_body_target_is_refused_before_any_read(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        target = hypersend.SendTarget(
            index=3,
            body=b"\x00" * 4,
            name="Invented",
            source_label="H-RAM",
        )
        with pytest.raises(hypersend.HyperSendError, match="body"):
            hypersend.execute(device, [target], directory=str(tmp_path))
        assert device.reads == []
        assert device.writes == []

    def test_an_empty_target_list_is_refused(self, tmp_path: Any) -> None:
        with pytest.raises(hypersend.HyperSendError, match="nothing to send"):
            hypersend.execute(_Device(), [], directory=str(tmp_path))


class TestTheFenceCheck:
    """A fence names the target; the safety read must still match it."""

    def test_a_changed_name_refuses_before_any_write(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        target = hypersend.SendTarget(
            index=4,
            body=fx.body_for(banks.Kind.HYPERPRESET, "New"),
            name="New",
            source_label="H-RAM",
            replaces="Not the current name",
        )
        with pytest.raises(hypersend.HyperSendError, match="changed"):
            hypersend.execute(device, [target], directory=str(tmp_path))
        assert not device.writes

    def test_a_changed_body_with_the_same_name_refuses(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        current = device.read_hyperpreset(4)
        name = m.decode_name(current[: m.NAME_CHARS]).rstrip()
        target = hypersend.SendTarget(
            index=4,
            body=fx.body_for(banks.Kind.HYPERPRESET, "New", seed=3),
            name="New",
            source_label="H-RAM",
            replaces=name,
            replaces_body=fx.body_for(banks.Kind.HYPERPRESET, "Other", seed=4),
        )
        with pytest.raises(hypersend.HyperSendError, match="different body"):
            hypersend.execute(device, [target], directory=str(tmp_path))
        assert not device.writes

    def test_an_unchanged_fence_target_is_written(self, tmp_path: Any) -> None:
        device = _Device()
        current = device.read_hyperpreset(4)
        name = m.decode_name(current[: m.NAME_CHARS]).rstrip()
        target = hypersend.SendTarget(
            index=4,
            body=fx.body_for(banks.Kind.HYPERPRESET, "New", seed=5),
            name="New",
            source_label="H-RAM",
            replaces=name,
            replaces_body=m.to_words(current),
        )
        outcome = hypersend.execute(device, [target], directory=str(tmp_path))
        assert outcome.sent == (4,)
        assert device.writes == [4]


class TestDemoAndSafetyDirectory:
    def test_the_demo_device_satisfies_the_send(self, tmp_path: Any) -> None:
        device = DemoDevice()
        body = fx.body_for(banks.Kind.HYPERPRESET, "Invented", seed=7)
        targets = hypersend.plan([_row(2, seed=7)])
        outcome = hypersend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == (2,)
        assert [index for index, _words in device.hyperpreset_writes] == [2]
        assert device.read_hyperpreset(2) == list(m.from_words(body))

    def test_the_safety_dir_is_created_under_the_backup_tree(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        created = hypersend.new_safety_dir()
        assert created.startswith(str(tmp_path / hypersend.SAFETY_DIRNAME))
        assert os.path.isdir(created)


def test_progress_counts_the_safety_reads_and_copies_before_writing(
    tmp_path: Any,
) -> None:
    """A long prepare sweep reports every step, not just the writes."""
    device = _Device()
    targets = hypersend.plan([_row(0), _row(1)])
    seen: list[tuple[str, int, int, int]] = []

    def progress(
        index: int, done: int, total: int, *, failures: int, phase: str
    ) -> None:
        seen.append((phase, done, total, failures))

    outcome = hypersend.execute(
        device,
        targets,
        directory=str(tmp_path),
        progress=progress,
        sleep=lambda _s: None,
    )
    assert outcome.sent == (0, 1)
    assert seen == [
        ("reading", 1, 2, 0),
        ("reading", 2, 2, 0),
        ("copying", 1, 2, 0),
        ("copying", 2, 2, 0),
        ("writing", 1, 2, 0),
        ("writing", 2, 2, 0),
    ]
