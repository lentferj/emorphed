# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The preset send: plan, safety copy, write, read back."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import library_fixtures as fx
import pytest

from emu import backup, banks, presetsend, records
from emu import bridge as b
from emu import messages as m
from emu import midimap as mm


def _words(index: int) -> list[int]:
    return [(index * 11 + offset) & 0x3FFF for offset in range(m.PRESET_WORDS)]


def _row(
    slot: int | None,
    *,
    label: str = "P-RAM",
    kind: str = banks.Kind.PRESET,
    seed: int = 0,
    name: str = "Invented",
) -> Any:
    return SimpleNamespace(
        kind=kind,
        record=fx.body_for(kind, name, seed=seed),
        slot=slot,
        name=name,
        source_label=label,
    )


class _In:
    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def ignore_types(self, **_kwargs: object) -> None:
        return None

    def get_message(self) -> tuple[bytes] | None:
        if not self.frames:
            return None
        return (self.frames.pop(0),)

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


class _Device:
    """A device whose stored presets can be read, written and broken."""

    description = "fake"
    device_id = 0
    channel = 0
    current_midimap: int | None = None
    port: str | None = None
    recv_port: str | None = None

    def __init__(
        self,
        *,
        fail_read: dict[int, BaseException] | None = None,
        fail_write: dict[int, BaseException] | None = None,
        disagree: bool = False,
        fail_readback_at: int | None = None,
        on_read: Any = None,
    ) -> None:
        self.presets = {index: _words(index) for index in range(128)}
        self.reads: list[int] = []
        self.writes: list[int] = []
        self._fail_read = fail_read or {}
        self._fail_write = fail_write or {}
        self._disagree = disagree
        self._fail_readback_at = fail_readback_at
        self._next_read_fails = False
        self._on_read = on_read

    def read_preset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        self.reads.append(index)
        if self._on_read is not None:
            self._on_read(index)
        if self._next_read_fails:
            self._next_read_fails = False
            raise TimeoutError("silent")
        failure = self._fail_read.get(index)
        if failure is not None:
            raise failure
        return list(self.presets[index])

    def send_preset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        self.writes.append(index)
        failure = self._fail_write.get(index)
        if failure is not None:
            raise failure
        self.presets[index] = [int(word) & 0x3FFF for word in words]
        if self._disagree:
            self.presets[index][5] ^= 0x01
        if self._fail_readback_at == index:
            self._next_read_fails = True


class TestThePresetDataFrame:
    def test_the_frame_round_trips_through_the_decoder(self) -> None:
        words = _words(3)
        frame = m.preset_data(words, number=5, device=2)
        assert len(frame) == m.PRESET_DATA_BYTES
        assert frame[:6] == bytes(
            [m.SYSEX_START, m.EMU_ID, m.MORPHEUS_ID, 2, 0x01, 0x01]
        )
        assert frame[6] == 5  # noqa: PLR2004
        assert frame[7] == 0
        assert frame[-2] == m.checksum(frame[8:-2])
        assert frame[-1] == m.SYSEX_END
        decoded = records.decode_frame(frame)
        assert decoded.category == records.RECORD
        assert decoded.record is not None
        assert decoded.record.index == 5  # noqa: PLR2004
        assert decoded.record.body == m.to_words(words)

    def test_a_short_body_is_refused(self) -> None:
        with pytest.raises(m.ProtocolError, match="278 words"):
            m.preset_data([1, 2, 3], number=0)

    def test_a_device_id_outside_the_wire_range_is_refused(self) -> None:
        with pytest.raises(m.ProtocolError, match="device ID"):
            m.preset_data(_words(0), number=0, device=16)


class TestTheBridgeSend:
    def test_a_ram_preset_is_one_frame_with_the_units_device_id(
        self,
    ) -> None:
        out = _Out()
        unit = b.MorpheusBridge(_In(), out, device_id=3)
        unit.send_preset(7, _words(7))
        assert len(out.sent) == 1
        decoded = records.decode_frame(bytes(out.sent[0]))
        assert decoded.record is not None
        assert decoded.record.index == 7  # noqa: PLR2004
        assert decoded.record.device_id == 3  # noqa: PLR2004

    def test_rom_is_refused_without_sending(self) -> None:
        out = _Out()
        unit = b.MorpheusBridge(_In(), out, device_id=0)
        with pytest.raises(m.ProtocolError, match="not writable"):
            unit.send_preset(banks.region("P-ROM").first, _words(0))
        assert out.sent == []

    def test_the_card_is_refused_without_sending(self) -> None:
        out = _Out()
        unit = b.MorpheusBridge(_In(), out, device_id=0)
        with pytest.raises(m.ProtocolError, match="not writable"):
            unit.send_preset(banks.region("P-CARD").first, _words(0))
        assert out.sent == []


