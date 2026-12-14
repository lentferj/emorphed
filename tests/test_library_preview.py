# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Synthetic library session, including its on-disk safety copy."""

import threading
from collections.abc import Sequence
from pathlib import Path

import pytest

from emorphed.demo import DemoDevice
from emorphed.edit import EditGate
from emorphed.library_preview import EmuLibraryPreviewer, PreviewSession
from emu import backup, banks, messages, params, preview
from vinsynlib.ui.library import (
    PREVIEW_FAILED,
    PREVIEW_MISMATCH,
    PREVIEW_REFUSED,
    PREVIEW_VERIFIED,
    Previewer,
    PreviewResult,
)

KIND = banks.Kind.PRESET
ORIGINAL = list(range(params.PRESET.count))
TARGET = [word + 1 for word in ORIGINAL]
BODY = messages.to_words(TARGET)
STOP_AFTER = 5  # writes before the cancelling fake sets the event


class Device:
    def __init__(self) -> None:
        self.device_id = 1
        self.words = ORIGINAL.copy()
        self.sweeps: list[int] = []
        self.read_count = 0
        self.writes = 0
        self.drop: set[int] = set()
        self.compare: int | None = None
        self.master_reads: list[int] = []
        self.plays = 0
        self.fail_play = False
        self.fail_write = False
        self.silent = False

    def read_parameter(self, param: int) -> int | None:
        self.master_reads.append(param)
        return self.compare

    def read_parameters(
        self,
        param_numbers: Sequence[int],
        *,
        cancel: threading.Event | None = None,
    ) -> list[int | None]:
        # One sweep is a run of batches; each starts after the last, so the
        # batch that begins at the base marks a new sweep.
        if param_numbers and param_numbers[0] == params.PRESET.base:
            self.sweeps.append(self.writes)
        values: list[int | None] = []
        for number in param_numbers:
            if cancel is not None and cancel.is_set():
                break
            self.read_count += 1
            offset = number - params.PRESET.base
            values.append(None if self.silent else self.words[offset])
        return values

    def write_parameter(self, param: int, value: int) -> None:
        if self.fail_write:
            raise OSError("write failed")
        self.writes += 1
        offset = param - params.PRESET.base
        if offset not in self.drop:
            self.words[offset] = value

    def audition(self) -> None:
        self.plays += 1
        if self.fail_play:
            raise OSError("no output")


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch) -> Device:
    monkeypatch.setattr(preview, "PARAM_GAP", 0)
    return Device()


@pytest.fixture
def session(tmp_path: Path) -> PreviewSession:
    return PreviewSession(directory=str(tmp_path))


@pytest.fixture
def adapter(device: Device, session: PreviewSession) -> Previewer:
    return EmuLibraryPreviewer(lambda: device, EditGate(armed=True), session)


def test_gate_and_device(device: Device, session: PreviewSession) -> None:
    locked = EmuLibraryPreviewer(lambda: device, EditGate(), session)
    assert locked.preview(BODY, KIND).outcome == PREVIEW_REFUSED
    assert not device.writes and not device.sweeps
    absent = EmuLibraryPreviewer(lambda: None, EditGate(armed=True), session)
    assert absent.preview(BODY, KIND).outcome == PREVIEW_REFUSED


def test_invalid_records(adapter: Previewer, device: Device) -> None:
    result = adapter.preview(BODY, banks.Kind.HYPERPRESET)
    assert result.outcome == PREVIEW_REFUSED
    assert "covers presets" in result.detail
    assert adapter.preview(BODY[:-1], KIND).outcome == PREVIEW_REFUSED
    assert not device.sweeps and not device.writes


def test_session(
    adapter: Previewer, device: Device, session: PreviewSession, tmp_path: Path
) -> None:
    assert adapter.preview(BODY, KIND) == PreviewResult(PREVIEW_VERIFIED)
    assert device.words == TARGET and device.plays == 0
    assert adapter.preview(BODY, KIND, play=True) == PreviewResult(
        PREVIEW_VERIFIED, played=True
    )
    assert device.plays == 1
    count = params.PRESET.count
    assert device.read_count == count * 3
    assert device.master_reads == [params.COMPARE_MODE]
    (copy,) = tmp_path.iterdir()
    assert backup.load(str(copy)).words == ORIGINAL
    assert session.dirty(KIND)
    assert not session.restore_all(device)
    assert device.words == ORIGINAL and not session.kinds()


