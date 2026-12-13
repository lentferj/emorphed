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

"""emorphed's thin layer over the shared library screen.

Browsing, search, annotations, duplicate policy, the keep/revert ledger,
dedupe, erase and close are the shared screen's. This subclass adds only the
project's entry points -- a file picker that hands rows back through the
public ``stage_import`` seam, a capture action that asks the application to
run the device sweep in a worker, and a send whose write flow the
application owns (``send_handler``, wired in :mod:`emorphed.app`) -- plus
honest refusals for the preview and audition hardware features this build
does not have.

The capture source is a :class:`~emorphed.syxdblib.StagedCaptureSource`: by
the time the shared ``action_capture`` runs, the MIDI work has already
happened in the app's worker and this screen only walks the frozen result.
The send is the same split: the shared screen freezes the visible rows into
a bank, and the app plans, backs up, writes and reads back.
"""

from __future__ import annotations

import contextlib
import os
from typing import Any

from emorphed.picker import FilePickerScreen
from emorphed.text import escape
from emu import importer
from emu import syxdb as libdb
from vinsynlib.ui.confirm import ConfirmScreen
from vinsynlib.ui.library import LibraryScreen, SourceRow

__all__ = ["EmuLibraryScreen"]


def _label(record: importer.ImportedRecord, fmt: str) -> str:
    if record.segment_ordinal is not None:
        return f"FORM {record.segment_ordinal} / {record.slot.region.id}"
    if fmt == "sqs":
        return f"unassigned / {record.slot.region.id}"
    return record.slot.region.id


def _rows(source: importer.ImportSource, path: str) -> list[SourceRow]:
    rows: list[SourceRow] = []
    for record in source.records:
        name = libdb.CODEC.name(record.body, record.slot.kind).rstrip()
        rows.append(
            SourceRow(
                name,
                record.body,
                record.slot.kind,
                slot=record.slot.number,
                source_kind=source.format,
                source_label=_label(record, source.format),
                source_path=path,
            )
        )
    return rows


class EmuLibraryScreen(LibraryScreen):
    """The shared browser with a file picker and an asynchronous capture."""

    def __init__(
        self,
        *args: Any,
        import_settings: Any = None,
        import_path: str | None = None,
        region_id: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._import_settings = import_settings
        self._import_path = import_path
        self._region_id = region_id
        self._picker_open = False
        self._import_request: object | None = None

    # --- honest refusals ----------------------------------------------------

    def _unavailable(self, what: str) -> None:
        self.say(
            f"{what} is not offered here: this build previews and auditions "
            f"nothing, and sending a record is the only write it has",
            refused=True,
        )

    def action_preview(self) -> None:
        self._unavailable("previewing a record")

    def action_toggle_auto_preview(self) -> None:
        self._unavailable("auto-preview")

    def action_toggle_auto_play(self) -> None:
        self._unavailable("auto-play")

    # --- file import --------------------------------------------------------

    def action_import(self) -> None:
        """Push a picker; the shared screen allows a pending source."""
        busy = self.refuse_if_busy()
        if busy is not None:
            self.say(busy, refused=True)
            return
        if self._picker_open:
            self.say("a file picker is already open", refused=True)
            return
        self._picker_open = True
        token = object()
        self._import_request = token
        start = self._start_folder()
        self.say("choose a file to import…")
        self.app.push_screen(
            FilePickerScreen(start),
            lambda path: self._picked(path, token),
        )

    def _start_folder(self) -> str | None:
        path = self._import_path
        settings = self._import_settings
        if settings is None or path is None:
            return None
        try:
            return str(settings.load_ui_str("import_dir", path))
        except Exception:
            return None

    def _picked(self, path: str | None, token: object) -> None:
        if self._import_request is not token or not self.is_mounted:
            return
        self._import_request = None
        self._picker_open = False
        if path is None:
            self.stage_import()  # the shared spelling for "cancelled"
            return
        try:
            source = importer.read_import(path)
        except (OSError, ValueError) as exc:
            self.stage_import(error=escape(str(exc)))
            return
        self._remember_folder(path)
        rows = _rows(source, path)
        if not rows:
            reason = (
                f"{path}: no native preset, hyperpreset or midimap records"
            )
            if source.issues:
                first = source.issues[0]
                reason += f" ({len(source.issues)} issue(s), first: "
                reason += f"{first.location}: {first.detail})"
            self.stage_import(error=escape(reason))
            return
        if source.issues:
            self._ask_partial(source, rows)
            return
        self.stage_import(rows)

    def _ask_partial(
        self, source: importer.ImportSource, rows: list[SourceRow]
    ) -> None:
        text = (
            f"{len(rows)} usable record(s) and {len(source.issues)} "
            f"issue(s) in this file. Import the valid subset?"
        )
        self.app.push_screen(
            ConfirmScreen(text),
            lambda yes: (
                self.stage_import(rows) if yes else self.stage_import()
            ),
        )

    def _remember_folder(self, path: str) -> None:
        settings = self._import_settings
        target = self._import_path
        if settings is None or target is None:
            return
        # A read-only config directory costs the remembered folder and
        # nothing else; forgetting it beats refusing the import.
        with contextlib.suppress(OSError):
            settings.save_ui_state("import_dir", os.path.dirname(path), target)

    # --- capture ------------------------------------------------------------

    def action_capture(self) -> None:
        """Ask the application to read the frozen region in a worker."""
        app: Any = self.app
        request = getattr(app, "request_library_capture", None)
        if request is None:
            self.say(
                "capture needs the emorphed application, not a bare screen",
                refused=True,
            )
            return
        request(self)

    def capture_staged(self) -> None:
        """Re-enter the shared capture walk over the staged, read result."""
        super().action_capture()

    @property
    def region_id(self) -> str:
        """The region frozen when the library opened."""
        return self._region_id
