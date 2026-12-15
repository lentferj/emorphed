# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# The wire protocol is transcribed as data from E-mu's own MIDI
# Specification, printed in full as pages 225-250 of the Morpheus
# Operation Manual (E-mu Systems, 1993), and checked against 2176 preset
# dumps the instrument produced. The transport layer is ported from the
# sibling p2ked, x5ded, kwsed, rxved and nanosyned projects.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)

"""The browser. Every fixture is invented; no MIDI port is ever opened."""

import ast
import asyncio
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import library_fixtures as fx
import pytest
from textual.pilot import Pilot
from textual.widgets import Checkbox, DataTable, Static
from textual.worker import WorkerFailed

from emorphed.app import (
    VIEW_ALL,
    VIEW_ALL_FAVOURITES,
    VIEW_BANK_FAVOURITES,
    EmorphedApp,
    HyperpresetChange,
    MidimapChange,
    PresetChange,
)
from emorphed.demo import DemoDevice, _seed_midimap
from emorphed.loadui import LoadFenceScreen, LoadMapScreen
from emorphed.scan import ScanScreen
from emorphed.screens import (
    KEY_HINTS,
    DeviceBackupScreen,
    HyperSendProgressScreen,
    KeyHints,
    MidimapPickerScreen,
    MultiSelectScreen,
    ReportScreen,
    StartupProgressScreen,
)
from emu import backup as bk
from emu import banks, config, messages
from emu import catalog as cat
from emu import favorites as fav
from emu import midimap as mm
from vinsynlib.keys import LEGEND_SEPARATOR, wrap_blocks
from vinsynlib.ui.confirm import ConfirmScreen
from vinsynlib.ui.modals import ChoiceScreen, RatingFilter


@pytest.fixture
def device() -> DemoDevice:
    return DemoDevice()


@pytest.fixture
def app(device: DemoDevice) -> EmorphedApp:
    return EmorphedApp(device, catalog=cat.empty())


async def test_slot_rows_show_pc_lsb_msb(app: EmorphedApp) -> None:
    """The browser's own row carries the sequence bytes it would send.

    PC is only the program number under the default Program Map; the detail
    line says so. LSB is the measured Bank Select value; MSB is the
    controller-0 byte the sequence holds at zero. A midimap has none of the
    three and shows blanks rather than invented numbers.
    """
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one("#slot-table", DataTable)
        labels = [str(column.label) for column in table.columns.values()]
        assert labels[3:6] == ["PC", "LSB", "MSB"]

        row = table.get_row_at(0)
        assert row[3:6] == ["0", "0", "0"]  # P-RAM 000
        detail = str(app.query_one("#detail", Static).render())
        assert "PC 0" in detail and "default Program Map" in detail

        app._fill("H-RAM")
        await pilot.pause()
        row = table.get_row_at(0)
        assert row[3:6] == ["0", "2", "0"]  # H-RAM 000, measured bank 2

        app._fill("M-RAM")
        await pilot.pause()
        row = table.get_row_at(0)
        assert row[3:6] == ["", "", ""]


class InterleaveDemo(DemoDevice):
    """A demo whose MIDI calls are slow enough to overlap on purpose.

    It counts how many calls are inside the device at once, so a test can
    tell "one exchange at a time" (peak 1) from two workers driving the
    same device together (peak 2).
    """

    def __init__(self, delay: float = 0.2) -> None:
        super().__init__()
        self.delay = delay
        self._count_lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def _enter(self) -> None:
        with self._count_lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

    def _exit(self) -> None:
        with self._count_lock:
            self.active -= 1

    def names(
        self, kind: str = banks.Kind.PRESET, *, timeout: float | None = None
    ) -> list[str]:
        self._enter()
        try:
            time.sleep(self.delay)
            return super().names(kind, timeout=timeout)
        finally:
            self._exit()

    def select(self, target: banks.Slot) -> None:
        self._enter()
        try:
            time.sleep(self.delay)
            super().select(target)
        finally:
            self._exit()

    def select_midimap(self, number: int) -> None:
        self._enter()
        try:
            time.sleep(self.delay)
            super().select_midimap(number)
        finally:
            self._exit()


class Boom(Exception):
    """Not in ``_BRIDGE_ERRORS``, so the worker's ``finally`` is the guard."""


class ExplodingDemo(InterleaveDemo):
    """A device whose ``select`` raises past the worker's error handling."""

    def select(self, target: banks.Slot) -> None:
        self._enter()
        try:
            raise Boom("synthetic select failure")
        finally:
            self._exit()

    def select_midimap(self, number: int) -> None:
        self._enter()
        try:
            raise Boom("synthetic select failure")
        finally:
            self._exit()


class CountingLock:
    """A ``threading.Lock`` that counts releases, for the scan test."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.releases = 0

    def acquire(self, blocking: bool = True) -> bool:
        return bool(self._lock.acquire(blocking=blocking))

    def release(self) -> None:
        self.releases += 1
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()


def _app_with(device: DemoDevice, tmp_path: Path) -> EmorphedApp:
    return EmorphedApp(
        device,
        catalog=cat.empty(),
        config_path=str(tmp_path / "config.toml"),
    )


def _capture(app: EmorphedApp) -> list[tuple[str, bool]]:
    """Record every status message the app reports from now on."""
    said: list[tuple[str, bool]] = []
    original = app.notify_status

    def capture(message: str, *, refused: bool = False) -> None:
        said.append((message, refused))
        original(message, refused=refused)

    app.notify_status = capture  # type: ignore[method-assign]
    return said


async def test_send_file_from_the_browser(
    app: EmorphedApp,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """`s` plans a file's presets, confirms, then writes through the fence."""
    monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
    source = tmp_path / "in.syx"
    source.write_bytes(fx.frame_for(banks.Kind.PRESET, 3, name="Imported"))
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._send_file_picked(str(source))
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")
        status = app.query_one("#status", Static)
        for _ in range(400):
            await pilot.pause()
            if "wrote" in str(status.render()):
                break
        assert "wrote 1 preset(s)" in str(status.render())
        assert list((tmp_path / "safety").iterdir())
        assert cast(DemoDevice, app.device).read_preset(3) == list(
            messages.from_words(fx.body_for(banks.Kind.PRESET, "Imported"))
        )