class TestPlan:
    def test_a_database_row_targets_its_source_slot(self) -> None:
        """A library row carries ``source_slot``, not ``slot``.

        The CLI hands database records straight to the planner; missing that
        attribute used to allocate every target from RAM 0.
        """
        row = SimpleNamespace(
            kind=banks.Kind.PRESET,
            record=fx.body_for(banks.Kind.PRESET, "Invented"),
            source_slot=73,
            name="Invented",
            source_label="P-RAM",
        )
        targets = presetsend.plan([row])
        assert [target.index for target in targets] == [73]

    def test_a_ram_row_targets_its_own_slot(self) -> None:
        targets = presetsend.plan([_row(5)])
        assert [target.index for target in targets] == [5]

    def test_an_sqs_label_is_read_to_its_region(self) -> None:
        targets = presetsend.plan([_row(2, label="FORM 1 / P-RAM")])
        assert [target.index for target in targets] == [2]

    def test_a_rom_row_is_refused(self) -> None:
        with pytest.raises(presetsend.PresetSendError, match="not writable"):
            presetsend.plan([_row(0, label="P-ROM")])

    def test_a_card_row_is_refused(self) -> None:
        with pytest.raises(presetsend.PresetSendError, match="not writable"):
            presetsend.plan([_row(0, label="P-CARD")])

    def test_two_rows_for_one_slot_are_refused(self) -> None:
        with pytest.raises(
            presetsend.PresetSendError,
            match=r"preset 004: 'First' and 'Second'.*refusing",
        ):
            presetsend.plan(
                [
                    _row(4, name="First"),
                    _row(4, seed=1, name="Second"),
                ]
            )

    def test_rows_without_a_slot_are_allocated_in_order(self) -> None:
        targets = presetsend.plan([_row(None), _row(None, seed=1)])
        assert [target.index for target in targets] == [0, 1]

    def test_an_overrun_is_refused(self) -> None:
        with pytest.raises(presetsend.PresetSendError, match="refusing"):
            presetsend.plan([_row(127), _row(None, seed=1)])

    def test_a_hyperpreset_row_is_refused(self) -> None:
        with pytest.raises(presetsend.PresetSendError, match="only preset"):
            presetsend.plan([_row(0, kind=banks.Kind.HYPERPRESET)])

    def test_a_bad_body_is_refused(self) -> None:
        row = _row(0)
        row.record = b"\x00" * 4
        with pytest.raises(presetsend.PresetSendError, match="body"):
            presetsend.plan([row])


