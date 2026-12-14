# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The library screen inside the browser: import, capture, refusals, exit."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import library_fixtures as fx
import pytest
from textual.pilot import Pilot
from textual.widgets import DataTable, Static

from emorphed.app import EmorphedApp, PresetChange
from emorphed.demo import DemoDevice
from emorphed.library_preview import PreviewSession
from emorphed.loadui import LoadFenceScreen, LoadMapScreen
from emorphed.screens import KeyHints, ReportScreen
from emorphed.syxdbui import LIBRARY_HINTS, EmuLibraryScreen
from emu import banks, messages
from emu import config as cfgmod
from emu import favorites as favmod
from emu import syxdb as libdb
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
    async def test_only_auto_preview_is_unavailable(self) -> None:
        app = _app()
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            status = screen.query_one("#library-status", Static)
            refusal = (
                "auto-preview would send MIDI on cursor movement; "
                "press l to preview"
            )
            for key in ("a", "l", "p"):
                await pilot.press(key)
                await pilot.pause()
                text = str(status.render())
                assert (refusal in text) == (key == "a"), (key, text)
                assert "not offered" not in text, (key, text)
                assert app.screen is screen
            assert not screen._auto_preview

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


class TestLegend:
    async def test_the_library_shows_its_keys(self) -> None:
        app = _app()
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            hints = screen.query_one("#library-hints", KeyHints)
            text = str(hints.render())
            assert text
            for key in (
                "l preview",
                "p auto-play",
                "i load",
                "I import",
                "c capture",
                "E erase",
            ):
                assert key in text, (key, text)
            # `a` is refused in this build, so the legend must not offer it.
            assert "auto-preview" not in text
            assert "auto-preview" not in " ".join(LIBRARY_HINTS)


