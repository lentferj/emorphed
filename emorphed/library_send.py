# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.
#
# emorphed is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.

"""The modal a library send owns: progress, with a cancel that waits.

A send is the one destructive preset operation in this build. It writes
one frame, reads the slot back, and moves to the next; the screen must say
so and let the user stop after the slot in flight. This widget does no MIDI
and touches no database: it holds the cancellation event the worker checks
between writes, and it refuses to disappear until the worker says the sweep
has ended, exactly as the capture modal does.

**It owns every key it sees.** Nothing underneath may act while a write is
in flight: ``q`` is "cancel", not "quit", and ``enter`` does not re-open a
record.
"""

from __future__ import annotations

import threading
from typing import Any, ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, Static

__all__ = ["SendProgressScreen"]


class SendProgressScreen(ModalScreen[None]):
    """Progress for one preset send, and a cooperative cancel."""

    DEFAULT_CSS = """
    SendProgressScreen { align: center middle; background: $surface; }
    SendProgressScreen > Vertical {
        width: 70%; height: 12; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    SendProgressScreen .hint { color: $text-muted; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "request_cancel", "Cancel"),
        Binding("q", "request_cancel", "Cancel"),
    ]

    def __init__(self, planned: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        #: The send's cooperative stop. The worker checks it between
        #: writes; it never closes a port underneath a frame.
        self.cancel = threading.Event()
        self._planned = planned
        #: One counter per phase the send runs in: the safety read, the
        #: safety copy and the write loop. All three stay on screen, so a
        #: finished phase does not erase the evidence it finished.
        self._done = {"reading": 0, "copying": 0, "writing": 0}
        self._failures = 0
        self._cancelling = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("", id="send-title")
            yield Static("", id="send-counts")
            yield Static(
                "replaces the stored preset · esc/q cancel after this slot",
                id="send-hint",
                classes="hint",
            )

    def on_mount(self) -> None:
        self.query_one("#send-title", Label).update(
            f"Writing {self._planned} preset(s) to RAM"
        )
        self._show()

    def _show(self) -> None:
        state = " · cancelling…" if self._cancelling else ""
        done = self._done
        self.query_one("#send-counts", Static).update(
            f"read {done['reading']}/{self._planned} · "
            f"safety copied {done['copying']}/{self._planned}\n"
            f"written {done['writing']}/{self._planned} · "
            f"{self._failures} failed{state}"
        )

    def update_progress(
        self,
        attempted: int,
        *,
        failures: int = 0,
        phase: str = "writing",
    ) -> None:
        """The worker's main-thread report after each slot's step."""
        if phase in self._done:
            self._done[phase] = attempted
        self._failures = failures
        self._show()

    def action_request_cancel(self) -> None:
        """Ask the worker to stop; stay mounted until it actually does."""
        self._cancelling = True
        self.cancel.set()
        self._show()

    def on_key(self, event: Any) -> None:
        """Stop every key the screen below would otherwise act on."""
        event.stop()
        if event.key in ("escape", "q"):
            self.action_request_cancel()