class TestExecute:
    def test_every_target_is_read_before_any_write(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        targets = presetsend.plan([_row(3), _row(4, seed=1)])
        outcome = presetsend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == (3, 4)
        assert device.writes == [3, 4]
        # Two safety reads, then one read after each write.
        assert device.reads[:4] == [3, 4, 3, 4]

    def test_the_safety_copy_holds_the_words_that_were_replaced(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        before = {index: list(device.presets[index]) for index in (3, 4)}
        targets = presetsend.plan([_row(3), _row(4, seed=1)])
        presetsend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        saved = backup.list_backups(str(tmp_path))
        assert len(saved) == 2  # noqa: PLR2004
        by_slot = {int(record.slot): record for record in saved}
        for index in (3, 4):
            assert (
                backup.load(by_slot[index].id, directory=str(tmp_path)).words
                == before[index]
            )

    def test_a_failed_safety_read_writes_nothing(self, tmp_path: Any) -> None:
        device = _Device(fail_read={4: TimeoutError("silent")})
        targets = presetsend.plan([_row(3), _row(4, seed=1)])
        with pytest.raises(presetsend.PresetSendError, match="nothing sent"):
            presetsend.execute(
                device, targets, directory=str(tmp_path), sleep=lambda _s: None
            )
        assert device.writes == []

    def test_a_failed_safety_backup_writes_nothing(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("emu.backup.save_preset", refuse)
        device = _Device()
        targets = presetsend.plan([_row(3)])
        with pytest.raises(presetsend.PresetSendError, match="disk full"):
            presetsend.execute(
                device, targets, directory=str(tmp_path), sleep=lambda _s: None
            )
        assert device.writes == []

    def test_a_read_back_that_disagrees_is_not_sent(
        self, tmp_path: Any
    ) -> None:
        device = _Device(disagree=True)
        targets = presetsend.plan([_row(3)])
        outcome = presetsend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.sent == ()
        assert len(outcome.failures) == 1
        assert "disagreed" in outcome.failures[0].reason
        assert outcome.previous == ()

    def test_a_timeout_after_a_write_stops_the_sweep(
        self, tmp_path: Any
    ) -> None:
        device = _Device(fail_readback_at=3)
        targets = presetsend.plan([_row(3), _row(4, seed=1), _row(5, seed=2)])
        outcome = presetsend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.failures[0].index == 3  # noqa: PLR2004
        assert outcome.unattempted == (4, 5)
        assert outcome.sent == ()

    def test_cancel_during_the_safety_read_stops_at_once(
        self, tmp_path: Any
    ) -> None:
        """A cancel must not wait for a whole bank of safety reads."""
        cancel = threading.Event()
        device = _Device(on_read=lambda _index: cancel.set())
        targets = presetsend.plan([_row(3), _row(4, seed=1), _row(5, seed=2)])
        outcome = presetsend.execute(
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

    def test_cancel_during_the_safety_copy_writes_nothing(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cancel = threading.Event()
        real = backup.save_preset

        def save_then_cancel(*args: Any, **kwargs: Any) -> Any:
            cancel.set()
            return real(*args, **kwargs)

        monkeypatch.setattr("emu.backup.save_preset", save_then_cancel)
        device = _Device()
        targets = presetsend.plan([_row(3), _row(4, seed=1)])
        outcome = presetsend.execute(
            device,
            targets,
            directory=str(tmp_path),
            cancel=cancel,
            sleep=lambda _s: None,
        )
        assert outcome.cancelled
        assert device.writes == []
        assert outcome.unattempted == (3, 4)
        # The copies that were written are named, not left orphaned.
        assert outcome.backup_dir
        assert backup.list_backups(outcome.backup_dir)

    def test_cancel_before_the_first_write_sends_nothing(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        targets = presetsend.plan([_row(3), _row(4, seed=1)])
        cancel = threading.Event()
        cancel.set()
        outcome = presetsend.execute(
            device,
            targets,
            directory=str(tmp_path),
            cancel=cancel,
            sleep=lambda _s: None,
        )
        assert outcome.cancelled
        assert outcome.sent == ()
        assert outcome.unattempted == (3, 4)
        assert device.writes == []

    def test_a_failed_write_is_one_failure_and_the_rest_continue(
        self, tmp_path: Any
    ) -> None:
        device = _Device(fail_write={3: m.ProtocolError("bad frame")})
        targets = presetsend.plan([_row(3), _row(4, seed=1)])
        outcome = presetsend.execute(
            device, targets, directory=str(tmp_path), sleep=lambda _s: None
        )
        assert outcome.failures[0].index == 3  # noqa: PLR2004
        assert outcome.sent == (4,)


class TestSafetyDirectory:
    def test_it_is_created_under_the_backup_tree(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        created = presetsend.new_safety_dir()
        assert created.startswith(str(tmp_path / presetsend.SAFETY_DIRNAME))
        assert __import__("os").path.isdir(created)


class TestTheMidiMapEditorStillWorks:
    def test_the_midimap_data_builder_is_unchanged(self) -> None:
        words = [index % 0x3FFF for index in range(360)]
        frame = m.midimap_data(words, number=0)
        assert len(frame) == m.MIDIMAP_DATA_BYTES
        assert mm.PARAM_BASE == 2048  # noqa: PLR2004


class TestTheFenceCheck:
    """A load's fence names the target; the safety read must still match."""

    def test_a_changed_name_refuses_before_any_write(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        target = presetsend.SendTarget(
            index=4,
            body=fx.body_for(banks.Kind.PRESET, "New"),
            name="New",
            source_label="P-RAM",
            replaces="Not the current name",
        )
        with pytest.raises(presetsend.PresetSendError, match="changed"):
            presetsend.execute(device, [target], directory=str(tmp_path))
        assert not device.writes

    def test_a_changed_body_with_the_same_name_refuses(
        self, tmp_path: Any
    ) -> None:
        device = _Device()
        current = device.read_preset(4)
        name = m.decode_name(current[: m.NAME_CHARS]).rstrip()
        target = presetsend.SendTarget(
            index=4,
            body=fx.body_for(banks.Kind.PRESET, "New", seed=3),
            name="New",
            source_label="P-RAM",
            replaces=name,
            replaces_body=fx.body_for(banks.Kind.PRESET, "Other", seed=4),
        )
        with pytest.raises(presetsend.PresetSendError, match="different body"):
            presetsend.execute(device, [target], directory=str(tmp_path))
        assert not device.writes

    def test_an_unchanged_fence_target_is_written(self, tmp_path: Any) -> None:
        device = _Device()
        current = device.read_preset(4)
        name = m.decode_name(current[: m.NAME_CHARS]).rstrip()
        target = presetsend.SendTarget(
            index=4,
            body=fx.body_for(banks.Kind.PRESET, "New", seed=5),
            name="New",
            source_label="P-RAM",
            replaces=name,
            replaces_body=m.to_words(current),
        )
        outcome = presetsend.execute(device, [target], directory=str(tmp_path))
        assert outcome.sent == (4,)
        assert device.writes == [4]


def test_progress_counts_the_safety_reads_and_copies_before_writing(
    tmp_path: Any,
) -> None:
    """A long prepare sweep reports every step, not just the writes."""
    device = _Device()
    targets = presetsend.plan([_row(0), _row(1)])
    seen: list[tuple[str, int, int, int]] = []

    def progress(
        index: int, done: int, total: int, *, failures: int, phase: str
    ) -> None:
        seen.append((phase, done, total, failures))

    outcome = presetsend.execute(
        device, targets, directory=str(tmp_path), progress=progress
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
