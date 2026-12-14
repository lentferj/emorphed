# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""Cancelling the destination-name read must not open the mapping.

The name request is a single silent exchange: once sent it cannot be
interrupted, so ``esc``/``q`` on the progress modal can only set the
cancellation event and wait for the reply. When the reply lands, the
cancelled session must be retired -- owner cleared, cancellation
reported, no mapping or fence opened, nothing written -- instead of
proceeding into the mapping as if the user had never cancelled. All
names here are invented fixtures; this proves synthetic consistency
only, never a hardware fact.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import library_fixtures as fx
from textual.pilot import Pilot
from textual.widgets import DataTable, Static

from emorphed.app import EmorphedApp
from emorphed.demo import DemoDevice
from emorphed.library_capture import CaptureProgressScreen
from emorphed.loadui import LoadFenceScreen, LoadMapScreen
from emorphed.syxdbui import EmuLibraryScreen
from emu import banks
from emu import syxdb as libdb


class DelayedNamesDemo(DemoDevice):
    """A demo device whose name reply waits for the test to release it."""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.names_calls = 0

    def names(
        self,
        kind: str = banks.Kind.PRESET,
        *,
        timeout: float | None = None,
    ) -> list[str]:
        self.names_calls += 1
        self.started.set()
        if not self.release.wait(timeout=5.0):
            raise TimeoutError("test never released the name reply")
        return super().names(kind, timeout=timeout)


def _insert(store: Any, *, slot: int, name: str) -> None:
    store.insert_record(
        fx.body_for(banks.Kind.PRESET, name, seed=slot),
        kind=banks.Kind.PRESET,
        source_kind="syx",
        source_slot=slot,
        source_label="P-RAM",
    )


async def _until(
    pilot: Pilot[None], predicate: Callable[[], bool], tries: int = 600
) -> None:
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0.01)
        await pilot.pause()
    raise AssertionError("condition never became true")


async def _open_library(
    app: EmorphedApp, pilot: Pilot[None]
) -> EmuLibraryScreen:
    app._current_bank = "P-RAM"
    app._fill("P-RAM")
    index = app._bank_ids.index("P-RAM")
    app.query_one("#bank-table", DataTable).move_cursor(row=index)
    await pilot.pause()
    await pilot.press("L")
    await _until(pilot, lambda: isinstance(app.screen, EmuLibraryScreen))
    screen = app.screen
    assert isinstance(screen, EmuLibraryScreen)
    return screen


def _status_text(screen: EmuLibraryScreen) -> str:
    return str(screen.query_one("#library-status", Static).render())


async def test_cancelling_the_name_read_opens_no_mapping() -> None:
    device = DelayedNamesDemo()
    store = libdb.store(":memory:")
    try:
        _insert(store, slot=0, name="Alphabet")
        app = EmorphedApp(device, demo=True, library_store=store)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.toggle()
            await pilot.press("i")
            try:
                await _until(pilot, device.started.is_set)
                progress = app.screen
                assert isinstance(progress, CaptureProgressScreen)
                owner = app._map_owner
                assert owner is not None
                await pilot.press("escape")
                await _until(pilot, progress.cancel.is_set)
                device.release.set()
                await _until(
                    pilot,
                    lambda: "cancelled" in _status_text(screen).lower(),
                )
            finally:
                device.release.set()
            await _until(pilot, lambda: app.screen is screen)
            await _until(pilot, lambda: not app._active_workers)
            text = _status_text(screen)
            assert "cancelled" in text.lower(), text
            assert "nothing sent" in text, text
            assert app._map_owner is None
            assert app._library_token is None
            assert progress.cancel not in app._capture_cancels
            assert not app._exchange.locked()
            assert not isinstance(app.screen, (LoadMapScreen, LoadFenceScreen))
            assert device.names_calls == 1
            assert device.preset_writes == []
            assert device.parameter_writes == []
            assert device.midimap_stores == []
    finally:
        device.release.set()
        store.close()


async def test_a_completed_name_read_still_opens_the_mapping() -> None:
    device = DemoDevice()
    store = libdb.store(":memory:")
    try:
        _insert(store, slot=0, name="Alphabet")
        app = EmorphedApp(device, demo=True, library_store=store)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app._gate.toggle()
            await pilot.press("i")
            await _until(pilot, lambda: isinstance(app.screen, LoadMapScreen))
            assert isinstance(app.screen, LoadMapScreen)
            assert app._map_owner is not None
            assert device.preset_writes == []
            await pilot.press("escape")
            await _until(pilot, lambda: app.screen is screen)
            assert app._map_owner is None
            assert device.preset_writes == []
    finally:
        store.close()