class TestPreview:
    @pytest.fixture
    def preview_app(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Iterator[EmorphedApp]:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        store = libdb.store(":memory:")
        try:
            _insert(store, slot=0, name="Alphabet")
            store.insert_record(
                fx.body_for(banks.Kind.HYPERPRESET, "Invented"),
                kind=banks.Kind.HYPERPRESET,
                source_kind="syx",
                source_slot=0,
                source_label="H-RAM",
            )
            yield _app(
                library_store=store, config_path=str(tmp_path / "config.toml")
            )
        finally:
            store.close()

    async def _load(
        self, app: EmorphedApp, pilot: Pilot[None], screen: EmuLibraryScreen
    ) -> None:
        status = screen.query_one("#library-status", Static)
        await pilot.press("l")
        await _until(
            pilot, lambda: "loaded and verified" in str(status.render())
        )
        await _until(pilot, lambda: not app._active_workers)

    async def test_locked_gate_refuses_preview(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("l")
            await _until(pilot, lambda: not app._active_workers)
            status = screen.query_one("#library-status", Static)
            assert "locked" in str(status.render())
            assert cast(DemoDevice, app.device).parameter_writes == []

    async def test_preview_changes_the_edit_buffer(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            before = app.device.read_parameter(8192 + 5)
            await self._load(app, pilot, screen)
            assert app.device.read_parameter(8192 + 5) == ord("b") != before

    async def test_only_auto_play_auditions_the_preview(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            device = cast(DemoDevice, app.device)
            await self._load(app, pilot, screen)
            assert device.audition_log == []
            await pilot.press("p")
            await self._load(app, pilot, screen)
            assert device.audition_log == [(device.channel, (60, 64, 67, 72))]

    async def test_hyperpreset_preview_is_refused(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await pilot.press("down", "l")
            await _until(pilot, lambda: not app._active_workers)
            status = screen.query_one("#library-status", Static)
            assert "presets in this version" in str(status.render())
            assert cast(DemoDevice, app.device).parameter_writes == []

    async def test_auto_preview_refusal_explains_cursor_silence(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await pilot.press("a")
            status = screen.query_one("#library-status", Static)
            assert "cursor" in str(status.render())
            assert not screen._auto_preview

    async def test_close_restores_the_original_edit_buffer(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            before = app.device.read_parameter(8192 + 3)
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await self._load(app, pilot, screen)
            assert app.device.read_parameter(8192 + 3) != before
            await pilot.press("q")
            await _until(pilot, lambda: app.screen is not screen)
            await _until(pilot, lambda: not app._active_workers)
            assert app.device.read_parameter(8192 + 3) == before
            assert "restored" in str(app.query_one("#status", Static).render())

    async def test_quit_with_the_library_open_restores_the_buffer(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            before = app.device.read_parameter(8192 + 3)
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await self._load(app, pilot, screen)
            assert app.device.read_parameter(8192 + 3) != before
            # The library is still the top screen: quit must not need the
            # application's status bar, and must restore before it exits.
            assert app.screen is screen
            await app.action_quit()
            assert app.device.read_parameter(8192 + 3) == before
            assert app._library_preview_session is None
            assert app._quit_notice is None

    async def test_quit_with_a_locked_gate_says_the_buffer_was_not_restored(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            before = app.device.read_parameter(8192 + 3)
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await self._load(app, pilot, screen)
            loaded = app.device.read_parameter(8192 + 3)
            app._gate.armed = False
            await app.action_quit()
            # Nothing was written, and the notice names where the original
            # words are kept.
            assert app.device.read_parameter(8192 + 3) == loaded != before
            notice = app._quit_notice
            assert notice is not None
            assert "NOT restored" in notice and "locked" in notice
            session = app._library_preview_session
            assert session is not None and session.directory
            assert session.directory in notice

    async def test_quit_without_a_preview_writes_nothing(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            await _open_library(app, pilot)
            app._gate.armed = True
            await app.action_quit()
            device = cast(DemoDevice, app.device)
            assert device.parameter_writes == []
            assert app._quit_notice is None

    async def test_opening_the_library_makes_no_safety_directory(
        self, preview_app: EmorphedApp, tmp_path: Path
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("q")
            await _until(pilot, lambda: app.screen is not screen)
            # Browsing never touches the backup tree: the directory is made
            # when the first preview takes its snapshot.
            assert not (tmp_path / "safety").exists()
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await self._load(app, pilot, screen)
            assert len(list((tmp_path / "safety").iterdir())) == 1

    async def test_locked_gate_refuses_the_restore_and_keeps_the_session(
        self, preview_app: EmorphedApp
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            before = app.device.read_parameter(8192 + 3)
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await self._load(app, pilot, screen)
            loaded = app.device.read_parameter(8192 + 3)
            assert loaded != before
            session = app._library_preview_session
            assert session is not None
            app._gate.armed = False
            await pilot.press("q")
            await _until(pilot, lambda: app.screen is not screen)
            await _until(pilot, lambda: not app._active_workers)
            status = str(app.query_one("#status", Static).render())
            assert "NOT restored" in status and "locked" in status
            # Nothing was written, and the original words are still held.
            assert app.device.read_parameter(8192 + 3) == loaded
            assert app._library_preview_session is session
            assert session.kinds()
            # Arm the gate, reopen and close: the next close restores.
            app._gate.armed = True
            screen = await _open_library(app, pilot)
            await pilot.press("q")
            await _until(pilot, lambda: app.screen is not screen)
            await _until(pilot, lambda: not app._active_workers)
            assert app.device.read_parameter(8192 + 3) == before
            assert app._library_preview_session is None

    async def test_failed_restore_keeps_the_session_for_retry(
        self,
        preview_app: EmorphedApp,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = preview_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.armed = True
            await self._load(app, pilot, screen)
            session = app._library_preview_session
            assert session is not None
            monkeypatch.setattr(
                PreviewSession,
                "restore_all",
                lambda *_args, **_kwargs: [
                    "preset restore: read-back mismatch at offsets 3"
                ],
            )
            await pilot.press("q")
            await _until(pilot, lambda: app.screen is not screen)
            await _until(pilot, lambda: not app._active_workers)
            # The pre-preview words are still in the session, so reopening
            # the library retries the restore with them.
            assert app._library_preview_session is session
            assert "mismatch" in str(app.query_one("#status", Static).render())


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
                    pilot, lambda: isinstance(app.screen, LoadMapScreen)
                )
                await pilot.press("A", "ctrl+s")
                await _until(
                    pilot, lambda: isinstance(app.screen, LoadFenceScreen)
                )
                await pilot.press("a", "w")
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
                    pilot, lambda: isinstance(app.screen, LoadMapScreen)
                )
                await pilot.press("A", "ctrl+s")
                await _until(
                    pilot, lambda: isinstance(app.screen, LoadFenceScreen)
                )
                await pilot.press("a", "w")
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


class TestImportReport:
    """A run that skipped something says so in a modal, not only a line."""

    async def test_skipped_programs_are_listed_in_a_popup(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "two.syx"
        source.write_bytes(
            fx.frame_for(banks.Kind.PRESET, 3, name="First")
            + fx.frame_for(
                banks.Kind.PRESET,
                4,
                fx.body_for(banks.Kind.PRESET, "Second", seed=9),
                name="Second",
            )
        )
        config_path = tmp_path / "config.toml"
        cfgmod.settings().save_ui_state(
            "import_dir", str(tmp_path), str(config_path)
        )
        store = libdb.store(":memory:")
        app = _app(config_path=str(config_path), library_store=store)
        try:
            # One of the two is already stored, so a discard policy drops it.
            store.insert_record(
                fx.body_for(banks.Kind.PRESET, "First"),
                kind=banks.Kind.PRESET,
                source_kind="syx",
                source_slot=3,
                source_label="P-RAM",
            )
            async with app.run_test() as pilot:
                screen = await _open_library(app, pilot)
                await pilot.press("I")
                await _until(
                    pilot, lambda: not isinstance(app.screen, EmuLibraryScreen)
                )
                await pilot.press("down", "enter")
                await _until(
                    pilot, lambda: isinstance(app.screen, ChoiceScreen)
                )
                # "discard a 100% duplicate" is the third row of the policy
                # question (per-hit, bypass, discard-full, discard-sound).
                await pilot.press("down", "down", "enter")
                await _until(
                    pilot, lambda: isinstance(app.screen, ReportScreen)
                )
                report = cast(ReportScreen, app.screen)
                # The pop-up carries the count and names the skipped
                # program; the status line underneath is not enough.
                assert "skipped 1" in report.body, report.body
                assert "First" in report.body, report.body
                assert "duplicate" in report.body.lower(), report.body
                assert store.count() == 2  # noqa: PLR2004 -- one was added
                # It is a modal over the library: closing it returns there.
                await pilot.press("escape")
                await _until(
                    pilot, lambda: isinstance(app.screen, EmuLibraryScreen)
                )
                assert screen is app.screen
        finally:
            store.close()

    async def test_a_clean_run_reports_zero_skips_in_the_popup(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "clean.syx"
        source.write_bytes(fx.frame_for(banks.Kind.PRESET, 8, name="Fresh"))
        config_path = tmp_path / "config.toml"
        cfgmod.settings().save_ui_state(
            "import_dir", str(tmp_path), str(config_path)
        )
        store = libdb.store(":memory:")
        app = _app(config_path=str(config_path), library_store=store)
        try:
            async with app.run_test() as pilot:
                screen = await _open_library(app, pilot)
                await pilot.press("I")
                await _until(
                    pilot, lambda: not isinstance(app.screen, EmuLibraryScreen)
                )
                await pilot.press("down", "enter")
                await _until(
                    pilot, lambda: isinstance(app.screen, ChoiceScreen)
                )
                await pilot.press("down", "down", "enter")
                await _until(
                    pilot, lambda: isinstance(app.screen, ReportScreen)
                )
                # Every run reports, so the pop-up is reliable: no skips
                # means the counts and no list, never no pop-up.
                report = cast(ReportScreen, app.screen)
                assert "imported 1 row(s), skipped 0" in report.body
                assert "skipped:" not in report.body
                assert store.count() == 1
                await pilot.press("escape")
                await _until(pilot, lambda: app.screen is screen)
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
                # A capture reports through the same modal as an import.
                await _until(
                    pilot, lambda: isinstance(app.screen, ReportScreen)
                )
                report = cast(ReportScreen, app.screen)
                assert "captured 16 row(s)" in report.body, report.body
                await pilot.press("escape")
                await _until(pilot, lambda: app.screen is screen)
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


class TestLoad:
    @pytest.fixture
    def load_app(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Iterator[EmorphedApp]:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        store = libdb.store(":memory:")
        try:
            _insert(store, slot=0, name="Alphabet")
            _insert(store, slot=1, name="Beta")
            yield _app(
                library_store=store,
                config_path=str(tmp_path / "config.toml"),
            )
        finally:
            store.close()

    async def test_i_maps_a_library_row_into_ram(
        self, load_app: EmorphedApp
    ) -> None:
        app = load_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.toggle()
            await pilot.press("i")
            await _until(pilot, lambda: isinstance(app.screen, LoadMapScreen))
            mapping = app.screen
            assert isinstance(mapping, LoadMapScreen)
            await pilot.press("space")
            await pilot.pause()
            source = mapping.query_one("#source-table", DataTable)
            assert source.get_row_at(0)[2] == "000"
            # The second row is left unassigned; ctrl+s accepts the subset.
            assert source.get_row_at(1)[2] == "—"
            await pilot.press("ctrl+s")
            await _until(
                pilot, lambda: isinstance(app.screen, LoadFenceScreen)
            )
            await pilot.press("a")
            await pilot.press("w")
            status = screen.query_one("#library-status", Static)
            await _until(
                pilot,
                lambda: "wrote 1 preset(s)" in str(status.render()),
            )
            await _until(pilot, lambda: not app._active_workers)
            assert cast(DemoDevice, app.device).read_preset(
                0
            ) == messages.from_words(
                fx.body_for(banks.Kind.PRESET, "Alphabet")
            )

    async def test_cancelling_the_mapping_retires_the_session(
        self, load_app: EmorphedApp
    ) -> None:
        app = load_app
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.toggle()
            await pilot.press("i")
            await _until(pilot, lambda: isinstance(app.screen, LoadMapScreen))
            owner = app._map_owner
            assert owner is not None
            await pilot.press("escape")
            await _until(pilot, lambda: app.screen is screen)
            await pilot.pause()
            assert app._map_owner is None
            status = screen.query_one("#library-status", Static)
            assert "load cancelled" in str(status.render())
            # A stale fence callback from the cancelled session is refused
            # by the token and writes nothing.
            writes = list(cast(Any, app.device).preset_writes)
            app._load_fired(screen, cast(Any, object()), True, owner)
            await pilot.pause()
            assert "no longer the open one" in str(status.render())
            assert cast(Any, app.device).preset_writes == writes
