# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""A mapped file send must acknowledge reader damage before mapping.

The all-P-RAM own-slot branch already warns in its confirmation; the
ROM/card/mixed branch used to go straight to the source-region chooser
and drop every ``ImportIssue`` on the floor. These tests pin the
warning in front of that chooser -- and that neither the warning nor
cancelling it touches the unit. Every frame and name here is invented.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import library_fixtures as fx
import pytest
from textual.pilot import Pilot
from textual.widgets import DataTable, Static

from emorphed.app import EmorphedApp
from emorphed.demo import DemoDevice
from emu import banks, messages
from emu import catalog as cat
from emu.importer import ImportIssue, ImportSource, read_import
from vinsynlib.ui.confirm import ConfirmScreen
from vinsynlib.ui.modals import ChoiceScreen


class CountingDevice(DemoDevice):
    """Counts the silent reads a warning -- or its cancel -- must not do."""

    def __init__(self) -> None:
        super().__init__()
        self.names_calls = 0
        self.preset_reads = 0

    def reset_counters(self) -> None:
        self.names_calls = 0
        self.preset_reads = 0

    def names(
        self,
        kind: str = banks.Kind.PRESET,
        *,
        timeout: float | None = None,
    ) -> list[str]:
        self.names_calls += 1
        return super().names(kind, timeout=timeout)

    def read_preset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        self.preset_reads += 1
        return super().read_preset(index, timeout=timeout)


@pytest.fixture
def device() -> CountingDevice:
    return CountingDevice()


@pytest.fixture
def app(device: CountingDevice) -> EmorphedApp:
    return EmorphedApp(device, catalog=cat.empty())


def _assert_silent(device: CountingDevice) -> None:
    """No names request, no preset read and no write reached the unit."""
    assert device.names_calls == 0
    assert device.preset_reads == 0
    assert device.preset_writes == []
    assert device.parameter_reads == []
    assert device.parameter_writes == []
    assert device.selected_log == []


def _status(app: EmorphedApp) -> str:
    return str(app.query_one("#status", Static).render())


async def _pause_until(
    pilot: Pilot[None], predicate: Callable[[], bool]
) -> None:
    for _ in range(400):
        if predicate():
            return
        await pilot.pause()


def _rom_file(tmp_path: Path, *, damaged: int = 1) -> Path:
    """One valid P-ROM preset, then ``damaged`` checksum-broken copies."""
    valid_body = fx.body_for(banks.Kind.PRESET, "TidyRom", seed=11)
    frames = fx.frame_for(banks.Kind.PRESET, 128, valid_body)
    damaged_body = fx.body_for(banks.Kind.PRESET, "BrokenRom", seed=12)
    bad_checksum = (messages.checksum(damaged_body) + 1) & 0x7F
    frames += b"".join(
        fx.frame_for(
            banks.Kind.PRESET,
            129,
            damaged_body,
            checksum=bad_checksum,
        )
        for _ in range(damaged)
    )
    path = tmp_path / "rom.syx"
    path.write_bytes(frames)
    return path


def test_issue_warning_bounds_details_and_escapes_them() -> None:
    """Only the first eight issues are spelled out; the rest are counted."""
    issues = tuple(
        ImportIssue(
            location=f"frame {number}",
            category="malformed",
            detail=(
                "[red] checksum mismatch"
                if number == 1
                else "checksum mismatch"
            ),
        )
        for number in range(1, 11)
    )
    source = ImportSource(
        path="invented.syx",
        format="syx",
        records=(),
        issues=issues,
        foreign_frames=0,
        other_messages=0,
    )
    text = EmorphedApp._file_send_issue_warning(source, ())
    assert "10 reader issue(s)" in text
    assert "0 valid record(s) recovered" in text
    assert "frame 1" in text
    assert "frame 8" in text
    assert "frame 9" not in text
    assert "2 more reader issue(s) not shown" in text
    # File-derived detail is escaped for Rich markup, never raw.
    assert "\\[red] checksum mismatch" in text


async def test_damaged_rom_file_warns_and_cancel_sends_nothing(
    app: EmorphedApp,
    device: CountingDevice,
    tmp_path: Path,
) -> None:
    """The warning names the rejected frame; Cancel ends it, silently."""
    path = _rom_file(tmp_path)
    source = read_import(str(path))
    assert [record.slot.region.id for record in source.records] == ["P-ROM"]
    assert len(source.issues) == 1
    assert source.issues[0].location == "frame 2"
    assert "checksum" in source.issues[0].detail

    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        device.reset_counters()
        app._send_file_picked(str(path))
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ConfirmScreen)
        assert screen.confirm_text == "Continue"
        assert screen.cancel_text == "Cancel"
        prompt = screen.prompt_text
        assert "1 reader issue(s)" in prompt
        assert "1 valid record(s) recovered" in prompt
        assert "frame 2" in prompt
        assert "checksum" in prompt
        _assert_silent(device)

        await pilot.press("n")
        await _pause_until(
            pilot, lambda: not isinstance(app.screen, ConfirmScreen)
        )
        assert not isinstance(app.screen, ChoiceScreen)
        assert "send cancelled; nothing sent" in _status(app)
        _assert_silent(device)


async def test_damaged_rom_file_continue_reaches_chooser_with_valid_subset(
    app: EmorphedApp,
    device: CountingDevice,
    tmp_path: Path,
) -> None:
    """Continue offers exactly the valid P-ROM records, without a reread."""
    path = _rom_file(tmp_path)
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        device.reset_counters()
        app._send_file_picked(str(path))
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        _assert_silent(device)
        # Continue must use the already-parsed source: if it reread the
        # file it would find nothing here and refuse instead.
        path.unlink()

        await pilot.press("y")
        await _pause_until(pilot, lambda: isinstance(app.screen, ChoiceScreen))
        screen = app.screen
        assert isinstance(screen, ChoiceScreen)
        table = screen.query_one("#choice-table", DataTable)
        assert table.row_count == 1
        assert str(table.get_row_at(0)[1]) == "P-ROM \u2014 1 preset(s)"
        # The chooser itself reads no names and writes nothing.
        _assert_silent(device)


async def test_continue_after_the_gate_locks_refuses_before_the_chooser(
    app: EmorphedApp,
    device: CountingDevice,
    tmp_path: Path,
) -> None:
    """Locking the gate while the warning is up refuses the Continue."""
    path = _rom_file(tmp_path)
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        device.reset_counters()
        app._send_file_picked(str(path))
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        app._gate.toggle()

        await pilot.press("y")
        await _pause_until(
            pilot, lambda: not isinstance(app.screen, ConfirmScreen)
        )
        assert not isinstance(app.screen, ChoiceScreen)
        status = _status(app)
        assert "send refused" in status
        assert "nothing sent" in status
        _assert_silent(device)


async def test_clean_rom_file_reaches_the_chooser_without_a_warning(
    app: EmorphedApp,
    device: CountingDevice,
    tmp_path: Path,
) -> None:
    """No reader issues, no acknowledgement: straight to the chooser."""
    path = _rom_file(tmp_path, damaged=0)
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        device.reset_counters()
        app._send_file_picked(str(path))
        await pilot.pause()
        assert isinstance(app.screen, ChoiceScreen)
        assert not isinstance(app.screen, ConfirmScreen)
        table = app.screen.query_one("#choice-table", DataTable)
        assert str(table.get_row_at(0)[1]) == "P-ROM \u2014 1 preset(s)"
        _assert_silent(device)
