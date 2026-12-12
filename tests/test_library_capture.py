# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The capture modal: progress, cancel, and no keys leaking underneath."""

from __future__ import annotations

from typing import Any, ClassVar

from textual.app import App
from textual.widgets import Static

from emorphed.library_capture import CaptureProgressScreen


class Host(App[None]):
    """An app whose own bindings must not fire under the modal."""

    BINDINGS: ClassVar[list[Any]] = [("q", "quit", "Quit")]

    def __init__(self) -> None:
        super().__init__()
        self.quit_called = False

    def on_mount(self) -> None:
        self.push_screen(CaptureProgressScreen("M-RAM", 16))

    async def action_quit(self) -> None:
        self.quit_called = True
        self.exit()


class TestTheCaptureModal:
    async def test_progress_counts_are_visible(self) -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, CaptureProgressScreen)
            screen.update_progress(3, failures=1, unattempted=13)
            text = str(screen.query_one("#capture-counts", Static).render())
            assert "3/16" in text
            assert "1 failed" in text
            assert "13 unattempted" in text
            await pilot.press("escape")
        assert screen.cancel.is_set()
        assert not app.quit_called

    async def test_q_cancels_instead_of_quitting(self) -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, CaptureProgressScreen)
            await pilot.press("q")
        assert screen.cancel.is_set()
        assert not app.quit_called

    async def test_other_keys_do_not_reach_the_app(self) -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, CaptureProgressScreen)
            await pilot.press("x", "enter", "down")
        assert not screen.cancel.is_set()
        assert not app.quit_called

    async def test_cancelling_is_shown_and_the_modal_stays(self) -> None:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, CaptureProgressScreen)
            await pilot.press("q")
            assert app.screen is screen
            text = str(screen.query_one("#capture-counts", Static).render())
            assert "cancelling" in text
