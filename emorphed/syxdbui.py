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
run the device sweep in a worker, and app-owned send and preview workers.
Auto-preview stays off so moving the cursor never sends MIDI.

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
from emorphed.screens import KeyHints, ReportScreen
from emorphed.text import escape
from emu import importer
from emu import syxdb as libdb
from vinsynlib.ui.confirm import ConfirmScreen
from vinsynlib.ui.library import KEY_HINTS as _SHARED_HINTS
from vinsynlib.ui.library import LibraryScreen, SourceRow

__all__ = ["LIBRARY_HINTS", "EmuLibraryScreen"]

#: The library's own key legend. It is the shared screen's list -- the
#: bindings are the shared screen's -- less ``a auto-preview``, which this
#: build refuses with a sentence. Advertising a key that only says "no"
#: would be worse than leaving it out (the same rule the application's
#: legend follows), and the refusal still names itself when pressed.
LIBRARY_HINTS: tuple[str, ...] = tuple(
    # `i` opens the load mapping for every visible row, not the cursor
    # row. Saying so in the legend is the one place a user reads before
    # the mapping (and the bank's 128-slot capacity) surprises them.
    "i load into P-RAM" if block == "i send" else block
    for block in _SHARED_HINTS
    if block != "a auto-preview"
)


def _skip_sentence(decision: Any) -> str:
    """One skipped row: where it was going, what it was called, why it went.

    ``decision.row`` is the incoming record when the walk had it; a
    decision made without one (a bare :func:`apply_policy` call) falls back
    to naming the stored row that matched, which is the only thing known
    then. Names are escaped: a library name is user data and the report is
    markup.
    """
    reason = str(getattr(decision, "reason", "") or "skipped")
    row = getattr(decision, "row", None)
    if row is None:
        existing = getattr(
            getattr(getattr(decision, "match", None), "row", None), "name", ""
        )
        return reason + (
            f" (duplicate of {escape(existing)})" if existing else ""
        )
    kind = str(getattr(row, "kind", "") or "")
    slot = getattr(row, "slot", None)
    where = kind if slot is None else f"{kind} {slot}"
    name = str(getattr(row, "name", "") or "")
    return (
        f"{where} {escape(name)!r}: {reason}" if name else f"{where}: {reason}"
    )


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

        # Never inherit a persisted cursor-triggered load.
        self._auto_preview = False

    def on_mount(self) -> None:
        super().on_mount()
        # The legend rides inside the dialog, under the status line: the
        # screen fills the terminal, so a sibling of the dialog would be
        # laid out below it and never seen. The table's ``1fr`` gives up
        # the rows instead.
        self.query_one("#library-dialog").mount(
            KeyHints(LIBRARY_HINTS, id="library-hints")
        )

    # --- preview ------------------------------------------------------------

    def action_preview(self) -> None:
        request = getattr(self.app, "request_library_preview", None)
        if request is None:
            self.say(
                "preview needs the emorphed application, not a bare screen",
                refused=True,
            )
            return
        request(self)

    def preview_source(self) -> tuple[bytes, str] | None:
        record = self._cursor_record()
        if record is None:
            return None
        return bytes(record.record), str(record.kind)

    def preview_refusal(self) -> str | None:
        # EditGate.refuse takes no action label, unlike the shared helper.
        if self._write_gate is None:
            return "no write gate: the application did not pass one"
        refusal: str | None = self._write_gate.refuse()
        return refusal

    def play_after_load(self) -> bool:
        return bool(self._auto_play)

    def show_preview_result(self, result: Any) -> None:
        self._say_preview_result(result)

    def action_toggle_auto_preview(self) -> None:
        self.say(
            "auto-preview would send MIDI on cursor movement; "
            "press l to preview",
            refused=True,
        )

    action_toggle_autopreview = action_toggle_auto_preview

    # --- the run's report ---------------------------------------------------

    def report_import_run(
        self,
        run: Any,
        *,
        verb: str,
        inserted: int,
        stopped: bool,
        tail: str,
    ) -> None:
        """The run's counts and its skipped rows, in a modal (not a line).

        Every finished import or capture reports here, including one that
        skipped nothing: the report is the run's own account, and a report
        that appears only sometimes is one the user cannot rely on. A
        status line can hold "skipped 12" and nothing else; the library
        screen has the height for the list, so a run that skipped or asked
        about anything says *which* programs and why, under the same
        counts.
        """
        skipped = list(getattr(run, "skipped", ()))
        asked = list(getattr(run, "asked", ()))
        if self.app.screen is not self:
            # The library closed while the run was finishing; the counts
            # are already on the status line of a screen nobody is on.
            return
        lines = [f"{verb} {inserted} row(s), skipped {len(skipped)}{tail}"]
        if asked:
            lines.append(f"asked about {len(asked)} duplicate(s)")
        if skipped:
            lines.append("")
            lines.append("skipped:")
            lines.extend(
                f"  {_skip_sentence(decision)}" for decision in skipped
            )
        if stopped:
            lines.append("")
            lines.append("the run was stopped before its last row")
        title = "Capture report" if verb == "captured" else "Import report"
        self.app.push_screen(ReportScreen(title, "\n".join(lines)))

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
