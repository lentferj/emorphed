# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""The send modal's counters: one per phase, all kept on screen.

A bare Textual host with no device behind it, so nothing here sends MIDI.
These tests establish synthetic consistency only.
"""

from __future__ import annotations

from textual.app import App
from textual.widgets import Static

from emorphed.library_send import SendProgressScreen


class Host(App[None]):
    def __init__(self, planned: int) -> None:
        super().__init__()
        self.screen_ref: SendProgressScreen | None = None
        self._progress = SendProgressScreen(planned)

    def on_mount(self) -> None:
        self.screen_ref = self._progress
        self.push_screen(self._progress)


def _counts(app: Host) -> str:
    static = app.screen.query_one("#send-counts", Static)
    return str(static.render())


async def test_every_phase_keeps_its_own_counter() -> None:
    app = Host(128)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _counts(app) == (
            "read 0/128 · safety copied 0/128\nwritten 0/128 · 0 failed"
        )
        progress = app.screen_ref
        assert progress is not None
        progress.update_progress(1, phase="reading")
        await pilot.pause()
        assert "read 1/128" in _counts(app)
        progress.update_progress(2, phase="reading")
        progress.update_progress(1, phase="copying")
        await pilot.pause()
        counts = _counts(app)
        assert "read 2/128" in counts and "safety copied 1/128" in counts
        assert "written 0/128 · 0 failed" in counts
        progress.update_progress(3, failures=1, phase="writing")
        await pilot.pause()
        counts = _counts(app)
        assert "safety copied 1/128" in counts
        assert "written 3/128 · 1 failed" in counts
        progress.action_request_cancel()
        await pilot.pause()
        assert "written 3/128 · 1 failed · cancelling…" in _counts(app)
