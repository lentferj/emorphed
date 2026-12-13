# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The library screen inside the browser: import, capture, refusals, exit."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path
from typing import Any, cast

import library_fixtures as fx
import pytest
from textual.pilot import Pilot
from textual.widgets import DataTable, Static

from emorphed.app import EmorphedApp, PresetChange
from emorphed.demo import DemoDevice
from emorphed.syxdbui import EmuLibraryScreen
from emu import banks
from emu import config as cfgmod
from emu import favorites as favmod
from emu import syxdb as libdb
from vinsynlib.ui.confirm import ConfirmScreen
from vinsynlib.ui.modals import ChoiceScreen


def _app(**kwargs: Any) -> EmorphedApp:
    return EmorphedApp(DemoDevice(), demo=True, **kwargs)


async def _until(pilot: Pilot[None], predicate: Any, tries: int = 600) -> None:
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0.01)
        await pilot.pause()
    raise AssertionError("condition never became true")


async def _open_library(
    app: EmorphedApp, pilot: Pilot[None], *, region: str = "P-RAM"
) -> EmuLibraryScreen:
    index = app._bank_ids.index(region)
    app._current_bank = region
    app._fill(region)
    app.query_one("#bank-table", DataTable).move_cursor(row=index)
    await pilot.pause()
    await pilot.press("L")
    await _until(pilot, lambda: isinstance(app.screen, EmuLibraryScreen))
    screen = app.screen
    assert isinstance(screen, EmuLibraryScreen)
    return screen


class TestOpening:
    async def test_the_library_opens_on_the_selected_region(self) -> None:
        app = _app()
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot, region="H-RAM")
            assert screen.region_id == "H-RAM"
            assert app.screen is screen
            # Demo with no explicit --db is a throwaway store.
            assert app._library_store is not None
            assert app._library_store.path == ":memory:"

    async def test_closing_and_reopening_reuses_the_same_store(self) -> None:
        app = _app()
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            store = app._library_store
            await pilot.press("q")
            await _until(pilot, lambda: app.screen is not screen)
            screen2 = await _open_library(app, pilot)
            assert screen2 is not screen
            assert app._library_store is store

    async def test_a_demo_with_an_explicit_path_persists(
        self, tmp_path: Path
    ) -> None:
        # The path is explicit, so the store is a file even in demo.
        path = str(tmp_path / "lib.db")
        app = _app(library_path=path)
        async with app.run_test() as pilot:
            await _open_library(app, pilot)
            assert app._library_store is not None
            assert app._library_store.path == path
        assert Path(path).exists()


class TestOwnership:
    async def test_an_owned_store_is_closed_by_the_app(
        self, tmp_path: Path
    ) -> None:
        app = _app(library_path=str(tmp_path / "lib.db"))
        async with app.run_test() as pilot:
            await _open_library(app, pilot)
            store = app._library_store
            assert store is not None
        # No explicit app.close_library() here: this is what proves the
        # store is closed by the app's own shutdown (on_unmount), not only
        # by a caller that remembers to call close_library() afterwards.
        with pytest.raises((sqlite3.ProgrammingError, ValueError)):
            store.count()

    async def test_a_borrowed_store_stays_usable(self) -> None:
        store = libdb.store(":memory:")
        try:
            app = _app(library_store=store)
            async with app.run_test() as pilot:
                await _open_library(app, pilot)
            assert store.count() == 0
        finally:
            store.close()


class TestCapabilityRefusals:
    async def test_the_preview_keys_refuse_and_change_nothing(self) -> None:
        app = _app()
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            status = screen.query_one("#library-status", Static)
            for key in ("l", "a", "p"):
                await pilot.press(key)
                await pilot.pause()
                text = str(status.render())
                assert "not offered" in text, (key, text)
                assert app.screen is screen
            # No view/auto state was persisted, and no device call happened.
            assert not screen._auto_preview
            assert not screen._auto_play

    async def test_send_on_an_empty_selection_says_so(self) -> None:
        app = _app()
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("i")
            await pilot.pause()
            text = str(screen.query_one("#library-status", Static).render())
            assert "no records to send" in text, text
            assert app.screen is screen


def _insert(store: Any, *, slot: int, name: str) -> None:
    store.insert_record(
        fx.body_for(banks.Kind.PRESET, name, seed=slot),
        kind=banks.Kind.PRESET,
        source_kind="syx",
        source_slot=slot,
        source_label="P-RAM",
    )