async def test_s_file_from_another_region_is_mapped(
    app: EmorphedApp,
    device: DemoDevice,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """`s` on a mixed file offers a source region, then the mapping."""
    monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
    source = tmp_path / "mixed.syx"
    source.write_bytes(
        fx.frame_for(banks.Kind.PRESET, 128, name="Cobalt")
        + fx.frame_for(banks.Kind.PRESET, 256, name="Beta")
    )
    rom_before = device.read_preset(128)
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._send_file_picked(str(source))
        await pilot.pause()
        assert isinstance(app.screen, ChoiceScreen)
        await pilot.press("enter")
        for _ in range(400):
            if isinstance(app.screen, LoadMapScreen):
                break
            await pilot.pause()
        assert isinstance(app.screen, LoadMapScreen)
        mapping = app.screen
        source_table = mapping.query_one("#source-table", DataTable)
        assert source_table.get_row_at(0)[2] == "000"
        assert str(source_table.get_row_at(0)[3]) != "refused"
        await pilot.press("ctrl+s")
        for _ in range(400):
            if isinstance(app.screen, LoadFenceScreen):
                break
            await pilot.pause()
        assert isinstance(app.screen, LoadFenceScreen)
        await pilot.press("a", "w")
        status = app.query_one("#status", Static)
        for _ in range(400):
            await pilot.pause()
            if "wrote" in str(status.render()):
                break
        assert "wrote 1 preset(s)" in str(status.render())
        assert cast(DemoDevice, app.device).read_preset(0) == (
            messages.from_words(fx.body_for(banks.Kind.PRESET, "Cobalt"))
        )
        assert device.read_preset(128) == rom_before


async def test_s_file_larger_than_ram_opens_unassigned(
    app: EmorphedApp,
    device: DemoDevice,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A region with more records than P-RAM holds opens unassigned."""
    monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
    card = banks.region("P-CARD")
    frames = b"".join(
        fx.frame_for(
            banks.Kind.PRESET,
            card.first + number,
            fx.body_for(banks.Kind.PRESET, f"Card{number:03d}", seed=number),
            name=f"Card{number:03d}",
        )
        for number in range(card.count)
    )
    frames += fx.frame_for(
        banks.Kind.PRESET,
        card.first,
        fx.body_for(banks.Kind.PRESET, "CardAgain", seed=999),
        name="CardAgain",
    )
    source = tmp_path / "card.syx"
    source.write_bytes(frames)
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._send_file_picked(str(source))
        await pilot.pause()
        assert isinstance(app.screen, ChoiceScreen)
        await pilot.press("enter")
        for _ in range(400):
            if isinstance(app.screen, LoadMapScreen):
                break
            await pilot.pause()
        assert isinstance(app.screen, LoadMapScreen)
        mapping = app.screen
        source_table = mapping.query_one("#source-table", DataTable)
        assert source_table.get_row_at(0)[2] == "—"
        await pilot.press("space")
        await pilot.pause()
        assert source_table.get_row_at(0)[2] == "000"
        await pilot.press("ctrl+s")
        for _ in range(400):
            if isinstance(app.screen, LoadFenceScreen):
                break
            await pilot.pause()
        assert isinstance(app.screen, LoadFenceScreen)
        await pilot.press("a", "w")
        status = app.query_one("#status", Static)
        for _ in range(400):
            await pilot.pause()
            if "wrote" in str(status.render()):
                break
        assert "wrote 1 preset(s)" in str(status.render())
        assert len(device.preset_writes) == 1
        assert device.preset_writes[0][0] == 0
        assert device.read_preset(0) == messages.from_words(
            fx.body_for(banks.Kind.PRESET, "Card000", seed=0)
        )


async def _settle(
    app: EmorphedApp, pilot: Pilot[None], tries: int = 400
) -> None:
    """Wait until the app reports no exchange in flight."""
    for _ in range(tries):
        if not app._busy:
            return
        await asyncio.sleep(0.01)
        await pilot.pause()


async def _wait_for_live(
    app: EmorphedApp, pilot: Pilot[None], tries: int = 400
) -> None:
    """Wait until a read has landed a live name on the main thread."""
    for _ in range(tries):
        if app.catalog.live_name("P-RAM", 0) is not None:
            return
        await asyncio.sleep(0.01)
        await pilot.pause()


class TestStartup:
    async def test_both_panes_fill(self, app: EmorphedApp) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.query_one("#bank-table", DataTable).row_count == len(
                banks.REGIONS
            )
            assert app.query_one("#slot-table", DataTable).row_count == 128


class TestCursorIsSilent:
    """The property that decides whether this can sit open next to a
    running sequencer. First test in every sibling project."""

    async def test_moving_in_the_slot_pane_sends_nothing(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#slot-table").focus()
            for _ in range(12):
                await pilot.press("down")
            await pilot.press("end")
            await pilot.pause()
            assert device.selected_log == []

    async def test_moving_between_regions_sends_nothing(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#bank-table").focus()
            for _ in range(len(banks.REGIONS) + 2):
                await pilot.press("down")
            await pilot.pause()
            assert device.selected_log == []

    async def test_reading_names_sends_no_program_change(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("r")
            for _ in range(20):
                await pilot.pause()
            assert device.selected_log == []

    async def test_cycling_the_view_sends_nothing(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for _ in range(4):
                await pilot.press("v")
            await pilot.pause()
            assert device.selected_log == []


class TestOnlyPresetsAreSelected:
    """A midimap has no program change. One aimed at it would land on a
    preset instead, so Enter refuses before anything is sent."""

    async def test_enter_on_a_preset_selects(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.press("enter")
            for _ in range(8):
                await pilot.pause()
            assert len(device.selected_log) == 1
            assert device.selected_log[0][0].kind == banks.Kind.PRESET

    async def test_enter_on_a_midimap_opens_a_confirmation(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("M-RAM")
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(8):
                await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            assert device.selected_log == []
            assert device.selected_midimaps == []

    async def test_confirming_makes_the_midimap_current(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("M-RAM")
            await pilot.pause()
            table = app.query_one("#slot-table", DataTable)
            table.move_cursor(row=3)
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(8):
                await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            for _ in range(20):
                await pilot.pause()
            assert device.selected_midimaps == [3]
            assert device.selected_log == []

    async def test_cancelling_sends_nothing(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("M-RAM")
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(8):
                await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("n")
            for _ in range(8):
                await pilot.pause()
            assert device.selected_midimaps == []
            assert device.selected_log == []

    async def test_enter_on_a_midimap_sends_nothing_before_confirming(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("M-RAM")
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.press("enter")
            for _ in range(8):
                await pilot.pause()
            assert device.selected_midimaps == []
            assert device.selected_log == []

    async def test_two_selections_in_a_row_send_one(self) -> None:
        """The busy guard is set where it is checked, on the main thread."""
        demo = DemoDevice(latency=0.5)
        app = EmorphedApp(demo, catalog=cat.empty())
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            app.action_select()
            app.action_select()
            for _ in range(60):
                await pilot.pause()
            assert len(demo.selected_log) == 1


class TestHyperpresetSelectable:
    async def test_enter_on_a_hyperpreset_selects(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("H-RAM")
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            _capture(app)
            await pilot.press("enter")
            for _ in range(8):
                await pilot.pause()
            assert len(device.selected_log) == 1
            assert device.selected_log[0][0].kind == banks.Kind.HYPERPRESET
            assert device.selected_midimaps == []


class TestReadingNames:
    async def test_one_request_fills_every_region_of_that_kind(
        self, app: EmorphedApp
    ) -> None:
        """The reply is one flat list across RAM, ROM and card; splitting
        it back into regions is the only place that mapping exists."""
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("r")
            for _ in range(30):
                await pilot.pause()
            assert app.catalog.live_name("P-RAM", 0) is not None
            assert app.catalog.live_name("P-ROM", 0) is not None

    async def test_a_missing_card_leaves_its_region_empty(
        self, app: EmorphedApp
    ) -> None:
        """The demo has no card, so the reply is short -- which is what a
        missing card looks like, not a fault."""
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("r")
            for _ in range(30):
                await pilot.pause()
            assert app.catalog.live_name("P-CARD", 0) is None


class TestPrintedNamesComeBack:
    """The key grammar is kindless on both front ends, so a printed name
    reaches the browser before anything has been read off the unit."""

    async def test_a_printed_name_shows_before_any_read(self) -> None:
        catalog = cat.Catalog([cat.Entry("P-RAM", 0, "Invented Name")])
        app = EmorphedApp(DemoDevice(), catalog=catalog)
        async with app.run_test() as pilot:
            await pilot.pause()
            table = app.query_one("#slot-table", DataTable)
            assert table.get_cell("P-RAM:000", "name") == "Invented Name"

    async def test_a_live_name_wins_and_is_marked(self) -> None:
        catalog = cat.Catalog([cat.Entry("P-RAM", 0, "Invented Name")])
        catalog.set_live_name("P-RAM", 0, "Other")
        app = EmorphedApp(DemoDevice(), catalog=catalog)
        async with app.run_test() as pilot:
            await pilot.pause()
            table = app.query_one("#slot-table", DataTable)
            shown = table.get_cell("P-RAM:000", "name")
            assert "Other" in shown
            assert "*" in shown
            assert "Invented Name" not in shown


class TestFavouritesActOnTheRowNotThePane:
    async def test_f_uses_the_rows_own_region(self, tmp_path: Path) -> None:
        store = fav.Favorites(str(tmp_path / "f.db"))
        store.add("P-ROM", 5, name="Invented", rating=3)
        app = EmorphedApp(DemoDevice(), catalog=cat.empty(), favorites=store)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.view_mode = VIEW_ALL_FAVOURITES
            app._fill("P-RAM")  # pane elsewhere; row is P-ROM 5
            await pilot.pause()
            assert [(e.bank_id, e.number) for e in app._current] == [
                ("P-ROM", 5)
            ]
            app.query_one("#slot-table").focus()
            await pilot.press("f")
            for _ in range(4):
                await pilot.pause()
            assert store.get("P-RAM", 5) is None, "favourited the wrong region"
            assert store.get("P-ROM", 5) is None, "P-ROM 5 should be off now"
        store.close()


class TestTheDeviceIdIsNotTheChannel:
    """This instrument has both, set in different places on it."""

    async def test_the_picker_rejects_an_out_of_range_id(
        self, app: EmorphedApp
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            before = app.device.device_id
            app.action_pick_device_id()
            await pilot.pause()
            app.screen.dismiss("99")
            for _ in range(4):
                await pilot.pause()
            assert app.device.device_id == before


class TestStructuralRules:
    def _workers(self) -> Iterator[ast.FunctionDef]:
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "emorphed",
            "app.py",
        )
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            if any(
                (
                    isinstance(d, ast.Call)
                    and getattr(d.func, "id", "") == "work"
                )
                or getattr(d, "id", "") == "work"
                for d in node.decorator_list
            ):
                yield node

    def test_there_are_workers_to_check(self) -> None:
        assert list(self._workers())

    def test_no_worker_touches_the_store_or_the_catalog(self) -> None:
        """SQLite refuses cross-thread use, and a worker that asks for
        `len(self.favorites)` raises out of the worker, ending the app."""
        offenders = []
        for node in self._workers():
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Attribute)
                    and inner.attr in ("favorites", "catalog")
                    and isinstance(inner.value, ast.Name)
                    and inner.value.id == "self"
                ):
                    offenders.append(node.name)
        assert not offenders, (
            f"worker(s) {sorted(set(offenders))} reach self.favorites or "
            f"self.catalog; workers do MIDI and hand off"
        )

    def test_no_worker_sets_the_busy_flag_itself(self) -> None:
        offenders = []
        for node in self._workers():
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Assign)
                    and any(
                        isinstance(t, ast.Attribute) and t.attr == "_busy"
                        for t in inner.targets
                    )
                    and getattr(inner.value, "value", None) is True
                ):
                    offenders.append(node.name)
        assert not offenders, f"worker(s) {offenders} set _busy themselves"


class TestUndoPins:
    def test_busy_undo_refuses(self, app: "EmorphedApp") -> None:
        said = []

        def capture(message: str, refused: bool = False) -> None:
            said.append((message, refused))

        app.notify_status = capture  # type: ignore[method-assign]
        app._busy_gate.refuse("busy")
        asyncio.run(app.action_undo())
        assert ("busy", True) in said

    async def test_cancelling_an_undo_returns_its_records(self) -> None:
        """A cancelled restore must not lose what plan() consumed."""
        app = EmorphedApp(DemoDevice(), demo=True)
        app._gate.armed = True
        app._push_change(PresetChange(0, tuple(range(278))))
        started = asyncio.Event()

        async def slow_restore(
            index: int, words: tuple[int, ...]
        ) -> tuple[bool, str]:
            started.set()
            await asyncio.Event().wait()
            return True, ""  # pragma: no cover

        app._restore_preset = slow_restore  # type: ignore[method-assign]
        task = asyncio.create_task(app._undo_master_edits(1))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(app._changes) == 1

    def test_favouriting_pushes_change(self, tmp_path: Path) -> None:
        store = fav.Favorites(str(tmp_path / "f.db"))
        try:
            app = EmorphedApp(
                DemoDevice(), catalog=cat.empty(), favorites=store
            )
            assert app._changes == []
        finally:
            store.close()


class TestHyperpresetUndo:
    """One hyperpreset undo, synthetic: no port and no hardware claim."""

    def test_a_hyper_write_is_an_undo_item(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        original = tuple(device.read_hyperpreset(3))
        change = HyperpresetChange(3, original)
        # The write path pushes one of these per agreed hyperpreset write;
        # the record carries the SysEx index and the 237 prior words.
        app._push_change(change)
        assert app._changes == [change]
        assert next(iter(app._undo_log)).label == "hyperpreset"

    async def test_z_restores_the_words_with_a_fresh_safety_copy(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        original = tuple(device.read_hyperpreset(3))
        changed = [(word + 1) & 0x3FFF for word in original]
        device.send_hyperpreset(3, changed)
        assert device.read_hyperpreset(3) == changed
        app._gate.toggle()
        app._push_change(HyperpresetChange(3, original))
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
        assert device.read_hyperpreset(3) == list(original)
        assert device.hyperpreset_writes[-1] == (3, list(original))
        copies = list(Path(tmp_path).rglob("H-RAM-003*.json"))
        assert copies, "the undo must take a fresh copy of the target slot"
        assert app._changes == []
        assert any("undid 1 hyperpreset" in m for m, _ in said), said
        assert any("restored hyperpreset 003" in m for m, _ in said), said

    async def test_a_disagreeing_read_back_keeps_the_record(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        index = 4
        original = tuple(device.read_hyperpreset(index))
        real_read = device.read_hyperpreset

        def disagreeing(
            slot: int, *, timeout: float | None = None
        ) -> list[int]:
            words = real_read(slot, timeout=timeout)
            if slot == index and device.hyperpreset_writes:
                return [word ^ 1 for word in words]
            return words

        device.read_hyperpreset = disagreeing  # type: ignore[assignment]
        app._gate.toggle()
        app._push_change(HyperpresetChange(index, original))
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
        assert len(app._changes) == 1
        assert isinstance(app._changes[0], HyperpresetChange)
        assert device.hyperpreset_writes  # the write was attempted
        assert not any("restored hyperpreset" in m for m, _ in said), said
        assert any("could not be applied" in m for m, _ in said), said

    async def test_a_silent_write_keeps_the_record(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        index = 5
        original = tuple(device.read_hyperpreset(index))

        def silent(index: int, words: Any, *, timeout: Any = None) -> None:
            raise TimeoutError("no answer from the unit")

        device.send_hyperpreset = silent  # type: ignore[method-assign]
        app._gate.toggle()
        app._push_change(HyperpresetChange(index, original))
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
        assert len(app._changes) == 1
        assert not any("restored hyperpreset" in m for m, _ in said), said
        assert any("uncertain" in m for m, _ in said), said

    async def test_a_locked_gate_sends_nothing(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        index = 6
        original = tuple(device.read_hyperpreset(index))
        app._push_change(HyperpresetChange(index, original))
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
        assert device.hyperpreset_writes == []
        assert len(app._changes) == 1
        assert any(refused for _, refused in said), said
        assert not any("restored hyperpreset" in m for m, _ in said), said


class TestRatingFilterPins:
    def test_filter_narrows_the_visible_list(self, tmp_path: Path) -> None:
        store = fav.Favorites(str(tmp_path / "f.db"))
        try:
            bank = banks.region_ids()[0]
            slots = banks.slots(bank)
            store.add(bank, slots[0].number, name="invented 0", rating=3)
            store.add(bank, slots[1].number, name="invented 1", rating=5)
            app = EmorphedApp(
                DemoDevice(), catalog=cat.empty(), favorites=store
            )
            app.rating_filter = RatingFilter(stars=3, at_least=False)
            shown = [e.number for e in app._visible(bank)]
            assert slots[0].number in shown
            # the 5-star slot is filtered out under an exact-3 filter
            assert slots[1].number not in shown
        finally:
            store.close()


class TestOneExchangeAtATime:
    """Two workers must never drive the device at once.

    The shared gate refuses on the main thread, but entering the gate
    clears that refusal -- so a worker that consumes its own reservation
    leaves a window where both ``check()`` and ``is_busy()`` are clear.
    The exchange claim closes it: the main thread takes it before
    spawning and the worker releases it in a ``finally``.
    """

    async def test_a_read_while_selecting_is_refused(
        self, tmp_path: Path
    ) -> None:
        device = InterleaveDemo()
        app = _app_with(device, tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            said = _capture(app)
            app.action_select()
            app.action_read_names()
            await _settle(app, pilot)
            assert ("busy", True) in said
            assert len(device.selected_log) == 1
            assert device.peak == 1

    async def test_a_select_while_reading_is_refused(
        self, tmp_path: Path
    ) -> None:
        device = InterleaveDemo()
        app = _app_with(device, tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#slot-table").focus()
            await pilot.pause()
            said = _capture(app)
            app.action_read_names()
            app.action_select()
            await _settle(app, pilot)
            assert ("busy", True) in said
            assert device.selected_log == []
            assert device.peak == 1

    async def test_a_cancelled_scan_releases_once(
        self, tmp_path: Path
    ) -> None:
        device = InterleaveDemo()
        app = _app_with(device, tmp_path)
        counting = CountingLock()
        app._exchange = cast("threading.Lock", counting)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_scan_device()
            for _ in range(100):
                if isinstance(app.screen, ScanScreen):
                    break
                await pilot.pause()
            assert isinstance(app.screen, ScanScreen)
            app.screen.action_cancel()
            await _settle(app, pilot)
            assert not counting.locked()
            assert counting.releases == 1
            said = _capture(app)
            app.action_read_names()
            await _settle(app, pilot)
            assert ("busy", True) not in said
            assert counting.releases == 2

    async def test_the_lock_survives_an_uncaught_select_error(
        self, tmp_path: Path
    ) -> None:
        device = ExplodingDemo()
        app = _app_with(device, tmp_path)
        # The error is not in _BRIDGE_ERRORS, so it reaches the worker's
        # finally and then surfaces (wrapped) when the app shuts down. The
        # claim must be free either way.
        with pytest.raises(WorkerFailed) as caught:
            async with app.run_test() as pilot:
                await pilot.pause()
                app.query_one("#slot-table").focus()
                await pilot.pause()
                app.action_select()
                for _ in range(200):
                    if not app._exchange.locked():
                        break
                    await pilot.pause()
                assert not app._exchange.locked()
                said = _capture(app)
                app.action_read_names()
                await _wait_for_live(app, pilot)
                assert ("busy", True) not in said
                assert app.catalog.live_name("P-RAM", 0) is not None
        assert "synthetic select failure" in str(caught.value)

    async def test_device_info_works_when_idle(self, tmp_path: Path) -> None:
        """`i` now claims the exchange too; an idle press still reports."""
        device = DemoDevice()
        app = _app_with(device, tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_device_info()
            for _ in range(200):
                if isinstance(app.screen, ReportScreen):
                    break
                await pilot.pause()
            assert isinstance(app.screen, ReportScreen)
            assert not app._exchange.locked()


class TestMidimapAppWriteGateAndStore:
    async def test_gate_locked_edit_sends_nothing(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            said: list[tuple[str, bool]] = []
            original_say = screen.say

            def captured_say(message: str, *, refused: bool = False) -> None:
                said.append((message, refused))
                original_say(message, refused=refused)

            screen.say = captured_say
            before = len(device.parameter_writes)
            screen.action_nudge_up()
            await pilot.pause()
            assert len(device.parameter_writes) == before
            assert any("write gate is locked" in msg for msg, _ in said)

            screen.action_toggle_write_gate()
            await pilot.pause()
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == before + 1

    async def test_backup_failure_announced_write_aborts_flag_stays_false(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[bool] = []

        def boom(*args: Any, **kwargs: Any) -> Any:
            calls.append(True)
            raise RuntimeError("backup boom")

        monkeypatch.setattr(bk, "save_midimap", boom)
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            screen.action_toggle_write_gate()
            before = len(device.parameter_writes)
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert calls == [True]
            assert len(device.parameter_writes) == before
            assert app._midimap_backed_up is False
            assert any("could not back up" in msg for msg, _ in said)

            stores_before = len(device.midimap_stores)
            app._store_midimap()
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before
            assert any("store refused" in msg for msg, _ in said)

    async def test_store_opens_the_midimap_picker_then_confirms(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_midimap()
            await pilot.pause()
            # a browser of the midimaps, by bank and name -- not a number
            assert isinstance(app.screen, MidimapPickerScreen)
            assert len(device.midimap_stores) == stores_before
            await pilot.press("tab")  # the slot pane
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            confirm = cast(Any, app.screen)
            assert "STORE to M" in confirm.prompt_text
            assert "erases" in confirm.prompt_text
            assert len(device.midimap_stores) == stores_before
            await pilot.press("escape")
            await pilot.pause()

    async def test_write_holds_exchange_lock(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        device.latency = 0.2
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            screen.action_toggle_write_gate()
            await pilot.pause()
            before = len(device.parameter_writes)
            screen.action_nudge_up()
            await pilot.pause(0)
            capture_list: list[tuple[str, bool]] = []
            original_notify = app.notify_status

            def capture(message: str, *, refused: bool = False) -> None:
                capture_list.append((message, refused))
                original_notify(message, refused=refused)

            app.notify_status = capture  # type: ignore[method-assign]
            screen.action_nudge_up()
            await pilot.pause()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == before + 1

    async def test_store_confirmed_runs_worker_and_records_one_send(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        words = [5] * 360
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_confirmed(2, words, True)
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before == 1
            assert device.midimap_stores[-1][0] == 2
            messages = [m for m, _ in said]
            assert any("stored to M02" in m for m in messages), messages
            assert any("survives a power cycle" in m for m in messages), (
                messages
            )
            assert any("read back 360/360 words" in m for m in messages), (
                messages
            )

    async def test_store_readback_disagreement_is_refused(
        self,
        app: "EmorphedApp",
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app._midimap_backed_up = True
        words = [5] * 360

        def changed(index: int, *, timeout: float | None = None) -> list[int]:
            out = list(words)
            out[0] = 999
            return out

        monkeypatch.setattr(device, "read_midimap", changed)
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_confirmed(2, words, True)
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before == 1
            messages = [m for m, _ in said]
            assert any("disagree" in m.lower() for m in messages), messages
            assert not any(
                "(read back 360/360 words agree)" in m for m in messages
            ), messages
            assert any(
                refused and "disagree" in msg.lower() for msg, refused in said
            ), said

    async def test_store_confirmed_false_sends_nothing(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        words = [5] * 360
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_confirmed(2, words, False)
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before

    async def test_store_confirmed_none_sends_nothing(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        words = [5] * 360
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_confirmed(2, words, None)
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before

    async def test_cancelling_the_midimap_picker_stores_nothing(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_midimap()
            await pilot.pause()
            assert isinstance(app.screen, MidimapPickerScreen)
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)
            assert len(device.midimap_stores) == stores_before

    async def test_store_locked_gate_refuses_before_picker(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_midimap()
            await pilot.pause()
            assert not isinstance(app.screen, MidimapPickerScreen)
            assert len(device.midimap_stores) == stores_before
            assert any("write gate is locked" in m for m, _ in said), said


class TestStartupSaysWhereTheNamesCameFrom:
    """The status line counted only the printed layer.

    With the sidecar full (names read off the unit survive a restart) the
    browser still said "no catalog" on every launch, and the scan offer came
    back every time, because both looked at the printed layer alone.
    """

    async def test_live_names_are_not_reported_as_no_catalog(self) -> None:
        catalog = cat.empty()
        catalog.set_live_name("P-RAM", 0, "Invented Name")
        app = EmorphedApp(DemoDevice(), catalog=catalog)
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
        messages = [message for message, _ in said]
        assert not any("no catalog" in message for message in messages), (
            messages
        )
        assert any("1 names read from the unit" in m for m in messages), (
            messages
        )

    async def test_the_offer_stays_away_when_live_names_exist(self) -> None:
        catalog = cat.empty()
        catalog.set_live_name("P-RAM", 0, "Invented Name")
        app = EmorphedApp(DemoDevice(), catalog=catalog, offer_scan=True)
        pushed: list[Any] = []
        original = app.push_screen

        def record(screen: Any, *rest: Any, **kwargs: Any) -> Any:
            pushed.append(type(screen).__name__)
            return original(screen, *rest, **kwargs)

        app.push_screen = record  # type: ignore[method-assign]
        async with app.run_test() as pilot:
            await pilot.pause()
            app._maybe_offer_scan()
            await pilot.pause()
        assert "ScanOfferScreen" not in pushed, pushed

    async def test_both_layers_are_counted(self) -> None:
        catalog = cat.Catalog([cat.Entry("P-ROM", 0, "Printed")])
        catalog.set_live_name("P-RAM", 0, "Invented Name")
        app = EmorphedApp(DemoDevice(), catalog=catalog)
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
        messages = [message for message, _ in said]
        assert any(
            "1 names from the catalog" in m and "1 read from the unit" in m
            for m in messages
        ), messages


class TestMidimapParamUndo:
    async def test_param_write_armed_then_z_restores_previous_value(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            said = _capture(app)
            writes_before = len(device.parameter_writes)
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before == 1
            param, written = device.parameter_writes[-1]
            assert written != 0
            # The demo seed's channel-1 Ch. Program is 0, so undo must put
            # the seed's value back rather than a bare zero.
            seeded_old = _seed_midimap()[param - mm.PARAM_BASE]

            writes_before2 = len(device.parameter_writes)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before2 == 1
            assert device.parameter_writes[-1][0] == param
            assert device.parameter_writes[-1][1] == seeded_old
            assert device.read_parameter(param) == seeded_old
            assert not any(refused for _, refused in said), said
            assert app._changes == []

            # a second undo writes nothing more and reports nothing to undo
            said2 = _capture(app)
            writes_before3 = len(device.parameter_writes)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == writes_before3
            assert any("nothing to undo" in m for m, _ in said2), said2

            # z then Z does not re-apply the nudged value
            await app.action_undo_all()
            await _settle(app, pilot)
            await pilot.pause()
            assert device.read_parameter(param) == seeded_old


class TestMidimapCurrentIndexAndScratch:
    async def test_current_midimap_none_then_number(
        self, device: DemoDevice
    ) -> None:
        assert device.current_midimap is None
        device.select_midimap(7)
        assert device.current_midimap == 7

    async def test_editor_open_assumed_when_none(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        assert device.current_midimap is None
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            messages = [m for m, _ in said]
            assert any("assumed" in m for m in messages), messages

    async def test_r_re_reads_scratch_not_stored_dump(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        device.write_parameter(2048, 7)
        device.write_parameter(2049, 42)
        device.parameter_reads.clear()
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            before_reads = len(device.parameter_reads)
            before_stores = len(device.midimap_stores)
            before_midimap_reads = len(device.midimap_reads)
            screen.action_re_read()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_reads) - before_reads == 360
            # Not a 0x46 stored dump: no new midimap read/store happened.
            assert len(device.midimap_stores) == before_stores
            assert len(device.midimap_reads) == before_midimap_reads
            assert getattr(screen, "_values", {}).get(0) == 7
            assert getattr(screen, "_values", {}).get(1) == 42
            said_status = None
            try:
                said_status = str(
                    screen.query_one(".status", Static).renderable
                )
            except Exception:
                said_status = None
            if said_status is not None:
                assert (
                    "re-read the scratch" in said_status
                    or "did not answer" in said_status
                )


class TestMidimapNameWrite:
    async def test_name_write_locked_gate_zero_writes(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            writes_before = len(device.parameter_writes)
            said = _capture(app)
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before == 0
            assert any("write gate is locked" in m for m, _ in said)

    async def test_name_write_armed_gate_twelve_writes_agreement(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            writes_before = len(device.parameter_writes)
            reads_before = len(device.parameter_reads)
            said = _capture(app)
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before == 12
            assert len(device.parameter_reads) - reads_before == 12
            messages = [m for m, _ in said]
            assert any("agree" in m for m in messages), messages
            assert screen._values.get(0) == ord("H")
            assert screen._values.get(1) == ord("i")

    async def test_name_write_armed_write_then_z_restores_same_gate(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            # undo restores the previous name, through the same gate
            writes_before2 = len(device.parameter_writes)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before2 == 12

    async def test_name_write_undo_refused_when_locked(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            app._gate.toggle()  # lock again
            writes_before = len(device.parameter_writes)
            said = _capture(app)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before == 0
            assert any("write gate is locked" in m for m, _ in said)

    async def test_name_write_invalid_char_refused_32_127(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm, so only the range check refuses
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            writes_before = len(device.parameter_writes)
            said = _capture(app)
            app._apply_midimap_name(chr(1))
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - writes_before == 0
            assert any("32-127" in m for m, _ in said)

    async def test_name_write_readback_disagreement_records_nothing(
        self,
        app: "EmorphedApp",
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            words_before = list(app._current_midimap_words[:12])
            original_read = device.read_parameter
            calls = {"n": 0}

            def fake(param_id: int) -> int:
                calls["n"] += 1
                if calls["n"] == 1:
                    return 9999
                return cast(int, original_read(param_id))

            monkeypatch.setattr(device, "read_parameter", fake)
            said = _capture(app)
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            messages = [m for m, _ in said]
            assert any("disagreed" in m.lower() for m in messages), messages
            assert app._changes == []
            assert app._current_midimap_words[:12] == words_before


class TestTheBrowserRemembersWhereItWas:
    """The window opens where it was left: bank, slot cursor, and both
    cycling views (`v`, emorphed's spelling of the family's `favourites
    view` key, and `k`), through the one `_save_ui_state` helper, with
    :data:`config.UNSET` meaning "leave this key alone"."""

    def _app(self, config_path: str | None, **kwargs: Any) -> EmorphedApp:
        return EmorphedApp(
            DemoDevice(),
            catalog=cat.empty(),
            config_path=config_path,
            **kwargs,
        )

    async def test_bank_slot_and_both_cycles_come_back(
        self, tmp_path: Path
    ) -> None:
        path = str(tmp_path / "config.toml")
        store = fav.Favorites(str(tmp_path / "f.db"))
        store.add("H-RAM", 3, name="Invented")
        try:
            first = self._app(path, favorites=store)
            async with first.run_test() as pilot:
                await pilot.pause()
                await pilot.press("k")  # hyperpreset
                await pilot.press("v")  # bank favourites
                await pilot.pause()
                first.query_one("#bank-table").focus()
                await pilot.press("down")
                await pilot.pause()
                await pilot.press("down")  # P-CARD
                await pilot.pause()
            second = self._app(path, favorites=store)
            async with second.run_test() as pilot:
                await pilot.pause()
                assert second.kind_view == banks.Kind.HYPERPRESET
                assert second.view_mode == VIEW_BANK_FAVOURITES
                assert second._current_bank == banks.region_ids()[2]
                bank_table = second.query_one("#bank-table", DataTable)
                assert bank_table.cursor_row == 2
                assert bank_table.has_focus
        finally:
            store.close()

    async def test_a_saved_slot_row_and_pane_come_back(
        self, tmp_path: Path
    ) -> None:
        path = str(tmp_path / "config.toml")
        first = self._app(path)
        async with first.run_test() as pilot:
            await pilot.pause()
            slot_table = first.query_one("#slot-table", DataTable)
            slot_table.focus()
            await pilot.pause()
            for _ in range(6):
                await pilot.press("down")
            await pilot.pause()
            assert slot_table.cursor_row == 6
        second = self._app(path)
        async with second.run_test() as pilot:
            await pilot.pause()
            slot_table = second.query_one("#slot-table", DataTable)
            assert slot_table.cursor_row == 6
            assert slot_table.has_focus

    async def test_a_saved_slot_row_is_clamped_to_the_list(
        self, tmp_path: Path
    ) -> None:
        path = str(tmp_path / "config.toml")
        config.save_ui_state("slot_cursor", 400, path)
        app = self._app(path)
        async with app.run_test() as pilot:
            await pilot.pause()
            slot_table = app.query_one("#slot-table", DataTable)
            # P-RAM holds 128 slots; 400 clamps to the last row.
            assert slot_table.cursor_row == slot_table.row_count - 1
            assert slot_table.has_focus

    async def test_garbage_stored_values_leave_the_defaults(
        self, tmp_path: Path
    ) -> None:
        path = str(tmp_path / "config.toml")
        config.save_ui_state("bank_index", 999, path)
        config.save_ui_state("view_mode", "nope", path)
        config.save_ui_state("kind_view", "nope", path)
        app = self._app(path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.view_mode == VIEW_ALL
            assert app.kind_view == banks.Kind.PRESET
            assert app._current_bank == banks.region_ids()[0]
            assert app.query_one("#bank-table", DataTable).cursor_row == 0
            assert app.query_one("#bank-table", DataTable).has_focus

    async def test_no_config_path_runs_and_writes_nothing(
        self, tmp_path: Path
    ) -> None:
        store_dir = tmp_path.parent / "elsewhere"
        store_dir.mkdir()
        store = fav.Favorites(str(store_dir / "f.db"))
        store.add("H-RAM", 3, name="Invented")
        try:
            app = self._app(None, favorites=store)
            async with app.run_test() as pilot:
                await pilot.pause()
                app.query_one("#bank-table").focus()
                await pilot.press("down")
                await pilot.pause()
                app.query_one("#slot-table").focus()
                await pilot.pause()
                await pilot.press("down")
                await pilot.press("v")
                await pilot.pause()
                await pilot.press("k")
                for _ in range(4):
                    await pilot.pause()
                assert app.view_mode == VIEW_BANK_FAVOURITES
                assert app.kind_view == banks.Kind.HYPERPRESET
        finally:
            store.close()
        assert list(tmp_path.iterdir()) == [], "a test wrote into the checkout"

    async def test_the_rating_filter_keeps_its_keys(
        self, tmp_path: Path
    ) -> None:
        """Saving the browser state forwards only what it is given:
        :data:`config.UNSET` on the four browser keys leaves the rating
        filter's two keys in the file untouched."""
        path = str(tmp_path / "config.toml")
        config.save_ui_state("rating_stars", 2, path)
        config.save_ui_state("rating_at_least", True, path)
        store = fav.Favorites(str(tmp_path / "f.db"))
        try:
            first = self._app(path, favorites=store)
            assert first.rating_filter is not None
            assert first.rating_filter.stars == 2
            async with first.run_test() as pilot:
                await pilot.pause()
                first.query_one("#bank-table").focus()
                await pilot.press("down")
                await pilot.press("v")
                await pilot.press("k")
                for _ in range(4):
                    await pilot.pause()
            second = self._app(path, favorites=store)
            async with second.run_test():
                await asyncio.sleep(0)
                assert second.rating_filter is not None
                assert second.rating_filter.stars == 2
                assert second.rating_filter.at_least
        finally:
            store.close()
        assert config.load_ui_int("rating_stars", path) == 2
        assert config.load_ui_bool("rating_at_least", path) is True


class TestGroupPUndoAndReadback:
    async def test_undo_two_nudges_one_lands_one_pushed_back(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            await pilot.pause()
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=3, column=2
            )
            await pilot.pause()
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(app._changes) == 2

            said = _capture(app)
            writes_before = len(device.parameter_writes)
            await app.action_undo_all()
            await pilot.pause()
            assert len(app._changes) == 1
            assert any("could not be applied" in m for m, _ in said), said
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == writes_before + 1

            # a later undo applies the remaining one
            said2 = _capture(app)
            writes_before2 = len(device.parameter_writes)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == writes_before2 + 1
            assert app._changes == []
            assert not any("could not be applied" in m for m, _ in said2), (
                said2
            )

    async def test_undo_under_locked_gate_survives(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            await pilot.pause()
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(app._changes) == 1
            app._gate.toggle()  # lock
            said = _capture(app)
            writes_before = len(device.parameter_writes)
            await app.action_undo()
            await pilot.pause()
            assert len(device.parameter_writes) == writes_before
            assert any("write gate is locked" in m for m, _ in said), said
            assert len(app._changes) == 1

    async def test_silent_readback_not_logged(
        self,
        app: "EmorphedApp",
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app._gate.toggle()  # arm
        monkeypatch.setattr(device, "read_parameter", lambda _p: None)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_toggle_all_channels()
            await pilot.pause()
            screen.query_one("#midimap-table", DataTable).move_cursor(
                row=2, column=2
            )
            await pilot.pause()
            said = _capture(app)
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert app._changes == []
            assert any("stayed silent" in m for m, _ in said), said


class TestChannelPreset:
    """A channel's preset is the bank word and the program word together."""

    async def test_a_pair_write_lands_bank_then_program(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            before = len(device.parameter_writes)
            assert app._apply_channel_preset(1, 2, 5) is True
            await _settle(app, pilot)
            await pilot.pause()
            assert device.parameter_writes[before:] == [
                (mm.PARAM_BASE + mm.channel_bank_offset(1), 2),
                (mm.PARAM_BASE + mm.channel_program_offset(1), 5),
            ]
            assert len(app._changes) == 1

    async def test_a_locked_gate_refuses_the_pair(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            before = len(device.parameter_writes)
            said = _capture(app)
            assert app._apply_channel_preset(1, 2, 5) is False
            await pilot.pause()
            assert len(device.parameter_writes) == before
            assert any(refused for _, refused in said), said

    async def test_a_disagreed_pair_is_not_logged(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app._gate.toggle()  # arm
        program_param = mm.PARAM_BASE + mm.channel_program_offset(1)
        original = device.read_parameter

        def fake(param: int) -> int | None:
            if param == program_param:
                return 99  # the program read-back disagrees
            return original(param)

        monkeypatch.setattr(device, "read_parameter", fake)
        async with app.run_test() as pilot:
            await pilot.pause()
            said = _capture(app)
            assert app._apply_channel_preset(1, 2, 5) is True
            await _settle(app, pilot)
            await pilot.pause()
            assert app._changes == []
            assert any("disagreed" in m for m, _ in said), said

    async def test_one_undo_restores_both_words(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app._apply_channel_preset(1, 2, 5)
            await _settle(app, pilot)
            await pilot.pause()
            before = len(device.parameter_writes)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert device.parameter_writes[before:] == [
                (mm.PARAM_BASE + mm.channel_bank_offset(1), 0),
                (mm.PARAM_BASE + mm.channel_program_offset(1), 0),
            ]
            assert app._changes == []

    async def test_plus_on_a_channel_summary_writes_the_pair(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            table = screen.query_one("#midimap-table", DataTable)
            table.move_cursor(row=screen._ordered.index("ch1"), column=0)
            await pilot.pause()
            before = len(device.parameter_writes)
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) - before == 2
            # the async write must not throw the cursor to the top-left cell
            assert screen._current_row() == "ch1"


class TestRefusalsAreVisible:
    """A refusal is a red bar, not the same grey as a success (rxved)."""

    async def test_a_refusal_marks_the_status_widget(
        self, app: EmorphedApp
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            status = app.query_one("#status", Static)
            app.notify_status("the write gate is locked", refused=True)
            await pilot.pause()
            assert status.has_class("refused")
            app.notify_status("all good")
            await pilot.pause()
            assert not status.has_class("refused")


class TestTheFooterFitsItsText:
    """The footer is a wrapped legend, not a fixed band.

    The library re-wraps the hints but never asks for a layout, so the first
    render -- before the widget has a width -- lays the whole legend out at
    the minimum width and leaves the footer that tall until the terminal is
    resized. The view then wasted half the screen on a few keys.

    Since vinsynlib 0.4.4 that first block is capped at ``MAX_LINES``, which
    bounds the damage but does not make it the right height: at a settled
    hundred-column width the legend needs four lines, at a hundred and
    twenty three, at eighty five, and the footer keeps whatever the first
    render gave it.
    So these tests assert the settled height *is* the wrapped height, not
    merely that it is small -- the cap alone would satisfy "small".
    """

    @staticmethod
    def _settled_lines(width: int) -> int:
        """How many lines the legend needs at a widget ``width``.

        ``width`` is the widget's own, so the wrap here subtracts the same
        two padding columns the widget does.
        """
        lines = wrap_blocks(
            KEY_HINTS, max(width - 2, 20), LEGEND_SEPARATOR
        ).split("\n")
        return min(len(lines), KeyHints.MAX_LINES)

    async def _wait_footer_height(
        self, pilot: Pilot[None], hints: KeyHints, ok: Callable[[int], bool]
    ) -> None:
        """Wait until the footer has settled, not just one frame.

        The mount-time re-render is timer-driven, so a single pause is a
        race on a slow runner -- and on some platforms the only render.
        """
        start = time.monotonic()
        while True:
            await pilot.pause(0.1)
            if ok(hints.size.height):
                return
            if time.monotonic() - start >= 5.0:
                raise AssertionError(
                    f"footer height stuck at {hints.size.height}"
                )

    async def test_the_footer_is_as_tall_as_its_text(self) -> None:
        app = EmorphedApp(DemoDevice())
        async with app.run_test(size=(120, 40)) as pilot:
            hints = app.query_one(KeyHints)
            await pilot.pause()
            wanted = self._settled_lines(hints.size.width)
            # The premise: at this width the legend needs fewer lines than
            # the cap, so a footer left at the mount-time block -- four
            # lines now, a dozen before 0.4.4 -- fails here rather than
            # passing on "small enough".
            assert wanted < KeyHints.MAX_LINES
            await self._wait_footer_height(
                pilot, hints, lambda height: height == wanted
            )

    async def test_the_footer_reflows_when_the_terminal_changes(self) -> None:
        app = EmorphedApp(DemoDevice())
        async with app.run_test(size=(160, 40)) as pilot:
            hints = app.query_one(KeyHints)
            await pilot.pause()
            wide_wanted = self._settled_lines(hints.size.width)
            assert wide_wanted < KeyHints.MAX_LINES
            await self._wait_footer_height(
                pilot, hints, lambda height: height == wide_wanted
            )
            wide = hints.size.height
            await pilot.resize_terminal(70, 40)
            await self._wait_footer_height(
                pilot,
                hints,
                lambda height: height == self._settled_lines(hints.size.width),
            )
            narrow = hints.size.height
        assert narrow > wide
        # Narrow is where the cap bites: the wrap needs more than four, so
        # the settled height is exactly the cap.
        assert narrow == KeyHints.MAX_LINES


class TestTheLegendCap:
    """The family caps the legend; emorphed chooses five lines.

    The default of two is right for the canonical list, but emorphed's is
    longer: with `s send file`, `N init slot` and `ctrl+n init bank` it
    needs four lines at a hundred columns and five at eighty, and a lower
    cap would hide `z` undo, `w` write gate, `q` quit and `?` help -- the
    last two being the key that lists the rest and the key that leaves.
    """

    @staticmethod
    async def _wait_for_legend(
        pilot: Pilot[None], hints: KeyHints, ok: Callable[[str], bool]
    ) -> str:
        """The legend text, once it has settled.

        The mount-time re-render is timer-driven, so one pause is a race on
        a slow runner; this waits for the content itself, not a frame count.
        """
        start = time.monotonic()
        while True:
            await pilot.pause(0.1)
            shown = str(hints.content)
            if ok(shown):
                return shown
            if time.monotonic() - start >= 5.0:
                raise AssertionError(f"legend stuck at {shown!r}")

    def test_the_cap_is_five_lines(self) -> None:
        assert KeyHints.MAX_LINES == 5

    async def test_a_hundred_columns_shows_the_whole_legend(self) -> None:
        app = EmorphedApp(DemoDevice())
        expected = wrap_blocks(KEY_HINTS, 98, LEGEND_SEPARATOR)
        async with app.run_test(size=(102, 40)) as pilot:
            hints = app.query_one(KeyHints)
            await pilot.pause()
            # 102 columns, less the two the widget's own padding takes.
            assert hints.size.width == 100
            shown = await self._wait_for_legend(
                pilot, hints, lambda text: text == expected
            )
            assert len(shown.split("\n")) == len(expected.split("\n"))
            assert len(shown.split("\n")) <= KeyHints.MAX_LINES
            assert KeyHints.MORE not in shown
            for block in KEY_HINTS:
                assert block in shown

    async def test_a_narrow_terminal_points_at_the_rest(self) -> None:
        app = EmorphedApp(DemoDevice())
        async with app.run_test(size=(60, 40)) as pilot:
            hints = app.query_one(KeyHints)
            shown = await self._wait_for_legend(
                pilot, hints, lambda text: KeyHints.MORE in text
            )
            lines = shown.split("\n")
            assert len(lines) == KeyHints.MAX_LINES
            assert lines[-1].endswith(KeyHints.MORE)
            # The cut lands on a hint boundary: what follows the last
            # separator is a whole hint, not the front of the next one.
            # 0.6.0 packs whole hints beside the pointer and, when none
            # fit, renders the pointer on its own -- that empty body is
            # still a boundary, so it is allowed here.
            body = lines[-1][: -len(KeyHints.MORE)].rstrip()
            if body:
                last = body.rsplit(LEGEND_SEPARATOR, 1)[-1].strip()
                assert last in KEY_HINTS


class TestTheStorePersists:
    """A scratch edit is lost on a power cycle until it is stored (``s``)."""

    async def test_a_rename_backs_up_so_the_store_is_allowed(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            assert app._midimap_backed_up is False
            app._apply_midimap_name("Hello World")
            await _settle(app, pilot)
            await pilot.pause()
            # a rename must take the backup too, or the store is refused
            assert app._midimap_backed_up is True

    async def test_closing_with_unstored_edits_warns(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            table = screen.query_one("#midimap-table", DataTable)
            table.move_cursor(row=screen._ordered.index("ch1"), column=0)
            screen.action_nudge_up()
            await _settle(app, pilot)
            await pilot.pause()
            assert app._midimap_unstored is True
            screen.action_close()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)

    async def test_del_resets_the_midimap_to_the_default(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            index = app._current_midimap_index
            assert index is not None
            stores_before = len(device.midimap_stores)
            app._reset_midimap_to_default()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            await _settle(app, pilot)
            await pilot.pause()
            # exactly one store, over the open location (the captured default)
            assert len(device.midimap_stores) - stores_before == 1
            assert device.midimap_stores[-1][0] == index
            assert device.midimap_stores[-1][1] == list(mm.DEFAULT_WORDS)

    async def test_browser_del_on_a_midimap_row_resets_to_default(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            # switch the browser to the midimap kind
            app.action_cycle_kind()
            app.action_cycle_kind()
            await pilot.pause()
            table = app.query_one("#slot-table", DataTable)
            table.move_cursor(row=2, column=0)
            await pilot.pause()
            entry = app._cursor_entry()
            assert entry is not None
            assert entry.kind == banks.Kind.MIDIMAP
            row_index = entry.index
            stores_before = len(device.midimap_stores)
            await pilot.press("delete")
            await _settle(app, pilot)
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            await _settle(app, pilot)
            await pilot.pause()
            # exactly one store, over that row's location
            assert len(device.midimap_stores) - stores_before == 1
            assert device.midimap_stores[-1][0] == row_index
            assert device.midimap_stores[-1][1] == list(mm.DEFAULT_WORDS)
            # the default comes from the constant, not from M00
            if row_index != 0:
                assert 0 not in device.midimap_reads

    async def test_browser_del_on_a_preset_row_refuses(
        self,
        app: EmorphedApp,
        device: DemoDevice,
    ) -> None:
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            await pilot.press("delete")
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before
            assert not isinstance(app.screen, ConfirmScreen)
            assert any(
                msg == "only a midimap can be reset to its default" and refused
                for msg, refused in said
            )

    async def test_del_locked_gate_refuses_in_editor(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._reset_midimap_to_default()
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before
            assert not isinstance(app.screen, ConfirmScreen)
            assert any("write gate is locked" in m for m, _ in said), said

    async def test_browser_del_locked_gate_refuses(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_cycle_kind()
            app.action_cycle_kind()
            await pilot.pause()
            table = app.query_one("#slot-table", DataTable)
            table.move_cursor(row=2, column=0)
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            await pilot.press("delete")
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before
            assert not isinstance(app.screen, ConfirmScreen)
            assert any("write gate is locked" in m for m, _ in said), said

    async def test_closing_the_editor_reloads_the_browser(
        self, app: EmorphedApp, device: DemoDevice
    ) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            # the browser is looking at the RAM midimaps
            app.action_cycle_kind()
            app.action_cycle_kind()
            await pilot.pause()
            assert app._current_bank == "M-RAM"
            app._gate.toggle()  # arm the write gate
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            app._apply_midimap_name("Reset Map 01")
            await _settle(app, pilot)
            await pilot.pause()
            screen = cast(Any, app.screen)
            screen.action_close()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)  # unstored warning
            await pilot.press("y")
            await pilot.pause()
            # the browser reloaded: the renamed midimap shows its new name
            slots = app.query_one("#slot-table", DataTable)
            names = [
                str(slots.get_row_at(i)[2]) for i in range(slots.row_count)
            ]
            assert any("Reset Map 01" in name for name in names), names


class TestMidimapStoreUndo:
    async def test_store_then_z_restores_previous_map(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        app._gate.toggle()  # arm the write gate
        words = [5] * 360
        old = list(device.read_midimap(2))
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_confirmed(2, words, True)
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before == 1

            stores_before2 = len(device.midimap_stores)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before2 == 1
            assert device.midimap_stores[-1][0] == 2
            assert device.midimap_stores[-1][1] == old
            assert app._changes == []

            # a second undo does nothing
            stores_before3 = len(device.midimap_stores)
            said = _capture(app)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before3
            assert any("nothing to undo" in m for m, _ in said), said

    async def test_reset_then_z_restores_previous_map(
        self,
        app: "EmorphedApp",
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        app._gate.toggle()  # arm the write gate
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            index = app._current_midimap_index
            assert index is not None
            old = list(device.read_midimap(index))
            stores_before = len(device.midimap_stores)
            app._reset_midimap_to_default()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before == 1

            stores_before2 = len(device.midimap_stores)
            await app.action_undo()
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before2 == 1
            assert device.midimap_stores[-1][0] == index
            assert device.midimap_stores[-1][1] == old
            assert app._changes == []

    async def test_store_readback_disagreement_not_pushed(
        self,
        app: "EmorphedApp",
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app._midimap_backed_up = True
        words = [5] * 360

        def changed(index: int, *, timeout: float | None = None) -> list[int]:
            out = list(words)
            out[0] = 999
            return out

        monkeypatch.setattr(device, "read_midimap", changed)
        async with app.run_test() as pilot:
            await pilot.pause()
            app._store_confirmed(2, words, True)
            await _settle(app, pilot)
            await pilot.pause()
            assert app._changes == []

    async def test_midimap_undo_locked_gate_survives(
        self, app: "EmorphedApp", device: DemoDevice
    ) -> None:
        app._midimap_backed_up = True
        app._gate.toggle()  # arm
        words = [5] * 360
        async with app.run_test() as pilot:
            await pilot.pause()
            stores_before = len(device.midimap_stores)
            app._store_confirmed(2, words, True)
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.midimap_stores) - stores_before == 1
            assert len(app._changes) == 1
            app._gate.toggle()  # lock
            said = _capture(app)
            stores_before2 = len(device.midimap_stores)
            await app.action_undo()
            await pilot.pause()
            assert len(device.midimap_stores) == stores_before2
            assert any("write gate is locked" in m for m, _ in said), said
            assert len(app._changes) == 1


class _GatedNamesDemo(DemoDevice):
    """A demo whose name lists wait until the test lets them answer."""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def names(
        self, kind: str = banks.Kind.PRESET, *, timeout: float | None = None
    ) -> list[str]:
        self.calls.append(kind)
        self.started.set()
        self.release.wait(5)
        return super().names(kind, timeout=timeout)


class TestStartupCatalogVerification:
    """The catalog is a cache: it paints the window, then is re-read."""

    async def test_a_non_empty_catalog_is_verified_in_the_background(
        self,
    ) -> None:
        device = DemoDevice()
        catalog = cat.Catalog([cat.Entry("P-ROM", 0, "Printed")])
        app = EmorphedApp(
            device, catalog=catalog, verify_catalog_at_startup=True
        )
        async with app.run_test() as pilot:
            await pilot.pause(0.6)
            await _settle(app, pilot)
            await pilot.pause()
        assert app.catalog.live_count > 0

    async def test_verification_is_off_unless_asked(self) -> None:
        device = DemoDevice()
        catalog = cat.Catalog([cat.Entry("P-ROM", 0, "Printed")])
        app = EmorphedApp(device, catalog=catalog)
        async with app.run_test() as pilot:
            await pilot.pause(0.6)
            await _settle(app, pilot)
            await pilot.pause()
        assert app.catalog.live_count == 0

    async def test_the_demo_is_never_verified(self) -> None:
        device = DemoDevice()
        catalog = cat.Catalog([cat.Entry("P-ROM", 0, "Printed")])
        app = EmorphedApp(
            device,
            catalog=catalog,
            demo=True,
            verify_catalog_at_startup=True,
        )
        async with app.run_test() as pilot:
            await pilot.pause(0.6)
            await _settle(app, pilot)
            await pilot.pause()
        assert app.catalog.live_count == 0

    async def test_the_check_shows_progress_and_stops_when_cancelled(
        self,
    ) -> None:
        device = _GatedNamesDemo()
        catalog = cat.Catalog([cat.Entry("P-ROM", 0, "Printed")])
        app = EmorphedApp(
            device, catalog=catalog, verify_catalog_at_startup=True
        )
        async with app.run_test() as pilot:
            await asyncio.sleep(0.6)
            await pilot.pause()
            assert isinstance(app.screen, StartupProgressScreen)
            await pilot.press("escape")
            device.release.set()
            await _settle(app, pilot)
            await pilot.pause()
            assert not isinstance(app.screen, StartupProgressScreen)
            status = app.query_one("#status", Static)
            assert "name check stopped" in str(status.render())
        assert device.calls == [banks.Kind.PRESET]


class TestShutdownWaitsForWorkers:
    async def test_waits_for_active_worker_to_finish(
        self, tmp_path: Path
    ) -> None:
        device = InterleaveDemo(delay=0.3)
        app = _app_with(device, tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_read_names()
            await pilot.pause()
            assert app._active_workers
            t0 = time.monotonic()
            ok = app._wait_for_active_workers(5.0)
            elapsed = time.monotonic() - t0
            assert ok is True
            assert elapsed >= 0.2
            assert not app._active_workers

    async def test_force_closes_after_timeout(self, app: EmorphedApp) -> None:
        app._active_workers.add(999999)
        t0 = time.monotonic()
        ok = app._wait_for_active_workers(0.1)
        elapsed = time.monotonic() - t0
        assert ok is False
        assert elapsed >= 0.09
        app._active_workers.discard(999999)


class TestBackupFenceChannelAndName:
    async def test_channel_preset_backup_failure_aborts(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("backup boom")

        monkeypatch.setattr(bk, "save_midimap", boom)
        app._gate.toggle()
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            before = len(device.parameter_writes)
            app._apply_channel_preset(1, 2, 5)
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == before
            assert app._midimap_backed_up is False
            assert any("could not back up" in m for m, _ in said)

    async def test_name_backup_failure_aborts(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("backup boom")

        monkeypatch.setattr(bk, "save_midimap", boom)
        app._gate.toggle()
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            before = len(device.parameter_writes)
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == before
            assert app._midimap_backed_up is False
            assert any("could not back up" in m for m, _ in said)


class TestBackupFenceT10:
    """Failed backup must block every write path and never crash."""

    async def test_parameter_write_blocked_on_backup_failure(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("backup boom")

        monkeypatch.setattr(bk, "save_midimap", boom)
        app._gate.toggle()
        said = _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            before = len(device.parameter_writes)
            app._apply_parameter(14, 10)
            await _settle(app, pilot)
            await pilot.pause()
            assert len(device.parameter_writes) == before
            assert app._midimap_backed_up is False
            assert any("could not back up" in m for m, _ in said)

    async def test_backup_failure_does_not_crash(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("backup boom")

        monkeypatch.setattr(bk, "save_midimap", boom)
        app._gate.toggle()
        _capture(app)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.action_midimap_edit()
            await _settle(app, pilot)
            await pilot.pause()
            app._apply_parameter(14, 10)
            await _settle(app, pilot)
            await pilot.pause()
            app._apply_channel_preset(1, 2, 5)
            await _settle(app, pilot)
            await pilot.pause()
            app._apply_midimap_name("Hi there")
            await _settle(app, pilot)
            await pilot.pause()
            assert app._midimap_backed_up is False


async def test_a_send_refreshes_the_browser_name_without_r(
    app: EmorphedApp,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A verified write shows its name at once; undo puts the old one back."""
    monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
    source = tmp_path / "in.syx"
    source.write_bytes(fx.frame_for(banks.Kind.PRESET, 3, name="Cobalt"))
    app._gate.toggle()
    async with app.run_test() as pilot:
        await pilot.pause()
        app._fill("P-RAM")
        await pilot.pause()
        table = app.query_one("#slot-table", DataTable)
        assert "Cobalt" not in str(table.get_row_at(3)[2])
        app._send_file_picked(str(source))
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")
        status = app.query_one("#status", Static)
        for _ in range(400):
            await pilot.pause()
            if "wrote 1 preset(s)" in str(status.render()):
                break
        assert "wrote 1 preset(s)" in str(status.render())
        assert "Cobalt" in str(table.get_row_at(3)[2])
        await pilot.press("z")
        for _ in range(400):
            await pilot.pause()
            if "undid 1 preset" in str(status.render()):
                break
        assert "undid 1 preset" in str(status.render())
        assert "Cobalt" not in str(table.get_row_at(3)[2])


class TestInitFromDefault:
    """`N` and ctrl+n copy the unit's own default preset to P-RAM."""

    def _cursor_row(self, app: EmorphedApp, number: int) -> int:
        return next(
            index
            for index, entry in enumerate(app._current)
            if entry.bank_id == "P-RAM" and entry.number == number
        )

    async def test_init_slot_copies_the_rom_default_and_is_undoable(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        default_words = device.read_preset(255)
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("P-RAM")
            table = app.query_one("#slot-table", DataTable)
            table.move_cursor(row=self._cursor_row(app, 5))
            await pilot.pause()
            app.action_init_slot()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "wrote 1 preset(s)" in str(status.render()):
                    break
            assert "wrote 1 preset(s)" in str(status.render())
            assert device.read_preset(5) == default_words
            assert device.read_preset(255) == default_words
            assert any(isinstance(c, PresetChange) for c in app._changes)

    async def test_init_refuses_a_locked_gate(self, app: EmorphedApp) -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("P-RAM")
            app.query_one("#slot-table", DataTable).move_cursor(
                row=self._cursor_row(app, 0)
            )
            await pilot.pause()
            app.action_init_slot()
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)
            status = app.query_one("#status", Static)
            assert "init refused" in str(status.render())

    async def test_init_bank_refuses_a_non_p_ram_bank(
        self, app: EmorphedApp
    ) -> None:
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("H-RAM")
            await pilot.pause()
            app.action_init_bank()
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)
            status = app.query_one("#status", Static)
            assert "init bank refused" in str(status.render())

    async def test_init_bank_writes_every_p_ram_slot(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        default_words = device.read_preset(255)
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._fill("P-RAM")
            await pilot.pause()
            app.action_init_bank()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(2000):
                await pilot.pause()
                if "wrote 128 preset(s)" in str(status.render()):
                    break
            assert "wrote 128 preset(s)" in str(status.render())
            assert device.read_preset(0) == default_words
            assert device.read_preset(127) == default_words


class TestDeviceBackup:
    async def test_B_saves_the_checked_regions_as_a_restoreable_bundle(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("emu.capture.PRESET_GAP", 0.0)
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        app = EmorphedApp(DemoDevice(card=True), demo=True)
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause()
            app.action_device_backup()
            await pilot.pause()
            assert isinstance(app.screen, DeviceBackupScreen)
            for region in ("H-RAM", "P-CARD", "H-CARD", "M-CARD"):
                checkbox = app.screen.query_one(
                    f"#device-backup-{region}", Checkbox
                )
                checkbox.value = False
            await pilot.press("enter")
            status = app.query_one("#status", Static)
            for _ in range(600):
                await pilot.pause()
                if "device backup saved" in str(status.render()):
                    break
            assert "device backup saved 144 record(s)" in str(status.render())
        paths = list(tmp_path.glob("*.json"))
        assert [path.name for path in paths] == ["device-backup.json"]
        restored = bk.device_restore_plan(str(paths[0]))
        assert len(restored) == 144
        assert {item.region for item in restored} == {"P-RAM", "M-RAM"}


class TestRestoreFromBackup:
    """`s` also restores emorphed's own backup envelopes."""

    def _midimap_words(self, name: str) -> list[int]:
        words = list(messages.encode_name(name))
        words.extend((i * 17 + 3) & 0x3FFF for i in range(360 - len(words)))
        return words

    async def test_s_restores_a_midimap_backup(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        words = self._midimap_words("Restored Map")
        record = bk.save_midimap(
            words,
            device_id=device.device_id,
            slot=5,
            directory=str(tmp_path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(tmp_path / record.id))
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "restored M05" in str(status.render()):
                    break
            assert "restored M05" in str(status.render())
            assert device.read_midimap(5) == words
            # The restore point taken before the write is a second file.
            assert len(list(tmp_path.glob("midimap_*.json"))) >= 2
            assert any(isinstance(c, MidimapChange) for c in app._changes)

    async def test_s_restores_a_preset_backup(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.PRESET, "Restored Preset")
        words = messages.from_words(body)
        record = bk.save_preset(
            words,
            device_id=device.device_id,
            slot=3,
            directory=str(tmp_path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(tmp_path / record.id))
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "wrote 1 preset(s)" in str(status.render()):
                    break
            assert "wrote 1 preset(s)" in str(status.render())
            assert device.read_preset(3) == words

    async def test_s_restores_one_preset_from_a_device_bundle(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.PRESET, "Bundled Preset")
        path = tmp_path / "device.json"
        bk.save_device(
            (bk.DeviceBackupItem("P-RAM", 4, banks.Kind.PRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "wrote 1 preset(s)" in str(status.render()):
                    break
            assert "wrote 1 preset(s)" in str(status.render())
            assert device.read_preset(4) == messages.from_words(body)

    async def test_s_restores_multiple_presets_from_a_device_bundle(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        first = fx.body_for(banks.Kind.PRESET, "First bundled preset")
        second = fx.body_for(banks.Kind.PRESET, "Second bundled preset")
        path = tmp_path / "device-many.json"
        bk.save_device(
            (
                bk.DeviceBackupItem("P-RAM", 4, banks.Kind.PRESET, first),
                bk.DeviceBackupItem("P-RAM", 5, banks.Kind.PRESET, second),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "wrote 2 preset(s)" in str(status.render()):
                    break
            assert "wrote 2 preset(s)" in str(status.render())
            assert device.read_preset(4) == messages.from_words(first)
            assert device.read_preset(5) == messages.from_words(second)

    def _save_midimap_bundle(
        self,
        tmp_path: Path,
        device: DemoDevice,
        region: str,
        number: int,
        words: list[int],
    ) -> Path:
        path = tmp_path / f"device-{region}-{number:03d}.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    region,
                    number,
                    banks.Kind.MIDIMAP,
                    messages.to_words(words),
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        return path

    async def _open_single_midimap_confirmation(
        self, pilot: Pilot[None], app: EmorphedApp, path: Path
    ) -> str:
        """Pick one slot in a device bundle; return the confirm prompt."""
        await pilot.pause()
        app._send_file_picked(str(path))
        await pilot.pause()
        assert isinstance(app.screen, MultiSelectScreen)
        await pilot.press("i")
        await pilot.pause()
        assert isinstance(app.screen, MultiSelectScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        return str(cast(Any, app.screen).prompt_text)

    async def test_s_single_midimap_confirms_before_writing(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        words = self._midimap_words("Single Map")
        path = self._save_midimap_bundle(tmp_path, device, "M-RAM", 4, words)
        app._gate.toggle()
        async with app.run_test() as pilot:
            reads_before = list(device.midimap_reads)
            stores_before = list(device.midimap_stores)
            prompt = await self._open_single_midimap_confirmation(
                pilot, app, path
            )
            assert "Restore midimap M04" in prompt
            assert "Single Map" in prompt
            assert "erases" in prompt
            # Nothing is read from or written to the unit before confirming.
            assert device.midimap_reads == reads_before
            assert device.midimap_stores == stores_before
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "restored M04" in str(status.render()):
                    break
            assert "restored M04" in str(status.render())
            assert device.midimap_stores == [*stores_before, (4, words)]
            new_reads = device.midimap_reads[len(reads_before) :]
            assert new_reads and set(new_reads) == {4}
            assert list(tmp_path.glob("midimap_*.json"))
            assert any(isinstance(c, MidimapChange) for c in app._changes)
            assert device.read_midimap(4) == words

    async def test_s_single_card_midimap_restores_to_matching_ram(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        words = self._midimap_words("Card Map")
        path = self._save_midimap_bundle(tmp_path, device, "M-CARD", 6, words)
        app._gate.toggle()
        async with app.run_test() as pilot:
            reads_before = list(device.midimap_reads)
            stores_before = list(device.midimap_stores)
            prompt = await self._open_single_midimap_confirmation(
                pilot, app, path
            )
            assert "Restore midimap M06" in prompt
            assert "Card Map" in prompt
            assert "erases" in prompt
            assert device.midimap_reads == reads_before
            assert device.midimap_stores == stores_before
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(400):
                await pilot.pause()
                if "restored M06" in str(status.render()):
                    break
            assert "restored M06" in str(status.render())
            # M-CARD 6 lands in the matching M-RAM slot, and nowhere else.
            assert device.midimap_stores == [*stores_before, (6, words)]
            new_reads = device.midimap_reads[len(reads_before) :]
            assert new_reads and set(new_reads) == {6}
            assert device.read_midimap(6) == words

    async def test_s_single_midimap_restore_cancel_sends_nothing(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        words = self._midimap_words("Kept Map")
        path = self._save_midimap_bundle(tmp_path, device, "M-RAM", 2, words)
        app._gate.toggle()
        async with app.run_test() as pilot:
            reads_before = list(device.midimap_reads)
            stores_before = list(device.midimap_stores)
            prompt = await self._open_single_midimap_confirmation(
                pilot, app, path
            )
            assert "Restore midimap M02" in prompt
            assert "Kept Map" in prompt
            assert device.midimap_reads == reads_before
            assert device.midimap_stores == stores_before
            await pilot.press("n")
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)
            status = app.query_one("#status", Static)
            assert "restore cancelled; nothing sent" in str(status.render())
            assert device.midimap_reads == reads_before
            assert device.midimap_stores == stores_before
            assert list(tmp_path.glob("midimap_*.json")) == []
            assert not any(isinstance(c, MidimapChange) for c in app._changes)

    async def test_a_card_midimap_backup_is_refused(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        record = bk.save_midimap(
            self._midimap_words("Card Map"),
            device_id=device.device_id,
            slot=20,
            directory=str(tmp_path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(tmp_path / record.id))
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen)
            status = app.query_one("#status", Static)
            assert "card midimaps are not writable" in str(status.render())


class TestHyperpresetRestoreFromDeviceBundle:
    """Hyperpreset restore from device backup bundles."""

    async def test_s_restores_h_ram_hyperpreset_from_bundle(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(
            banks.Kind.HYPERPRESET, "Bundled Hyperpreset", seed=42
        )
        path = tmp_path / "device-hyper.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "restored 1 H-RAM hyperpreset" in str(status.render()):
                    break
            assert "restored 1 H-RAM hyperpreset" in str(status.render())
            assert device.read_hyperpreset(3) == messages.from_words(body)
            assert any(isinstance(c, HyperpresetChange) for c in app._changes)

    async def test_s_restores_h_card_hyperpreset_into_matching_h_ram(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyperpreset", seed=99)
        path = tmp_path / "device-h-card.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-CARD", 5, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "restored 1 H-RAM hyperpreset" in str(status.render()):
                    break
            assert "restored 1 H-RAM hyperpreset" in str(status.render())
            # H-CARD 5 maps to H-RAM 5
            assert device.read_hyperpreset(5) == messages.from_words(body)

    async def test_h_card_restore_warns_references_not_remapped(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """An H-CARD confirmation warns its references are not remapped."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Card Warn Hyper", seed=101)
        path = tmp_path / "device-h-card-warn.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-CARD", 5, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            prompt = str(cast(Any, app.screen).prompt_text)
            assert (
                "Preset references inside each hyperpreset are written "
                "as recorded, not remapped." in prompt
            )
            await pilot.press("escape")
            await pilot.pause()
            assert device.hyperpreset_writes == []

    async def test_h_ram_restore_does_not_warn_references_not_remapped(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """An H-RAM-only confirmation carries no such warning."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "RAM Warn Hyper", seed=102)
        path = tmp_path / "device-h-ram-no-warn.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            prompt = str(cast(Any, app.screen).prompt_text)
            assert (
                "Preset references inside each hyperpreset are written "
                "as recorded, not remapped." not in prompt
            )
            await pilot.press("escape")
            await pilot.pause()
            assert device.hyperpreset_writes == []

    async def test_h_ram_and_h_card_conflict_is_refused(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        ram_body = fx.body_for(banks.Kind.HYPERPRESET, "RAM Hyper", seed=1)
        card_body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=2)
        path = tmp_path / "device-conflict.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    "H-RAM", 3, banks.Kind.HYPERPRESET, ram_body
                ),
                bk.DeviceBackupItem(
                    "H-CARD", 3, banks.Kind.HYPERPRESET, card_body
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            # Select all regions (H-RAM and H-CARD) then confirm
            await pilot.press("a")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            # Should be back at region selection screen with conflict message
            assert isinstance(app.screen, MultiSelectScreen)
            status = app.query_one("#status", Static)
            for _ in range(20):
                await pilot.pause()
                if "H-RAM and H-CARD both target the same H-RAM slots" in str(
                    status.render()
                ):
                    break
            assert "choose either H-RAM or H-CARD for hyperpresets" in str(
                status.render()
            )

    async def test_ram_and_card_heads_up_is_shown_in_the_chooser(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """A file holding both sources says so before anything is pressed."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        ram_body = fx.body_for(banks.Kind.HYPERPRESET, "RAM Hyper", seed=1)
        card_body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=2)
        path = tmp_path / "device-heads-up.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    "H-RAM", 3, banks.Kind.HYPERPRESET, ram_body
                ),
                bk.DeviceBackupItem(
                    "H-CARD", 3, banks.Kind.HYPERPRESET, card_body
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            heads_up = str(
                app.screen.query_one("#multi-select-message", Static).render()
            )
            assert "This file holds H-RAM and H-CARD hyperpresets" in heads_up
            assert "Mark only one" in heads_up

    async def test_refused_ram_and_card_choice_is_shown_inside_the_chooser(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """The refusal is written inside the dialog, not behind it."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        ram_body = fx.body_for(banks.Kind.HYPERPRESET, "RAM Hyper", seed=1)
        card_body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=2)
        path = tmp_path / "device-refused.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    "H-RAM", 3, banks.Kind.HYPERPRESET, ram_body
                ),
                bk.DeviceBackupItem(
                    "H-CARD", 3, banks.Kind.HYPERPRESET, card_body
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            await pilot.press("a")
            await pilot.press("enter")
            for _ in range(20):
                await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            shown = str(
                app.screen.query_one("#multi-select-message", Static).render()
            )
            assert "choose either H-RAM or H-CARD for hyperpresets" in shown

    async def test_up_and_down_arrows_move_between_choices(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Arrow keys move the focus as Tab does, in both directions."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        ram_body = fx.body_for(banks.Kind.HYPERPRESET, "RAM Hyper", seed=1)
        card_body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=2)
        path = tmp_path / "device-arrows.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    "H-RAM", 3, banks.Kind.HYPERPRESET, ram_body
                ),
                bk.DeviceBackupItem(
                    "H-CARD", 3, banks.Kind.HYPERPRESET, card_body
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            assert app.focused is not None
            assert app.focused.id == "multi-select-0"
            await pilot.press("down")
            await pilot.pause()
            assert app.focused.id == "multi-select-1"
            await pilot.press("up")
            await pilot.pause()
            assert app.focused.id == "multi-select-0"

    async def test_hyperpreset_restore_refused_when_gate_locked(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Locked Hyper", seed=7)
        path = tmp_path / "device-locked.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 2, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        # Gate is locked (default) - do NOT toggle
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            # Should be refused at the gate check before any screen
            status = app.query_one("#status", Static)
            assert "write gate is locked" in str(status.render())

    async def _restore_one(
        self,
        pilot: Pilot[None],
        app: EmorphedApp,
        path: str,
    ) -> None:
        """Walk a device bundle through to the restore confirmation."""
        await pilot.pause()
        assert isinstance(app.screen, MultiSelectScreen)
        await pilot.press("i")
        await pilot.pause()
        assert isinstance(app.screen, MultiSelectScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")

    async def test_s_restores_the_same_target_twice_without_copy_collision(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Repeated restores to the same slot take fresh safety copies."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Repeat Hyper", seed=42)
        path = tmp_path / "device-repeat.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            for _ in range(2):
                said = _capture(app)
                app._send_file_picked(str(path))
                await self._restore_one(pilot, app, str(path))
                for _ in range(800):
                    await pilot.pause()
                    if any(
                        "restored 1 H-RAM hyperpreset" in m for m, _ in said
                    ):
                        break
                assert any(
                    "restored 1 H-RAM hyperpreset" in m for m, _ in said
                ), said
                assert device.read_hyperpreset(3) == list(
                    messages.from_words(body)
                )
        copies = sorted(tmp_path.rglob("H-RAM-003*.json"))
        assert len(copies) == 2, copies

    async def test_hyperpreset_restore_shows_progress_screen(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """The restore shows the shared progress modal until it stops."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Progress Hyper", seed=6)
        path = tmp_path / "device-progress.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            # Block the device read until the test releases it, so the
            # progress modal is observed while the sweep is deterministically
            # in flight rather than racing a short sleep against the worker.
            release = threading.Event()
            entered = threading.Event()
            real_read = device.read_hyperpreset

            def blocking(
                slot: int, *, timeout: float | None = None
            ) -> list[int]:
                entered.set()
                release.wait(timeout=10.0)
                return real_read(slot, timeout=timeout)

            device.read_hyperpreset = blocking  # type: ignore[assignment]
            try:
                await pilot.press("y")
                # Bounded handshake: the modal is pushed before the worker
                # starts, and the worker cannot pass its first read until
                # the release below, so it is still mounted here.
                entered_ok = await asyncio.to_thread(entered.wait, 10.0)
                seen_progress = False
                for _ in range(400):
                    await pilot.pause()
                    if isinstance(app.screen, HyperSendProgressScreen):
                        seen_progress = True
                        break
                assert entered_ok, (
                    "the restore worker never reached the device read"
                )
                assert seen_progress, "the progress modal never appeared"
            finally:
                release.set()
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "restored 1 H-RAM hyperpreset" in str(status.render()):
                    break
            assert "restored 1 H-RAM hyperpreset" in str(status.render())
            assert not isinstance(app.screen, HyperSendProgressScreen)
            assert device.read_hyperpreset(3) == list(
                messages.from_words(body)
            )

    async def test_hyperpreset_restore_can_be_cancelled(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Cancelling the progress modal stops the sweep and sends nothing."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Cancellable", seed=6)
        path = tmp_path / "device-cancel.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            # Block the device read so the restore worker cannot finish until
            # the test releases it; this keeps the sweep in flight while the
            # cancel is requested.
            release = threading.Event()
            real_read = device.read_hyperpreset

            def blocking(
                slot: int, *, timeout: float | None = None
            ) -> list[int]:
                release.wait()
                return real_read(slot, timeout=timeout)

            device.read_hyperpreset = blocking  # type: ignore[assignment]
            await pilot.press("y")
            await pilot.pause()
            assert isinstance(app.screen, HyperSendProgressScreen)
            # Request the cancel while the worker is blocked; the dialog
            # stays mounted until the worker actually stops.
            await pilot.press("escape")
            assert isinstance(app.screen, HyperSendProgressScreen)
            # Let the blocked read return so the sweep can stop.
            release.set()
            await pilot.pause()
            for _ in range(800):
                await pilot.pause()
                if not isinstance(app.screen, HyperSendProgressScreen):
                    break
            assert not isinstance(app.screen, HyperSendProgressScreen)
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "cancelled" in str(status.render()):
                    break
            assert "cancelled" in str(status.render())
            assert not any(
                isinstance(c, HyperpresetChange) for c in app._changes
            )
            assert device.hyperpreset_writes == []

    async def test_hyperpreset_restore_uncertain_is_not_sent(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """A read-back that does not agree is uncertain, never sent."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Uncertain Hyper", seed=5)
        path = tmp_path / "device-uncertain.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            # Make only the post-write read-back disagree, like an unsure unit.
            real_read = device.read_hyperpreset

            def disagreeing(
                slot: int, *, timeout: float | None = None
            ) -> list[int]:
                words = real_read(slot, timeout=timeout)
                if slot == 3 and device.hyperpreset_writes:
                    return [word ^ 1 for word in words]
                return words

            device.read_hyperpreset = disagreeing  # type: ignore[assignment]
            await pilot.press("y")
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "uncertain" in str(status.render()):
                    break
            assert "uncertain" in str(status.render())
            assert not any(
                isinstance(c, HyperpresetChange) for c in app._changes
            )
            assert device.hyperpreset_writes  # the write was attempted

    async def _drive_to_hyperpreset_confirm(
        self, pilot: Pilot[None], app: EmorphedApp, path: str
    ) -> None:
        """Pick a device bundle and reach its restore confirmation."""
        app._send_file_picked(path)
        await pilot.pause()
        assert isinstance(app.screen, MultiSelectScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)

    async def _wait_for_hyperpreset_report(
        self, pilot: Pilot[None], app: EmorphedApp, status: Static
    ) -> tuple[str, str]:
        """Wait until the progress modal is gone and its report is up."""
        status_text = ""
        report_text = ""
        for _ in range(800):
            await pilot.pause()
            status_text = str(status.render())
            if isinstance(app.screen, ReportScreen):
                report_text = str(
                    app.screen.query_one(".body", Static).render()
                )
                break
        return status_text, report_text

    @staticmethod
    def _hyperpreset_safety_dir(tmp_path: Path) -> str:
        """The actual safety-copy directory a restore just created."""
        dirs = sorted(
            path
            for path in tmp_path.rglob("pre-hyper-send-*")
            if path.is_dir()
        )
        assert dirs, "no safety-copy directory was created"
        return str(dirs[0])

    @staticmethod
    def _hyperpreset_bundle(
        tmp_path: Path,
        device: DemoDevice,
        filename: str,
        slots: tuple[tuple[int, str, int], ...],
    ) -> Path:
        """One invented H-RAM bundle with ``(number, name, seed)`` rows."""
        path = tmp_path / filename
        bk.save_device(
            tuple(
                bk.DeviceBackupItem(
                    "H-RAM",
                    number,
                    banks.Kind.HYPERPRESET,
                    fx.body_for(banks.Kind.HYPERPRESET, name, seed=seed),
                )
                for number, name, seed in slots
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        return path

    async def test_hyper_restore_timeout_keeps_recovery_details(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """First-slot timeout: slot, reason, the rest and copies survive.

        ``sent`` is empty, so no undo record exists to carry any of
        this; the status line and the report that replaces the
        progress modal are the only place it can live.
        """
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        path = self._hyperpreset_bundle(
            tmp_path,
            device,
            "device-timeout.json",
            (
                (3, "Timeout One", 31),
                (4, "Timeout Two", 32),
                (5, "Timeout Three", 33),
            ),
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            await self._drive_to_hyperpreset_confirm(pilot, app, str(path))
            real_send = device.send_hyperpreset

            def timing_out(
                index: int, words: Any, *, timeout: float | None = None
            ) -> None:
                if index == 3:
                    raise TimeoutError("write timed out [no reply]")
                real_send(index, words, timeout=timeout)

            device.send_hyperpreset = timing_out  # type: ignore[method-assign]
            status = app.query_one("#status", Static)
            await pilot.press("y")
            status_text, report_text = await self._wait_for_hyperpreset_report(
                pilot, app, status
            )
            assert not isinstance(app.screen, HyperSendProgressScreen)
            assert isinstance(app.screen, ReportScreen)
            backup_dir = self._hyperpreset_safety_dir(tmp_path)
            for text in (status_text, report_text):
                assert "restored 0 H-RAM hyperpreset(s)" in text
                assert (
                    "H-RAM 003 uncertain: write timed out [no reply]" in text
                )
                assert "H-RAM 004" in text
                assert "H-RAM 005" in text
                assert "unattempted" in text
                assert backup_dir in text
            assert status.has_class("refused")
            assert not any(
                isinstance(c, HyperpresetChange) for c in app._changes
            )
            assert app.catalog.live_name("H-RAM", 3) is None
            assert app.catalog.live_name("H-RAM", 4) is None
            assert app.catalog.live_name("H-RAM", 5) is None
            assert device.hyperpreset_writes == []
            assert (Path(backup_dir) / "H-RAM-003.json").exists()

    async def test_hyper_restore_mismatch_keeps_recovery_details(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """First-slot mismatch: bounded status range, full report list."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        path = self._hyperpreset_bundle(
            tmp_path,
            device,
            "device-mismatch.json",
            tuple(
                (number, f"Mismatch {number:03d}", 40 + number)
                for number in range(3, 11)
            ),
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            await self._drive_to_hyperpreset_confirm(pilot, app, str(path))
            real_read = device.read_hyperpreset

            def disagreeing(
                slot: int, *, timeout: float | None = None
            ) -> list[int]:
                words = real_read(slot, timeout=timeout)
                if slot == 3 and device.hyperpreset_writes:
                    return [word ^ 1 for word in words]
                return words

            device.read_hyperpreset = disagreeing  # type: ignore[assignment]
            status = app.query_one("#status", Static)
            await pilot.press("y")
            status_text, report_text = await self._wait_for_hyperpreset_report(
                pilot, app, status
            )
            assert not isinstance(app.screen, HyperSendProgressScreen)
            assert isinstance(app.screen, ReportScreen)
            backup_dir = self._hyperpreset_safety_dir(tmp_path)
            reason = "read-back disagreed (0/237 words agree)"
            for text in (status_text, report_text):
                assert f"H-RAM 003 uncertain: {reason}" in text
                assert "unattempted" in text
                assert backup_dir in text
            # The one-line status bounds the seven unattempted slots
            # as a range; the report names every one of them.
            assert "unattempted H-RAM 004-H-RAM 010 (7 slots)" in status_text
            for number in range(4, 11):
                assert f"H-RAM {number:03d}" in report_text
            assert status.has_class("refused")
            assert not any(
                isinstance(c, HyperpresetChange) for c in app._changes
            )
            assert app.catalog.live_name("H-RAM", 3) is None
            assert [index for index, _ in device.hyperpreset_writes] == [3]
            assert (Path(backup_dir) / "H-RAM-003.json").exists()

    async def test_hyper_restore_partial_reports_only_agreed_undo(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Partial success: undo/name only for the slot that agreed."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        path = self._hyperpreset_bundle(
            tmp_path,
            device,
            "device-partial.json",
            (
                (3, "Partial One", 51),
                (4, "Partial Two", 52),
                (5, "Partial Three", 53),
            ),
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            await self._drive_to_hyperpreset_confirm(pilot, app, str(path))
            real_read = device.read_hyperpreset

            def disagreeing(
                slot: int, *, timeout: float | None = None
            ) -> list[int]:
                words = real_read(slot, timeout=timeout)
                if slot == 4 and device.hyperpreset_writes:
                    return [word ^ 1 for word in words]
                return words

            device.read_hyperpreset = disagreeing  # type: ignore[assignment]
            status = app.query_one("#status", Static)
            await pilot.press("y")
            status_text, report_text = await self._wait_for_hyperpreset_report(
                pilot, app, status
            )
            assert not isinstance(app.screen, HyperSendProgressScreen)
            assert isinstance(app.screen, ReportScreen)
            backup_dir = self._hyperpreset_safety_dir(tmp_path)
            for text in (status_text, report_text):
                assert (
                    "restored 1 H-RAM hyperpreset(s), 1 uncertain, "
                    "1 unattempted" in text
                )
                assert "H-RAM 004 uncertain: read-back disagreed" in text
                assert "H-RAM 005" in text
                assert backup_dir in text
            assert "sent: H-RAM 003" in report_text
            assert status.has_class("refused")
            changes = [
                change
                for change in app._changes
                if isinstance(change, HyperpresetChange)
            ]
            assert [change.index for change in changes] == [3]
            assert app.catalog.live_name("H-RAM", 3) == "Partial One"
            assert app.catalog.live_name("H-RAM", 4) is None
            assert app.catalog.live_name("H-RAM", 5) is None
            assert [index for index, _ in device.hyperpreset_writes] == [
                3,
                4,
            ]
            for number in (3, 4, 5):
                name = f"H-RAM-{number:03d}.json"
                assert (Path(backup_dir) / name).exists()

    async def test_hyper_restore_cancelled_keeps_backup_not_uncertain(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Cancel after the copies: their location stays, unattempted
        slots are never called uncertain, and only the agreed first
        write gains an undo record and a live name."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        path = self._hyperpreset_bundle(
            tmp_path,
            device,
            "device-cancel-copies.json",
            (
                (3, "Cancel One", 61),
                (4, "Cancel Two", 62),
                (5, "Cancel Three", 63),
            ),
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            await self._drive_to_hyperpreset_confirm(pilot, app, str(path))
            release = threading.Event()
            entered = threading.Event()
            real_send = device.send_hyperpreset

            def blocking(
                index: int, words: Any, *, timeout: float | None = None
            ) -> None:
                entered.set()
                release.wait(timeout=10.0)
                real_send(index, words, timeout=timeout)

            device.send_hyperpreset = blocking  # type: ignore[method-assign]
            status = app.query_one("#status", Static)
            await pilot.press("y")
            entered_ok = await asyncio.to_thread(entered.wait, 10.0)
            try:
                seen_progress = False
                for _ in range(400):
                    await pilot.pause()
                    if isinstance(app.screen, HyperSendProgressScreen):
                        seen_progress = True
                        break
                assert entered_ok, "the worker never reached the write"
                assert seen_progress, "the progress modal never appeared"
                await pilot.press("escape")
                assert isinstance(app.screen, HyperSendProgressScreen)
            finally:
                release.set()
            status_text, report_text = await self._wait_for_hyperpreset_report(
                pilot, app, status
            )
            assert not isinstance(app.screen, HyperSendProgressScreen)
            assert isinstance(app.screen, ReportScreen)
            backup_dir = self._hyperpreset_safety_dir(tmp_path)
            for text in (status_text, report_text):
                assert "cancelled" in text
                assert "unattempted" in text
                assert "H-RAM 004" in text
                assert "H-RAM 005" in text
                assert backup_dir in text
                assert "uncertain" not in text
            assert "sent: H-RAM 003" in report_text
            assert status.has_class("refused")
            changes = [
                change
                for change in app._changes
                if isinstance(change, HyperpresetChange)
            ]
            assert [change.index for change in changes] == [3]
            assert app.catalog.live_name("H-RAM", 3) == "Cancel One"
            assert app.catalog.live_name("H-RAM", 4) is None
            assert app.catalog.live_name("H-RAM", 5) is None
            assert [index for index, _ in device.hyperpreset_writes] == [3]
            assert (Path(backup_dir) / "H-RAM-003.json").exists()

    async def test_hyperpreset_restore_records_agreed_name_as_live(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Only an agreed write refreshes the live H-RAM name."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Agreed Name", seed=8)
        path = tmp_path / "device-name.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-RAM", 3, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        assert app.catalog.live_name("H-RAM", 3) is None
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await self._restore_one(pilot, app, str(path))
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "restored 1 H-RAM hyperpreset" in str(status.render()):
                    break
            assert "restored 1 H-RAM hyperpreset" in str(status.render())
        assert app.catalog.live_name("H-RAM", 3) == "Agreed Name"
        assert app.catalog.is_live("H-RAM", 3)

    async def test_h_ram_rows_are_not_read_only_in_the_chooser(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """H-RAM is a writable restore target, never read-only."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        ram_body = fx.body_for(banks.Kind.HYPERPRESET, "RAM Hyper", seed=1)
        card_body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=2)
        path = tmp_path / "device-labels.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    "H-RAM", 3, banks.Kind.HYPERPRESET, ram_body
                ),
                bk.DeviceBackupItem(
                    "H-CARD", 5, banks.Kind.HYPERPRESET, card_body
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            region_labels = [label for _key, label in app.screen._choices]
            # H-CARD is source-only, mapping into matching H-RAM slots.
            assert any(
                "→ matching H-RAM slots" in label for label in region_labels
            )
            # H-RAM is writable, never read-only, at region level.
            assert any("(writable)" in label for label in region_labels)
            assert not any("read-only" in label for label in region_labels)
            # Individual chooser: H-RAM row has no read-only tag.
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            row_labels = [label for _key, label in app.screen._choices]
            assert "H-RAM 003 · RAM Hyper" in row_labels
            assert not any("read-only" in label for label in row_labels)
            await pilot.press("escape")
            await pilot.pause()

    async def test_h_card_row_is_read_only_in_the_chooser(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """A card-only bundle keeps its H-CARD row read-only in the chooser."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        card_body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=2)
        path = tmp_path / "device-card-only.json"
        bk.save_device(
            (
                bk.DeviceBackupItem(
                    "H-CARD", 5, banks.Kind.HYPERPRESET, card_body
                ),
            ),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, MultiSelectScreen)
            row_labels = [label for _key, label in app.screen._choices]
            assert "H-CARD 005 · Card Hyper · read-only" in row_labels
            await pilot.press("escape")
            await pilot.pause()

    async def test_hyperpreset_restore_writes_h_ram_never_h_card(
        self,
        app: EmorphedApp,
        device: DemoDevice,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """An H-CARD source restores into its matching H-RAM slot only."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        body = fx.body_for(banks.Kind.HYPERPRESET, "Card Hyper", seed=99)
        path = tmp_path / "device-h-card.json"
        bk.save_device(
            (bk.DeviceBackupItem("H-CARD", 5, banks.Kind.HYPERPRESET, body),),
            device_id=device.device_id,
            path=str(path),
            source="test fixture",
        )
        app._gate.toggle()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._send_file_picked(str(path))
            await self._restore_one(pilot, app, str(path))
            status = app.query_one("#status", Static)
            for _ in range(800):
                await pilot.pause()
                if "restored 1 H-RAM hyperpreset" in str(status.render()):
                    break
            assert "restored 1 H-RAM hyperpreset" in str(status.render())
        # H-CARD 5 maps to H-RAM 5; no card index was ever written.
        assert device.hyperpreset_writes == [
            (5, list(messages.from_words(body)))
        ]
        assert all(index < 128 for index, _ in device.hyperpreset_writes)
        assert device.read_hyperpreset(5) == list(messages.from_words(body))
