# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.
#
# emorphed is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for
# more details.
#
# You should have received a copy of the GNU General Public License along
# with this program. If not, see <http://www.gnu.org/licenses/>.

"""The hyperpreset send modal: per-phase counters, outcome, and cancel.

A bare Textual host with no device behind it, so nothing here sends MIDI.
These tests establish synthetic consistency only: the counters, the
uncertain/unattempted lines and the cancellation event, never a write.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import library_fixtures as fx
from textual.app import App
from textual.widgets import Static

from emorphed.screens import HyperSendProgressScreen
from emu import banks, hypersend
from emu import messages as m


class Host(App[None]):
    BINDINGS: ClassVar[list[Any]] = [("x", "touched", "Touch")]

    def __init__(self, planned: int) -> None:
        super().__init__()
        self.screen_ref: HyperSendProgressScreen | None = None
        self.touched = False
        self._progress = HyperSendProgressScreen(planned)

    def on_mount(self) -> None:
        self.screen_ref = self._progress
        self.push_screen(self._progress)

    def action_touched(self) -> None:
        self.touched = True


class FakeKey:
    """The one shape ``on_key`` reads: a key name and ``stop()``."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


@dataclass(frozen=True)
class Outcome:
    """A stand-in for ``emu.hypersend.SendOutcome``; no device behind it."""

    sent: tuple[int, ...] = ()
    uncertain: tuple[int, ...] = ()
    unattempted: tuple[int, ...] = ()
    cancelled: bool = False


class _Device:
    """One stored hyperpreset in memory; no port, no MIDI."""

    device_id = 0

    def __init__(self, words: list[int]) -> None:
        self.words = words

    def read_hyperpreset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]:
        return list(self.words)

    def send_hyperpreset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None:
        self.words[:] = list(words)


def _text(app: Host, selector: str) -> str:
    static = app.screen.query_one(selector, Static)
    return str(static.render())


def _counts(app: Host) -> str:
    return _text(app, "#hypersend-counts")


def _state(app: Host) -> str:
    return _text(app, "#hypersend-state")


async def test_every_phase_keeps_its_own_counter() -> None:
    app = Host(3)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _counts(app) == (
            "read 0/3 · safety copied 0/3\nwritten 0/3 · 0 failed"
        )
        assert "waiting for the first request" in _text(app, "#hypersend-slot")

        progress = app.screen_ref
        assert progress is not None
        progress.update_progress(2, 1, 3, phase="reading")
        await pilot.pause()
        assert "read 1/3" in _counts(app)
        assert "reading the slot it will replace · H-RAM 002" in _text(
            app, "#hypersend-slot"
        )

        progress.update_progress(2, 1, 3, phase="copying")
        progress.update_progress(3, 2, 3, phase="reading")
        await pilot.pause()
        counts = _counts(app)
        assert "read 2/3" in counts and "safety copied 1/3" in counts
        assert "written 0/3 · 0 failed" in counts

        progress.update_progress(3, 3, 3, failures=1, phase="writing")
        await pilot.pause()
        counts = _counts(app)
        assert "safety copied 1/3" in counts
        assert "written 3/3 · 1 failed" in counts


async def test_legend_and_counters_persist() -> None:
    app = Host(2)
    async with app.run_test() as pilot:
        await pilot.pause()
        hint = _text(app, "#hypersend-hint")
        assert "safety read → safety copy → write and read back" in hint
        assert "replaces the stored hyperpreset" in hint
        assert "esc/q cancels between slots" in hint
        assert "Writing 2 hyperpreset(s) to RAM" in _text(
            app, "#hypersend-title"
        )


async def test_outcome_names_uncertain_and_unattempted() -> None:
    app = Host(3)
    async with app.run_test() as pilot:
        await pilot.pause()
        progress = app.screen_ref
        assert progress is not None
        progress.update_progress(3, 1, 3, failures=0, phase="writing")
        progress.set_outcome(
            Outcome(sent=(0,), uncertain=(1,), unattempted=(2,))
        )
        await pilot.pause()

        state = _state(app)
        assert "sent: H-RAM 000" in state
        assert "uncertain: H-RAM 001" in state
        assert "not counted as sent" in state
        assert "unattempted: H-RAM 002" in state
        # The counters are evidence and are not cleared by the outcome.
        assert "written 1/3 · 0 failed" in _counts(app)


async def test_cancelled_outcome_is_named() -> None:
    app = Host(2)
    async with app.run_test() as pilot:
        await pilot.pause()
        progress = app.screen_ref
        assert progress is not None
        progress.set_outcome(
            Outcome(sent=(), unattempted=(0, 1), cancelled=True)
        )
        await pilot.pause()
        state = _state(app)
        assert "sent: none" in state
        assert "unattempted: H-RAM 000, H-RAM 001" in state
        assert "cancelled: the sweep stopped where it was" in state


async def test_partial_outcome_claims_nothing_absent() -> None:
    app = Host(2)
    async with app.run_test() as pilot:
        await pilot.pause()
        progress = app.screen_ref
        assert progress is not None
        progress.set_outcome(object())
        await pilot.pause()
        assert _state(app) == ""


async def test_progress_callback_matches_the_send_contract(
    tmp_path: Path,
) -> None:
    """``execute``'s callback shape drives the modal unchanged."""
    body = fx.body_for(banks.Kind.HYPERPRESET, "Invented", seed=0)
    device = _Device(m.from_words(body))
    target = hypersend.SendTarget(
        index=0, body=body, name="Invented", source_label="H-RAM"
    )
    app = Host(1)
    async with app.run_test() as pilot:
        await pilot.pause()
        progress = app.screen_ref
        assert progress is not None
        outcome = hypersend.execute(
            device,
            [target],
            directory=str(tmp_path),
            progress=progress.update_progress,
        )
        await pilot.pause()
        counts = _counts(app)
        assert "read 1/1" in counts
        assert "safety copied 1/1" in counts
        assert "written 1/1 · 0 failed" in counts

        progress.set_outcome(outcome)
        await pilot.pause()
        assert outcome.sent == (0,)
        assert "sent: H-RAM 000" in _state(app)


async def test_cancel_sets_the_event_without_hiding_the_modal() -> None:
    app = Host(2)
    async with app.run_test() as pilot:
        await pilot.pause()
        progress = app.screen_ref
        assert progress is not None
        assert not progress.cancel.is_set()

        await pilot.press("x")
        await pilot.pause()
        assert not app.touched
        assert not progress.cancel.is_set()

        await pilot.press("escape")
        await pilot.pause()
        assert progress.cancel.is_set()
        assert app.screen is progress
        assert "cancelling…" in _counts(app)

        # A second request does not clear the event or dismiss the dialog.
        await pilot.press("q")
        await pilot.pause()
        assert progress.cancel.is_set()
        assert app.screen is progress


def test_on_key_stops_every_key() -> None:
    screen = HyperSendProgressScreen(1)
    for key in ("enter", "down", "x", "l"):
        event = FakeKey(key)
        screen.on_key(event)
        assert event.stopped
        assert not screen.cancel.is_set()


def test_on_key_escape_requests_cancel() -> None:
    screen = HyperSendProgressScreen(1)
    event = FakeKey("escape")
    screen.on_key(event)
    assert event.stopped
    assert screen.cancel.is_set()