class TestSend:
    async def test_undo_refuses_when_the_safety_copy_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed safety copy must leave the preset as the send left it."""
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        store = libdb.store(":memory:")
        try:
            _insert(store, slot=0, name="Alpha")
            app = _app(library_store=store)
            async with app.run_test() as pilot:
                await _open_library(app, pilot)
                app._gate.armed = True
                await pilot.press("i")
                await _until(
                    pilot, lambda: isinstance(app.screen, ConfirmScreen)
                )
                await pilot.press("y")
                device = cast(Any, app.device)
                await _until(
                    pilot,
                    lambda: len(device.preset_writes) == 1,
                )
                await _until(pilot, lambda: not app._active_workers)
                sent = list(device.read_preset(0))

                def refuse(*_args: Any, **_kwargs: Any) -> None:
                    raise OSError("disk full")

                monkeypatch.setattr("emu.backup.save_preset", refuse)
                await app.action_undo_all()
                await _until(
                    pilot,
                    lambda: (
                        "safety copy failed"
                        in str(app.query_one("#status", Static).render())
                    ),
                )
                assert device.read_preset(0) == sent
                text = str(app.query_one("#status", Static).render())
                assert "safety copy failed" in text, text
                # The entry was not consumed: it can be retried later.
                assert any(
                    isinstance(change, PresetChange) for change in app._changes
                )
        finally:
            store.close()

    async def test_a_locked_gate_refuses_and_writes_nothing(self) -> None:
        store = libdb.store(":memory:")
        try:
            _insert(store, slot=0, name="Alpha")
            app = _app(library_store=store)
            async with app.run_test() as pilot:
                screen = await _open_library(app, pilot)
                await pilot.press("i")
                await pilot.pause()
                text = str(
                    screen.query_one("#library-status", Static).render()
                )
                assert "locked" in text, text
                assert app.screen is screen
                assert cast(Any, app.device).preset_writes == []
        finally:
            store.close()

    async def test_an_armed_send_writes_and_undo_restores(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The safety copies must land in the test's directory, never in the
        # user's real backup tree.
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        store = libdb.store(":memory:")
        try:
            _insert(store, slot=0, name="Alpha")
            _insert(store, slot=1, name="Beta")
            app = _app(library_store=store)
            async with app.run_test() as pilot:
                await _open_library(app, pilot)
                app._gate.armed = True
                before = {
                    index: app.device.read_preset(index) for index in (0, 1)
                }
                await pilot.press("i")
                await _until(
                    pilot, lambda: isinstance(app.screen, ConfirmScreen)
                )
                await pilot.press("y")
                device = cast(Any, app.device)
                await _until(
                    pilot,
                    lambda: len(device.preset_writes) == 2,  # noqa: PLR2004
                )
                await _until(pilot, lambda: not app._active_workers)
                writes = {index for index, _words in device.preset_writes}
                assert writes == {0, 1}
                preset_changes = sum(
                    1
                    for change in app._changes
                    if isinstance(change, PresetChange)
                )
                assert preset_changes == 2  # noqa: PLR2004
                await app.action_undo_all()
                await _until(
                    pilot,
                    lambda: (
                        device.read_preset(0) == before[0]
                        and device.read_preset(1) == before[1]
                        and not app._active_workers
                    ),
                )
        finally:
            store.close()


class TestImport:
    async def test_a_file_flows_through_the_picker_and_policy(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "one.syx"
        source.write_bytes(fx.frame_for(banks.Kind.PRESET, 3, name="Imported"))
        config_path = tmp_path / "config.toml"
        cfgmod.settings().save_ui_state(
            "import_dir", str(tmp_path), str(config_path)
        )
        store = libdb.store(":memory:")
        app = _app(config_path=str(config_path), library_store=store)
        try:
            async with app.run_test() as pilot:
                await _open_library(app, pilot)
                await pilot.press("I")
                # The picker starts in the remembered folder; row 0 is the
                # parent, row 1 is the one file.
                await _until(
                    pilot,
                    lambda: not isinstance(app.screen, EmuLibraryScreen),
                )
                await pilot.press("down", "enter")
                await _until(
                    pilot, lambda: isinstance(app.screen, ChoiceScreen)
                )
                # Choose "insert without checking" (second row).
                await pilot.press("down", "enter")
                await _until(pilot, lambda: store.count() == 1)
                got = store.list_records()
                assert [(row.kind, row.name) for row in got] == [
                    ("preset", "Imported")
                ]
                assert got[0].source_kind == "syx"
                assert got[0].source_slot == 3  # noqa: PLR2004
        finally:
            store.close()


class TestCapture:
    async def test_capture_runs_off_the_ui_thread_and_stages(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The sweep's pacing is a policy; a test does not wait it out.
        monkeypatch.setattr("emu.capture.PRESET_GAP", 0.0)
        store = libdb.store(":memory:")
        app = _app(library_store=store)
        try:
            async with app.run_test() as pilot:
                screen = await _open_library(app, pilot, region="M-RAM")
                assert len(app._library_selection or ()) == 16  # noqa: PLR2004
                await pilot.press("c")
                await _until(
                    pilot, lambda: isinstance(app.screen, ChoiceScreen)
                )
                # Bypass the duplicate policy and let the shared walk insert.
                await pilot.press("down", "enter")
                await _until(pilot, lambda: store.count() == 16)  # noqa: PLR2004
                got = store.list_records(kind="midimap")
                assert {row.source_kind for row in got} == {"device"}
                assert {row.source_label for row in got} == {"M-RAM"}
                assert app.screen is screen
        finally:
            store.close()

    async def test_capture_stores_the_region_local_slot_not_the_index(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A card region's local numbers start at 0, not its wire index.

        M-CARD's sixteen midimaps are wire indices 16-31; storing the
        index as ``source_slot`` would label every one of them as if it
        were sixteen slots further into the region than it is.
        """
        monkeypatch.setattr("emu.capture.PRESET_GAP", 0.0)
        store = libdb.store(":memory:")
        app = EmorphedApp(
            DemoDevice(card=True), demo=True, library_store=store
        )
        try:
            async with app.run_test() as pilot:
                await _open_library(app, pilot, region="M-CARD")
                await pilot.press("c")
                await _until(
                    pilot, lambda: isinstance(app.screen, ChoiceScreen)
                )
                await pilot.press("down", "enter")
                await _until(pilot, lambda: store.count() == 16)  # noqa: PLR2004
                got = store.list_records(kind="midimap")
                slots = [row.source_slot for row in got]
                assert all(slot is not None for slot in slots)
                assert sorted(slots) == list(range(16))  # type: ignore[type-var]
        finally:
            store.close()

    async def test_a_demo_without_explicit_favourites_copies_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("emu.capture.PRESET_GAP", 0.0)
        favourites = favmod.Favorites(str(tmp_path / "fav.db"))
        try:
            favourites.add("M-RAM", 0, name="real", rating=5, tags="t")
        finally:
            favourites.close()
        opened = favmod.Favorites(str(tmp_path / "fav.db"))
        store = libdb.store(":memory:")
        app = _app(
            favorites=opened,
            favorites_explicit=False,
            library_store=store,
        )
        try:
            async with app.run_test() as pilot:
                await _open_library(app, pilot, region="M-RAM")
                await pilot.press("c")
                await _until(
                    pilot, lambda: isinstance(app.screen, ChoiceScreen)
                )
                await pilot.press("down", "enter")
                await _until(pilot, lambda: store.count() == 16)  # noqa: PLR2004
                got = store.list_records(kind="midimap")
                assert {row.rating for row in got} == {0}
                assert not any(row.favourite for row in got)
        finally:
            opened.close()
            store.close()

    async def test_cancel_stores_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("emu.capture.PRESET_GAP", 0.0)
        store = libdb.store(":memory:")
        # A slow read gives the observer time to cancel between requests.
        app = EmorphedApp(
            DemoDevice(latency=0.05), demo=True, library_store=store
        )
        try:
            async with app.run_test() as pilot:
                screen = await _open_library(app, pilot, region="P-RAM")
                # Pre-set the cancellation the progress modal would set, as
                # soon as it exists.
                await pilot.press("c")
                await _until(
                    pilot,
                    lambda: (
                        getattr(app, "_capture_cancels", None)
                        and len(app._capture_cancels) == 1
                    ),
                )
                for event in app._capture_cancels:
                    assert isinstance(event, threading.Event)
                    event.set()
                await _until(
                    pilot,
                    lambda: any(
                        "cancelled" in str(w.render()).lower()
                        for w in screen.query(Static)
                    ),
                )
                assert store.count() == 0
        finally:
            store.close()