def test_snapshot_refusal(
    adapter: Previewer, device: Device, session: PreviewSession, tmp_path: Path
) -> None:
    device.silent = True
    result = adapter.preview(BODY, KIND)
    assert result.outcome == PREVIEW_REFUSED
    assert "nothing was written" in result.detail
    device.silent = False
    blocked = tmp_path / "file"
    blocked.touch()
    session.directory = str(blocked)
    result = adapter.preview(BODY, KIND)
    assert result.outcome == PREVIEW_REFUSED
    assert "safety copy failed; nothing was written" in result.detail
    assert not session.dirty(KIND) and not device.writes


def test_silent_unit_costs_one_read(
    adapter: Previewer, device: Device
) -> None:
    device.silent = True
    result = adapter.preview(BODY, KIND)
    assert result.outcome == PREVIEW_REFUSED
    assert "did not answer at offset 0" in result.detail
    assert device.read_count == 1 and not device.writes


def test_cancel_stops_the_load(
    device: Device, session: PreviewSession
) -> None:
    cancel = threading.Event()
    cancel.set()
    adapter = EmuLibraryPreviewer(
        lambda: device, EditGate(armed=True), session, cancel=cancel
    )
    result = adapter.preview(BODY, KIND)
    # Cancelled before the snapshot: refused, and nothing was written.
    assert result.outcome == PREVIEW_REFUSED
    assert "cancelled" in result.detail and not device.writes
    # Cancelled during the load: not verified, and the restore still runs.
    cancel.clear()

    class Stopping(Device):
        def write_parameter(self, param: int, value: int) -> None:
            super().write_parameter(param, value)
            if self.writes == STOP_AFTER:
                cancel.set()

    stopping = Stopping()
    adapter = EmuLibraryPreviewer(
        lambda: stopping, EditGate(armed=True), session, cancel=cancel
    )
    result = adapter.preview(BODY, KIND)
    assert result.outcome == PREVIEW_FAILED
    assert f"cancelled after {STOP_AFTER} of" in result.detail
    assert not session.restore_all(stopping)
    assert stopping.words == ORIGINAL


def test_mismatch(adapter: Previewer, device: Device) -> None:
    device.drop = {51}
    result = adapter.preview(BODY, KIND, play=True)
    assert result.outcome == PREVIEW_MISMATCH and "51" in result.detail
    assert not device.plays
    device.drop = set(range(10))
    result = adapter.preview(BODY, KIND)
    assert "0, 1, 2, 3, 4, 5, 6, 7 +2 more" in result.detail


def test_failed_load(adapter: Previewer, device: Device) -> None:
    device.fail_write = True
    assert adapter.preview(BODY, KIND, play=True).outcome == PREVIEW_FAILED
    assert not device.plays


def test_failed_audition(adapter: Previewer, device: Device) -> None:
    device.fail_play = True
    result = adapter.preview(BODY, KIND, play=True)
    assert result.outcome == PREVIEW_VERIFIED and not result.played
    assert "audition failed: no output" in result.detail


def test_demo_compare_off() -> None:
    demo = DemoDevice()
    assert demo.read_parameter(326) == 0
    assert demo.parameter_reads == [326]
    with pytest.raises(messages.ProtocolError):
        demo.write_parameter(326, 1)


@pytest.mark.parametrize(
    "error", [messages.ProtocolError, TimeoutError, OSError]
)
def test_compare_unavailable(
    adapter: Previewer,
    device: Device,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
) -> None:
    def refuse(param: int) -> int:
        assert param == params.COMPARE_MODE
        raise error("Compare unavailable")

    monkeypatch.setattr(device, "read_parameter", refuse)
    assert adapter.preview(BODY, KIND) == PreviewResult(PREVIEW_VERIFIED)
    assert device.words == TARGET


def test_compare(adapter: Previewer, device: Device) -> None:
    device.compare = 1
    result = adapter.preview(BODY, KIND)
    assert result.outcome == PREVIEW_VERIFIED
    assert "Compare" in result.detail and "Preset menu" in result.detail


def test_compare_notice_arrives_before_the_snapshot(
    adapter: EmuLibraryPreviewer, device: Device
) -> None:
    device.compare = 1
    seen: list[tuple[str, int, int]] = []

    def notice(text: str) -> None:
        seen.append((text, device.writes, device.read_count))

    result = adapter.preview(BODY, KIND, notice=notice)
    assert result.outcome == PREVIEW_VERIFIED
    ((text, writes, reads),) = seen
    assert "does not report" in text and "Preset menu" in text
    assert writes == 0 and reads == 0


def test_restore_retry(
    adapter: Previewer, device: Device, session: PreviewSession
) -> None:
    assert adapter.preview(BODY, KIND).outcome == PREVIEW_VERIFIED
    device.drop = {37}
    (error,) = session.restore_all(device)
    assert "37" in error and session.dirty(KIND)
    device.drop.clear()
    assert not session.restore_all(device)
    assert device.words == ORIGINAL
