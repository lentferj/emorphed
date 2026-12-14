# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""The fence's key hint: visible before arming, and changed when armed.

All names and bodies are invented fixtures. The host is a bare Textual app
with no device behind it, so nothing here can send MIDI. These tests
establish synthetic consistency only.
"""

from __future__ import annotations

from typing import Any

import library_fixtures as fx
from textual.app import App
from textual.widgets import Static

from emorphed.loadui import LoadFenceScreen
from emu import banks
from emu.loadplan import Destination, SourceItem, plan_map


def _plan() -> Any:
    item = SourceItem(
        body=fx.body_for(banks.Kind.PRESET, "Alphabet", seed=1),
        name="Alphabet",
        source_label="P-RAM 000",
        source_slot=0,
    )
    return plan_map((item,), [(0, 5)], Destination(names={5: "Beta"}))


class Host(App[None]):
    """Pushes the fence once and records what it returned."""

    def __init__(self, plan: Any) -> None:
        super().__init__()
        self._plan = plan
        self.result: bool | None = None

    def on_mount(self) -> None:
        self.push_screen(LoadFenceScreen(self._plan), self._done)

    def _done(self, result: bool | None) -> None:
        self.result = result


def _text(app: Host, widget_id: str) -> str:
    static = app.screen.query_one(f"#{widget_id}", Static)
    return str(static.render())


async def test_the_keys_are_visible_before_arming() -> None:
    app = Host(_plan())
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, LoadFenceScreen)
        hint = _text(app, "fence-hint")
        assert "a" in hint and "arm" in hint
        assert "w" in hint and "write" in hint
        assert "esc/q cancel" in hint
        assert "ARMED" not in hint


async def test_arming_and_disarming_change_the_hint() -> None:
    app = Host(_plan())
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        armed = _text(app, "fence-hint")
        assert "ARMED" in armed and "w" in armed and "1 slot" in armed
        await pilot.press("x")
        await pilot.pause()
        assert "ARMED" not in _text(app, "fence-hint")
        assert "disarmed" in _text(app, "fence-status")


async def test_w_without_arming_says_so_and_w_armed_fires() -> None:
    app = Host(_plan())
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("w")
        await pilot.pause()
        assert "not armed" in _text(app, "fence-status")
        assert app.screen is not None
        await pilot.press("a", "w")
        await pilot.pause()
        assert app.result is True
