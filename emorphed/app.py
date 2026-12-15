# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# The key-hint legend is ported from the sibling rxved and p2ked projects,
# which port it from s3ked, eosed and k2kremote:
#   Copyright (C) 2026  rxved / p2ked / s3ked / eosed / k2kremote
#   contributors                                     - GPL-2.0-or-later
#
# emorphed is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software
# Foundation, either version 2 of the License, or (at your option) any later
# version.
#
# emorphed is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.

"""``emorphed`` -- a terminal browser for the E-mu Morpheus.

Two panes: regions on the left, that region's contents on the right.

Four rules, each about not lying to the user:

**Moving the cursor never sends anything.** Selecting a preset changes
what the instrument plays. Selection is bound to Enter and nothing else,
and a test enforces it.

**Reading names makes no sound, and costs one message.** This instrument
has a Preset List Request that returns every name in the order it shows
them -- and the same for hyperpresets and midimaps. None of the sibling
instruments can do that, which is why `r` here reads a whole kind at once
rather than walking it.

**A preset index is not a program number.** The index is what System
Exclusive addresses; a Program Map decides what program change reaches a
preset, and for ROM or card presets there may be no program number at all
until a map gives one. The status line says which it used whenever it
sends one.

**Two of the seven regions need a card.** A request for one with no card
fitted is ignored outright -- not refused, ignored -- so those regions are
marked and a read of them that comes back empty is reported as "no card"
rather than as a fault.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable, Header, Static
from textual.worker import get_current_worker

from emorphed import edit as edmod
from emorphed.library_capture import CaptureProgressScreen
from emorphed.library_preview import EmuLibraryPreviewer, PreviewSession
from emorphed.library_send import SendProgressScreen
from emorphed.loadui import LoadFenceScreen, LoadMapScreen, MappingChoice
from emorphed.midimapui import MidimapEditScreen
from emorphed.picker import FilePickerScreen
from emorphed.scan import SCAN_OFFER, ScanOfferScreen, ScanScreen
from emorphed.screens import (
    KEY_HINTS,
    DeviceBackupRequest,
    DeviceBackupScreen,
    HyperSendProgressScreen,
    KeyHints,
    MidimapPickerScreen,
    MultiSelectResult,
    MultiSelectScreen,
    PresetPickerScreen,
    PreviewProgressScreen,
    PromptScreen,
    ReportScreen,
    StartupProgressScreen,
)
from emorphed.syxdblib import (
    SlotNote,
    StagedCaptureSource,
    failure_pairs,
)
from emorphed.syxdbui import EmuLibraryScreen
from emorphed.text import literal
from emu import backup as bkmod
from emu import (
    banks,
    fileload,
    hypersend,
    importer,
    loadplan,
    presetsend,
    records,
)
from emu import capture as capmod
from emu import catalog as cat
from emu import config as cfgmod
from emu import favorites as favmod
from emu import livenames as _livenames
from emu import messages as msg
from emu import midimap as mm
from emu import syxdb as libdb
from emu.config import UNSET
from emu.device import Device
from emu.favorites import Favorite, Favorites
from emu.loadplan import Destination, SourceItem
from vinsynlib.build import build_of
from vinsynlib.cli import add_common_arguments, make_parser, validate_common
from vinsynlib.keys import wrap_blocks as _wrap_blocks
from vinsynlib.ui.confirm import ConfirmScreen
from vinsynlib.ui.library import PREVIEW_FAILED, CaptureItem, PreviewResult
from vinsynlib.ui.modals import ChoiceScreen, RatingFilter, RatingFilterScreen
from vinsynlib.ui.work import QUIET_BRIDGE_ERRORS, BusyGate, close_when_idle
from vinsynlib.undo import Record, UndoLog

__all__ = ["KEY_HINTS", "EmorphedApp", "build_parser", "main", "wrap_blocks"]

_SEP = " · "

#: What `v` steps through. The same three the sibling rxved and p2ked use,
#: so the key means the same thing across these projects.
VIEW_ALL = "all"
VIEW_BANK_FAVOURITES = "bank-favourites"
VIEW_ALL_FAVOURITES = "all-favourites"
VIEW_CYCLE = (VIEW_ALL, VIEW_BANK_FAVOURITES, VIEW_ALL_FAVOURITES)
#: The unit's own default preset: factory location 127 in ROM, the
#: manual's ``-defPreset-`` (p.139 "Starting from Scratch"; listed as 127
#: on p.162). Its words are read from the unit, never embedded here.
DEFAULT_PRESET_INDEX = banks.region("P-ROM").first + 127

DEVICE_BACKUP_REGIONS: tuple[tuple[str, str], ...] = (
    ("P-RAM", "RAM presets (128)"),
    ("H-RAM", "RAM hyperpresets (128)"),
    ("M-RAM", "RAM midimaps (16)"),
    ("P-CARD", "Card presets (128)"),
    ("H-CARD", "Card hyperpresets (128)"),
    ("M-CARD", "Card midimaps (16)"),
)

VIEW_LABELS = {
    VIEW_ALL: "all slots",
    VIEW_BANK_FAVOURITES: "favourites in this bank",
    VIEW_ALL_FAVOURITES: "every favourite, all banks",
}


def wrap_blocks(blocks: Sequence[str], width: int, sep: str = _SEP) -> str:
    """Pack hints into lines no wider than ``width``.

    Re-exported from :func:`vinsynlib.keys.wrap_blocks`, which every tool
    in this family now uses. Kept as a name because it is part of this
    module's published surface.
    """
    return _wrap_blocks(blocks, width, sep)


#: Family quiet set plus this instrument's own bridge errors.
_BRIDGE_ERRORS: tuple[type[BaseException], ...] = (
    *QUIET_BRIDGE_ERRORS,
    ValueError,
    LookupError,
    RuntimeError,
    SystemError,
)


#: A RAM region and the card region whose records map onto its slots, with
#: the noun the interface uses for that kind. Only one side of each pair may
#: be restored at a time.
_RESTORE_SOURCE_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("P-RAM", "P-CARD", "preset"),
    ("H-RAM", "H-CARD", "hyperpreset"),
    ("M-RAM", "M-CARD", "midimap"),
)


@dataclass(frozen=True)
class FavouriteChange:
    bank_id: str
    number: int
    was_favourite: bool


@dataclass(frozen=True)
class RatingChange:
    bank_id: str
    number: int
    was_rating: int


@dataclass
class TagNoteChange:
    bank_id: str
    number: int
    field: str = "tags"
    old: str | None = None
    old_text: str | None = None
    text: str | None = None
    value: str | None = None

    def __post_init__(self) -> None:
        if self.old_text is None and self.old is not None:
            object.__setattr__(self, "old_text", self.old)
        if self.old is None and self.old_text is not None:
            object.__setattr__(self, "old", self.old_text)
        if self.text is None:
            object.__setattr__(self, "text", self.old_text)
        if self.value is None:
            object.__setattr__(self, "value", self.old_text)


@dataclass(frozen=True)
class ParamChange:
    offset: int
    old: int
    new: int


@dataclass(frozen=True)
class NameChange:
    """One midimap name write: twelve parameters (offsets 0-11).

    Carried as a single undo record so that one `z` restores the
    whole previous name; a per-character record would leave the
    other eleven characters behind. The old and new texts are the
    names before and after, each already padded to twelve chars.
    """

    old_text: str
    new_text: str


@dataclass(frozen=True)
class ChannelPresetChange:
    """One channel preset write: the bank word and the program word.

    Carried as a single undo record so that one `z` restores both
    words together. Only the previous pair is needed for undo.
    """

    channel: int
    old_bank: int
    old_number: int


@dataclass(frozen=True)
class MidimapChange:
    """One whole-map store: the location and the words it held before."""

    index: int
    words: tuple[int, ...]


@dataclass(frozen=True)
class PresetChange:
    """One preset write: the RAM slot and the words it held before.

    A library send of several presets pushes one of these per agreed
    write, so ``z`` reverses the newest send one slot at a time and ``Z``
    reverses the rest.
    """

    index: int
    words: tuple[int, ...]


@dataclass(frozen=True)
class HyperpresetChange:
    """One hyperpreset write: the H-RAM slot and the words it held before.

    The same shape as :class:`PresetChange`, for the other region that has a
    stored-data write message. A hyperpreset send pushes one of these per
    agreed write; ``z`` puts the 237 words back through the same safety-copy
    and read-back fence the send used. No hardware claim is made here: the
    frame is transcribed and the fence is synthetic.
    """

    index: int
    words: tuple[int, ...]


class _ChangesView(list[Any]):
    def __init__(self, log: UndoLog, changes: list[Any]) -> None:
        super().__init__(changes)
        self._log = log

    def append(self, change: object) -> None:
        label = _change_label(change)
        self._log.push(Record(label, change))
        super().append(change)


def _change_label(change: object) -> str:  # noqa: PLR0911
    if isinstance(change, FavouriteChange):
        return "favourite"
    if isinstance(change, RatingChange):
        return "rating"
    if isinstance(change, TagNoteChange):
        field = getattr(change, "field", "tags")
        return "note" if field == "note" else "tags"
    if isinstance(change, ParamChange):
        return "parameter"
    if isinstance(change, NameChange):
        return "name"
    if isinstance(change, ChannelPresetChange):
        return "channel preset"
    if isinstance(change, MidimapChange):
        return "midimap"
    if isinstance(change, PresetChange):
        return "preset"
    if isinstance(change, HyperpresetChange):
        return "hyperpreset"
    return "change"


def _hyper_ram_label(index: int) -> str:
    """One H-RAM index as the interface names it: ``H-RAM 003``."""
    number = index - banks.region("H-RAM").first
    return f"H-RAM {number:03d}"


def _hyper_labels(indexes: Sequence[int]) -> str:
    """Every index named once, in the order given."""
    unique = dict.fromkeys(indexes)
    return ", ".join(_hyper_ram_label(index) for index in unique)


def _hyper_labels_bounded(indexes: Sequence[int]) -> str:
    """Indexes named compactly but without hiding any slot.

    Short consecutive runs are listed in full; a run of four or more
    is one unambiguous range with its count, ``H-RAM 004-H-RAM 010
    (7 slots)``, never a bare count.
    """
    ordered = sorted(dict.fromkeys(indexes))
    if not ordered:
        return ""
    runs: list[tuple[int, int]] = []
    first = previous = ordered[0]
    for index in ordered[1:]:
        if index == previous + 1:
            previous = index
            continue
        runs.append((first, previous))
        first = previous = index
    runs.append((first, previous))
    parts: list[str] = []
    for first, last in runs:
        if last - first < 3:
            parts.append(
                ", ".join(
                    _hyper_ram_label(index) for index in range(first, last + 1)
                )
            )
        else:
            parts.append(
                f"{_hyper_ram_label(first)}-{_hyper_ram_label(last)} "
                f"({last - first + 1} slots)"
            )
    return ", ".join(parts)


def _uncertain_without_failure(
    outcome: hypersend.SendOutcome,
) -> tuple[int, ...]:
    """Uncertain indexes the failures do not already name."""
    failed = {failure.index for failure in outcome.failures}
    return tuple(
        index
        for index in dict.fromkeys(outcome.uncertain)
        if index not in failed
    )


def _hyperpreset_failure_lines(
    outcome: hypersend.SendOutcome, *, bounded: bool
) -> list[str]:
    """One line per failed slot, its reason rendered literally."""
    lines: list[str] = []
    for failure in outcome.failures:
        kind = "uncertain" if failure.uncertain else "failed"
        lines.append(
            f"{_hyper_ram_label(failure.index)} {kind}: "
            f"{literal(failure.reason or kind)}"
        )
    extra = _uncertain_without_failure(outcome)
    if extra:
        named = (
            _hyper_labels_bounded(extra) if bounded else _hyper_labels(extra)
        )
        lines.append(f"uncertain: {named}")
    return lines


def _hyperpreset_headline_parts(
    outcome: hypersend.SendOutcome,
) -> list[str]:
    """The counts that open both the status line and the report."""
    parts = [f"restored {len(outcome.sent)} H-RAM hyperpreset(s)"]
    if outcome.failures:
        word = (
            "uncertain"
            if any(failure.uncertain for failure in outcome.failures)
            else "failed"
        )
        parts.append(f"{len(outcome.failures)} {word}")
    elif outcome.uncertain:
        parts.append(f"{len(outcome.uncertain)} uncertain")
    unattempted = len(dict.fromkeys(outcome.unattempted))
    if unattempted:
        parts.append(f"{unattempted} unattempted")
    if outcome.cancelled:
        parts.append("cancelled")
    return parts


def _hyperpreset_restore_sentence(
    outcome: hypersend.SendOutcome,
) -> str:
    """The persistent status line for one hyperpreset restore.

    Counts alone are not a recovery path: the line also names each
    failed slot and its reason, the unattempted slots, and where the
    safety copies are -- even when nothing was sent, so no undo entry
    carries that information instead.
    """
    unattempted = tuple(dict.fromkeys(outcome.unattempted))
    sentence = ", ".join(_hyperpreset_headline_parts(outcome))
    details = _hyperpreset_failure_lines(outcome, bounded=True)
    if unattempted:
        details.append(f"unattempted {_hyper_labels_bounded(unattempted)}")
    if outcome.backup_dir:
        details.append(f"safety copies in {literal(outcome.backup_dir)}")
    if outcome.sent:
        details.append("z undoes")
    if details:
        sentence += "; " + "; ".join(details)
    return sentence


def _hyperpreset_restore_report(
    outcome: hypersend.SendOutcome,
) -> str:
    """The full account behind the status line, for a ReportScreen.

    Unlike the one-line status, this names every unattempted slot in
    full, so a long bounded range there stays recoverable slot by
    slot. Unattempted slots are never called uncertain: only a slot a
    write was attempted on and not read back agreeing earns that word.
    """
    lines = [", ".join(_hyperpreset_headline_parts(outcome))]
    if outcome.sent:
        lines.append(f"sent: {_hyper_labels(outcome.sent)}")
    lines.extend(_hyperpreset_failure_lines(outcome, bounded=False))
    unattempted = tuple(dict.fromkeys(outcome.unattempted))
    if unattempted:
        lines.append(f"unattempted: {_hyper_labels(unattempted)}")
    if outcome.cancelled:
        lines.append("cancelled: the sweep stopped where it was")
    if outcome.backup_dir:
        lines.append(f"safety copies in {literal(outcome.backup_dir)}")
    else:
        lines.append("safety copies: none were written")
    if outcome.sent:
        lines.append("agreed writes can be undone with z")
    return "\n".join(lines)


Change = FavouriteChange | RatingChange | TagNoteChange


class EmorphedApp(App[None]):
    """The browser."""

    CSS = """
    Screen { layers: base; }
    #panes { height: 1fr; }
    /* Sized to its content. A fixed width does not truncate the end
       of a label -- the table scrolls sideways and clips the
       *start*, so a bank reads as nonsense rather than as narrow. */
    #bank-table {
        width: auto; min-width: 20; max-width: 52;
        border-right: solid $panel;
    }
    #slot-table { width: 1fr; }
    DataTable { height: 1fr; }
    #detail { height: 3; padding: 0 1; border-top: solid $panel; }
    #status { height: 1; background: $boost; color: $text; padding: 0 1; }
    /* The ID is repeated or the rule never paints: an ID selector outranks
       a class, so a bare ``.refused`` was dead CSS and every refusal drew in
       the same grey as a success. Red and bold, the sibling rxved's shape, so
       a locked write gate is legible at a glance. */
    #status.refused {
        background: $error;
        color: $text;
        text-style: bold;
    }
    """

    BINDINGS = [
        # Enter is NOT bound here: a focused DataTable consumes it for its
        # own row selection, so it arrives as RowSelected instead.
        Binding("r", "read_names", "Read names"),
        Binding("S", "scan_device", "Scan device"),
        Binding("B", "device_backup", "Device backup"),
        Binding("s", "send_file", "Send file"),
        Binding("N", "init_slot", "Init slot"),
        Binding("ctrl+n", "init_bank", "Init bank"),
        Binding("left_square_bracket", "channel_down", "Channel -"),
        Binding("right_square_bracket", "channel_up", "Channel +"),
        Binding("c", "pick_channel", "Set channel"),
        Binding("d", "pick_device_id", "Set device ID"),
        Binding("f", "toggle_favorite", "Favourite"),
        # `v`, not the family's `F`: `f` writes the favourites database and
        # `F` does not, so the family's shift-pair left a write one slip away
        # from a read. `v` has no such twin. rxved and p2ked made the same
        # swap; the rename is declared in tests/test_conformance.py.
        Binding("v", "cycle_favorites", "Favourites view"),
        Binding("t", "edit_tags", "Tags"),
        Binding("n", "edit_note", "Note"),
        Binding("asterisk", "edit_rating", "Rating"),
        Binding("V", "rating_filter", "Rating filter"),
        Binding("z", "undo", "Undo"),
        Binding("Z", "undo_all", "Undo all"),
        Binding("w", "toggle_write_gate", "Write gate"),
        Binding("m", "midimap_edit", "Midimap edit"),
        Binding("delete", "reset_midimap", "Reset midimap"),
        Binding("slash", "search", "Search"),
        Binding("i", "device_info", "Device"),
        Binding("question_mark", "help", "Help"),
        Binding("tab", "switch_pane", "Switch pane"),
        Binding("q", "quit", "Quit"),
        Binding("k", "cycle_kind", "Kind view"),
        Binding("L", "open_library", "Library"),
    ]

    def __init__(  # noqa: PLR0913, PLR0915
        self,
        device: Device,
        *,
        catalog: cat.Catalog | None = None,
        favorites: Favorites | None = None,
        config_path: str | None = None,
        live_names_path: str | None = None,
        demo: bool = False,
        offer_scan: bool = False,
        allow_write: bool = False,
        verify_catalog_at_startup: bool = False,
        library_path: str | None = None,
        library_store: Any = None,
        favorites_explicit: bool = True,
    ) -> None:
        super().__init__()
        #: Everything ``z`` can reverse, in the order it happened. Made
        #: first in ``__init__`` because a watcher can fire before the
        #: constructor has finished -- the undo log has to be there first.
        self._busy_gate = BusyGate()
        self._exchange = threading.Lock()
        self._undo_log = UndoLog(gate_hook=self._undo_gate)
        self.device = device
        self.catalog = catalog if catalog is not None else cat.empty()
        #: Injected, never opened here, so a test cannot write into the
        #: user's real database.
        self.favorites = favorites
        #: Where the send channel is remembered. Injected and None
        #: in tests, so a test cannot drop a config into the
        #: working directory.
        self._config_path = config_path
        #: Where names read off the unit are kept between runs.
        self._live_names_path = live_names_path
        #: Whether this is the demo device. The demo invents its names, so a
        #: scan of it must never be written to the real catalog.
        self._demo = demo
        #: Whether to offer a scan when there is no catalog at all. Set by
        #: the entrypoint; off by default so a test never gets a modal it
        #: did not ask for.
        self._offer_scan = offer_scan
        #: Starting state for the write gate.
        self._allow_write = allow_write
        #: Whether to re-read every kind's names once, quietly, after the
        #: first frame. The catalog on disk is a cache that painted the
        #: window; this corrects it from the unit. Off by default so a test
        #: never starts a background read it did not ask for.
        self._verify_catalog_at_startup = verify_catalog_at_startup
        #: The sysex library: an injected store is borrowed and never
        #: closed here; one this app opens is owned and closed at exit.
        self._library_store = library_store
        self._library_path = library_path
        self._library_owned = False
        self._library_shut = False
        self._library_screen: EmuLibraryScreen | None = None
        #: The load-mapping session in flight. A token, not a screen: the
        #: library and a file send both run this pipeline, and a stale
        #: callback must be refused whoever started it.
        self._map_owner: object | None = None
        self._library_previewer: EmuLibraryPreviewer | None = None
        self._library_preview_session: PreviewSession | None = None
        #: Set at quit: stops a preview's snapshot and load between
        #: parameters so the exchange is not held for a silent unit.
        self._preview_cancel = threading.Event()
        #: Whether a preview worker holds the exchange right now.
        self._preview_running = False
        #: The modal a running preview is showing, so quit can cancel it and
        #: the finishing worker can pop exactly that screen.
        self._preview_progress: PreviewProgressScreen | None = None
        #: The startup name check in flight, and the token its screen
        #: belongs to; it owns the exchange until it retires.
        self._startup_progress: StartupProgressScreen | None = None
        self._startup_token: object | None = None
        #: Set at quit when the preview buffer could not be restored;
        #: ``main`` prints it once the terminal is handed back.
        self._quit_notice: str | None = None
        self._library_source: StagedCaptureSource | None = None
        self._library_selection: tuple[banks.Slot, ...] | None = None
        #: Whether the favourites store was named explicitly. A demo run
        #: with only the default store must not copy real annotations.
        self._favorites_explicit = favorites_explicit
        self._library_token: object | None = None
        self._capture_cancels: set[threading.Event] = set()
        #: The device-backup capture in flight, if any.
        self._device_backup_token: object | None = None
        #: The same shape for a library send: one token for the run in
        #: flight, one cancellation event per progress modal.
        self._send_token: object | None = None
        self._send_cancels: set[threading.Event] = set()
        #: The currently open midimap editor screen, if any.
        self._edit_screen: MidimapEditScreen | None = None
        #: Whether a midimap backup has succeeded this session.
        self._midimap_backed_up = False
        #: Whether scratch edits have been made this session and not yet
        #: stored. Drives the close-time warning.
        self._midimap_unstored = False
        #: Raised by the scan modal's Cancel and checked between kinds.
        self._scan_cancel = threading.Event()
        self.view_mode = VIEW_ALL
        #: Which kind's view the right pane is currently showing. Cycles
        #: preset -> hyperpreset -> midimap on `k`. A pure read: it sends
        #: nothing to the unit.
        self.kind_view = banks.Kind.PRESET
        self._kind_view = self.kind_view
        self._bank_ids: list[str] = banks.region_ids()
        self._current_bank = self._bank_ids[0]
        self._current: list[banks.Slot] = []
        #: Busy gate replaces the old ``_busy`` flag / RLock pair. Thread-safe:
        #: the gate refuses on the main thread before a worker is spawned and
        #: tracks the exchange's in-progress state for an idle close.
        #: One exchange at a time, claimed on the main thread. The main
        #: thread takes it (non-blocking) before it spawns the worker and
        #: the worker always releases it in a ``finally``. The gate alone
        #: cannot carry this: entering the gate *clears* a refusal, so
        #: between reserving one and entering it for real a second action
        #: would find neither ``check()`` nor ``is_busy()`` set and start a
        #: second worker. ``_busy`` reads this claim as a third signal.
        self._filling = False
        #: IDs of @work(thread=True) workers currently running. Tracked so
        #: shutdown can wait for them instead of closing the bridge underneath.
        self._active_workers: set[int] = set()
        # Load persisted rating filter from ui-state.
        self.rating_filter: RatingFilter | None = None
        if self._config_path is not None:
            try:
                from emu import config as _cfg

                stars = _cfg.load_ui_int("rating_stars", self._config_path)
                at_least = _cfg.load_ui_bool(
                    "rating_at_least", self._config_path
                )
                if stars is not None:
                    self.rating_filter = RatingFilter(
                        stars=stars, at_least=bool(at_least)
                    )
            except Exception:
                self.rating_filter = None
                # The cache is best-effort; ignore a bad read.
                _ = None

        # Restore the persisted browser state: which region the left pane
        # was on, which row the right pane's cursor was on, and where both
        # cycling keys (`v` and `k`) stood. Loaded here, not in `on_mount`,
        # because the first `_fill` down there builds its rows out of
        # ``view_mode`` and ``_current_bank``; restoring anything later
        # would mean filling twice. Injected path only -- ``None`` means a
        # test that asked for silence and gets it.
        self._saved_slot_cursor: int | None = None
        if self._config_path is not None:
            try:
                from emu import config as _cfg

                saved_view = _cfg.load_ui_state("view_mode", self._config_path)
                # Never trust a stored value: a view this build renamed,
                # a kind it does not have, or a stale bank index is
                # ignored and the app opens on its defaults.
                if isinstance(saved_view, str) and saved_view in VIEW_CYCLE:
                    self.view_mode = saved_view
                saved_kind = _cfg.load_ui_state("kind_view", self._config_path)
                if (
                    isinstance(saved_kind, str)
                    and saved_kind in banks.Kind.ALL
                ):
                    self.kind_view = saved_kind
                    self._kind_view = saved_kind
                saved_bank = _cfg.load_ui_int("bank_index", self._config_path)
                if saved_bank is not None and 0 <= saved_bank < len(
                    self._bank_ids
                ):
                    self._current_bank = self._bank_ids[saved_bank]
                self._saved_slot_cursor = _cfg.load_ui_int(
                    "slot_cursor", self._config_path
                )
            except Exception:
                # The cache is best-effort; a bad read is a default
                # startup.
                self._saved_slot_cursor = None

    @property
    def _changes(self) -> list[Any]:
        return _ChangesView(
            self._undo_log, [r.payload for r in self._undo_log]
        )

    @_changes.setter
    def _changes(self, changes: list[Any]) -> None:
        self._undo_log.clear()
        for change in changes:
            self._push_change(change)

    def _push_change(self, change: object) -> None:
        self._undo_log.push(Record(_change_label(change), change))

    @property
    def _gate(self) -> edmod.EditGate:
        if getattr(self, "_write_gate", None) is None:
            self._write_gate = edmod.EditGate(armed=self._allow_write)
        return self._write_gate

    @property
    def _editor(self) -> edmod.MidimapEditor:
        if getattr(self, "_midimap_editor", None) is None:
            self._midimap_editor = edmod.MidimapEditor(gate=self._gate)
        return self._midimap_editor

    def _undo_gate(self) -> str | None:
        return "busy" if self._busy else None

    @property
    def _busy(self) -> bool:
        gate = getattr(self, "_busy_gate", None)
        exchange = getattr(self, "_exchange", None)
        return (
            (gate.check() is not None if gate else False)
            or (gate.is_busy() if gate else False)
            or (exchange.locked() if exchange else False)
        )

    def _wait_for_active_workers(self, timeout: float = 5.0) -> bool:
        """Wait up to ``timeout`` seconds for active workers to finish.

        Returns True if they all finished, False on timeout. Used at shutdown
        and by ``close()`` so the bridge is never closed underneath a live
        worker.
        """
        deadline = time.monotonic() + timeout
        while getattr(self, "_active_workers", None):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True

    def close(self) -> None:
        """Cancel library capture, wait for workers, then close the device.

        The cancellation event is set **before** the wait: one in-flight
        checked read is bounded by the bridge timeout plus one gap, which
        fits the existing five-second wait, so the force-close below is not
        reached in the normal case.
        """
        self._cancel_library_captures()
        self._cancel_library_sends()
        self._preview_cancel.set()
        with contextlib.suppress(Exception):
            if self._preview_progress is not None:
                self._preview_progress.cancel.set()
        self._wait_for_active_workers(5.0)
        self.close_library()
        device = getattr(self, "device", None)
        if device is not None and hasattr(device, "close"):
            with contextlib.suppress(Exception):
                device.close()

    def action_toggle_write_gate(self) -> None:
        self._gate.toggle()
        self.notify_status(self._gate.describe())

    # --- the sysex library --------------------------------------------------

    def _ensure_library(self) -> Any:
        """Open the library once, or return the cached store.

        A demo app with no explicit ``--db`` gets a throwaway store: invented
        captures must never populate the user's persistent library by
        accident. An explicit path is intentional even in demo.
        """
        if self._library_store is not None:
            return self._library_store
        path = self._library_path
        if path is None and self._demo:
            path = ":memory:"
        self._library_store = libdb.store(path)
        self._library_owned = True
        return self._library_store

    def close_library(self) -> None:
        """Close the store only when this app opened it; safe to call twice."""
        if self._library_shut:
            return
        if self._library_owned and self._library_store is not None:
            with contextlib.suppress(Exception):
                self._library_store.close()
        self._library_shut = True

    def on_unmount(self) -> None:
        """Close an owned library on every path out, not only ``close()``.

        ``close()`` above is never called by Textual itself, so relying on
        it alone would leave an app-owned store open whenever the app exits
        through its normal event loop -- ``run()``/``run_async()`` in
        production, or ``run_test()`` in a test -- rather than through that
        method. ``Unmount`` is dispatched to the app during its own
        ``_shutdown()``, which both of those paths go through, so this is
        the one hook that actually fires either way. ``close_library`` is
        idempotent, so an explicit earlier call (the CLI entrypoint's
        ``finally``) costs nothing extra here.
        """
        self.close_library()

    def action_open_library(self) -> None:
        """Open the shared library screen on the region selected now."""
        if self._library_screen is not None:
            self.notify_status("library already open", refused=True)
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        try:
            region = banks.region(self._current_bank)
            store = self._ensure_library()
        except Exception as exc:
            self.notify_status(f"library: {exc}", refused=True)
            return
        # Reuse the original snapshots if a restore was deferred or failed.
        # No directory is made here: the session creates its safety directory
        # when the first preview takes a snapshot, so merely browsing the
        # library never touches the backup tree.
        session = self._library_preview_session or PreviewSession()
        source = StagedCaptureSource(region.id)
        previewer = EmuLibraryPreviewer(
            lambda: self.device,
            self._gate,
            session,
            cancel=self._preview_cancel,
        )
        self._library_previewer = previewer
        self._library_preview_session = session
        screen = EmuLibraryScreen(
            store,
            favorites=favmod,
            write_gate=self._gate,
            previewer=previewer,
            send_handler=self.request_library_send,
            capture_source=source,
            ui_state_settings=cfgmod.settings(),
            ui_state_path=self._config_path,
            import_settings=cfgmod.settings(),
            import_path=self._config_path,
            region_id=region.id,
        )
        self._library_source = source
        self._library_selection = tuple(banks.slots(region.id))
        self._library_screen = screen
        self.push_screen(screen, self._library_closed)
        self.notify_status(
            f"library: {store.count()} record(s); capture reads {region.id}"
        )

    def _library_closed(self, _result: Any = None) -> None:
        session = self._library_preview_session
        # An in-flight first load may still be taking its snapshot.
        in_flight = self._exchange.locked()
        if session is not None and session.kinds():
            self._restore_library_preview(session)
        elif not in_flight:
            self._library_preview_session = None
        self._library_previewer = None
        self._library_screen = None
        self._map_owner = None
        self._library_source = None
        self._library_selection = None

    def _restore_library_preview(self, session: PreviewSession) -> None:
        # Every exit below that does not start the restore keeps the session:
        # it holds the pre-preview words, and the next close retries with it.
        self._library_preview_session = session
        refusal = self._gate.refuse()
        if refusal is not None:
            # The restore writes 278 parameters, so it is behind the gate
            # like every other write; a locked gate refuses it.
            self.notify_status(
                f"preview buffer NOT restored: {refusal}. Reopen the "
                "library, arm the gate and close it to restore",
                refused=True,
            )
            return
        if not self._exchange.acquire(blocking=False):
            if self._preview_running:
                sentence = (
                    "a preview is still running; the buffer is restored "
                    "when it finishes"
                )
            else:
                sentence = (
                    "busy: preview buffer restore deferred; it runs when "
                    "the library next closes"
                )
            self.notify_status(sentence, refused=True)
            return
        worker = self._library_restore_worker(session)
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _library_restore_worker(
        self, session: PreviewSession, *, report: bool = True
    ) -> list[str]:
        """Restore the preview buffers (thread); returns the problems.

        ``report`` says whether to put the outcome on the status line. Quit
        passes ``False``: the library screen may be on top, where the
        application's status bar is not reachable, and the caller awaits
        the returned list instead.
        """
        try:
            with self._busy_gate:
                errors = session.restore_all(self.device)
        except _BRIDGE_ERRORS as exc:
            errors = [f"preview restore failed: {exc}"]
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        if report:
            self.call_from_thread(
                self._finish_library_restore, session, errors
            )
        return errors

    async def _restore_preview_on_quit(self) -> None:
        """Put the preview buffer back before the application exits.

        Quitting with the library open, or with a restore deferred or
        failed, used to leave the unit's edit buffer as the last preview
        made it. The restore is a write, so it is behind the gate like the
        close-time one. The terminal is about to be given back, so anything
        that stops it -- a locked gate, a busy exchange, a failed read-back
        -- is recorded in :attr:`_quit_notice` for ``main`` to print.
        """
        session = self._library_preview_session
        if session is None or not session.kinds():
            return
        where = (
            f"the original words are in {session.directory}"
            if session.directory
            else "no safety copy was written"
        )
        refusal = self._gate.refuse()
        if refusal is not None:
            self._quit_notice = (
                f"preview buffer NOT restored: {refusal}; {where}"
            )
            return
        if not self._exchange.acquire(blocking=False):
            self._quit_notice = (
                f"preview buffer NOT restored: the unit was busy; {where}"
            )
            return
        self.notify("restoring the preview buffer before quitting...")
        worker = self._library_restore_worker(session, report=False)
        self._active_workers.add(id(worker))
        try:
            errors = cast(list[str], await worker.wait())
        except Exception as exc:  # WorkerFailed or an unexpected fault
            errors = [f"preview restore failed: {exc}"]
        finally:
            self._active_workers.discard(id(worker))
        if errors:
            self._quit_notice = (
                f"preview buffer NOT restored: {' '.join(errors)}; {where}"
            )
        else:
            self._library_preview_session = None

    def _finish_library_restore(
        self, session: PreviewSession, errors: list[str]
    ) -> None:
        # Keep the session on a failure: it still holds the pre-preview
        # words. Reopening the library reuses it, and the next close retries
        # the restore with them.
        if not errors and self._library_preview_session is session:
            self._library_preview_session = None
        if errors:
            self.notify_status(
                " ".join(errors)
                + "; reopen the library and close it to retry the restore",
                refused=True,
            )
        else:
            self.notify_status("preview buffers restored")

    def request_library_preview(self, screen: EmuLibraryScreen) -> None:
        if self._library_screen is not screen:
            self._say_on(
                screen, "this library is no longer the open one", refused=True
            )
            return
        if self._busy or self._preview_running:
            self._say_on(screen, "busy", refused=True)
            return
        refusal = screen.preview_refusal()
        if refusal is not None:
            self._say_on(screen, f"preview: {refusal}", refused=True)
            return
        source = screen.preview_source()
        if source is None:
            self._say_on(screen, "no record selected", refused=True)
            return
        previewer = self._library_previewer
        if previewer is None:
            self._say_on(screen, "preview: no previewer wired", refused=True)
            return
        play = screen.play_after_load()
        if not self._exchange.acquire(blocking=False):
            self._say_on(screen, "busy", refused=True)
            return
        progress = PreviewProgressScreen()
        self._preview_running = True
        self._preview_progress = progress
        try:
            self.push_screen(progress)
        except Exception:
            self._preview_running = False
            self._preview_progress = None
            self._exchange.release()
            raise
        worker = self._library_preview_worker(
            screen, previewer, *source, play, progress
        )
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _library_preview_worker(  # noqa: PLR0913, PLR0917
        self,
        screen: EmuLibraryScreen,
        previewer: EmuLibraryPreviewer,
        record: bytes,
        kind: str,
        play: bool,
        progress: PreviewProgressScreen,
    ) -> None:
        def report(phase: str, done: int, total: int) -> None:
            self.call_from_thread(
                self._preview_progress_update, phase, done, total
            )

        def notice(text: str) -> None:
            self.call_from_thread(self._preview_notice, text)

        try:
            with self._busy_gate:
                result = previewer.preview(
                    record,
                    kind,
                    play=play,
                    progress=report,
                    notice=notice,
                    cancel=progress.cancel,
                )
        except _BRIDGE_ERRORS as exc:
            result = PreviewResult(PREVIEW_FAILED, str(exc))
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        self.call_from_thread(
            self._finish_library_preview, screen, result, progress
        )

    def _preview_progress_update(
        self, phase: str, done: int, total: int
    ) -> None:
        screen = self.screen
        if isinstance(screen, PreviewProgressScreen):
            screen.set_progress(phase, done, total)

    def _preview_notice(self, text: str) -> None:
        screen = self.screen
        if isinstance(screen, PreviewProgressScreen):
            screen.set_notice(text)

    def _finish_library_preview(
        self,
        screen: EmuLibraryScreen,
        result: PreviewResult,
        progress: PreviewProgressScreen | None = None,
    ) -> None:
        self._preview_running = False
        if progress is not None and self._preview_progress is progress:
            self._preview_progress = None
        with contextlib.suppress(Exception):
            if progress is not None and self.screen is progress:
                self.pop_screen()
        if self._library_screen is screen:
            screen.show_preview_result(result)
        elif self._library_screen is None:
            # The library closed while the worker still held the exchange.
            session = self._library_preview_session
            if session is not None and session.kinds():
                self._restore_library_preview(session)
            else:
                self._library_preview_session = None

    def _snapshot_notes(self) -> dict[tuple[str, int], SlotNote]:
        """Copy the slot annotations now, on the main thread."""
        if self.favorites is None or (
            self._demo and not self._favorites_explicit
        ):
            return {}
        notes: dict[tuple[str, int], SlotNote] = {}
        for entry in self.favorites.all():
            notes[(entry.bank_id, entry.number)] = SlotNote(
                favourite=True,
                rating=entry.rating,
                tags=entry.tags,
                note=entry.note,
            )
        for entry in self.favorites.dormant():
            notes.setdefault(
                (entry.bank_id, entry.number),
                SlotNote(
                    favourite=False,
                    rating=entry.rating,
                    tags=entry.tags,
                    note=entry.note,
                ),
            )
        return notes

    def _say_on(self, screen: Any, message: str, *, refused: bool) -> None:
        say = getattr(screen, "say", None)
        if say is None:
            self.notify_status(message, refused=refused)
            return
        with contextlib.suppress(Exception):
            say(message, refused=refused)

    def request_library_capture(self, screen: EmuLibraryScreen) -> None:
        """Claim the exchange and start a silent sweep in a worker."""
        if self._library_screen is not screen:
            self._say_on(
                screen, "this library is no longer the open one", refused=True
            )
            return
        if self._library_selection is None:
            self._say_on(
                screen, "no region was frozen to capture", refused=True
            )
            return
        if self._busy:
            self._say_on(screen, "busy", refused=True)
            return
        try:
            notes = self._snapshot_notes()
        except Exception as exc:
            self._say_on(
                screen, f"cannot read slot annotations: {exc}", refused=True
            )
            return
        if not self._exchange.acquire(blocking=False):
            self._say_on(screen, "busy", refused=True)
            return
        progress = CaptureProgressScreen(
            self._library_selection[0].region.label,
            len(self._library_selection),
        )
        token = object()
        self._library_token = token
        self._capture_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._capture_cancels.discard(progress.cancel)
            self._library_token = None
            self._exchange.release()
            raise
        self.call_after_refresh(
            self._start_library_capture,
            screen,
            self._library_selection,
            notes,
            progress,
            token,
        )

    def _start_library_capture(
        self,
        screen: EmuLibraryScreen,
        selection: tuple[banks.Slot, ...],
        notes: dict[tuple[str, int], SlotNote],
        progress: CaptureProgressScreen,
        token: object,
    ) -> None:
        if token is not self._library_token:
            return
        worker = self._library_capture_worker(
            screen, selection, notes, progress, token
        )
        self._active_workers.add(id(worker))
        # A demo sweep can finish before this line runs; the worker's own
        # ``finally`` may already have discarded an id that was not there
        # yet, so a finished worker is removed here too.
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _library_capture_worker(
        self,
        screen: EmuLibraryScreen,
        selection: tuple[banks.Slot, ...],
        notes: dict[tuple[str, int], SlotNote],
        progress: CaptureProgressScreen,
        token: object,
    ) -> None:
        """**MIDI only.** The screen and database wait on the main thread."""
        outcome: capmod.CaptureOutcome | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                outcome = capmod.capture(
                    self.device,
                    selection,
                    cancel=progress.cancel,
                    progress=lambda slot, done, total, **counts: (
                        self.call_from_thread(
                            progress.update_progress, done, **counts
                        )
                    ),
                )
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if failure is not None:
            self.call_from_thread(
                self._library_capture_failed,
                screen,
                progress,
                token,
                str(failure),
            )
        elif outcome is not None:
            self.call_from_thread(
                self._finish_library_capture,
                screen,
                progress,
                outcome,
                notes,
                token,
            )

    def _retire_capture(
        self, progress: CaptureProgressScreen, token: object
    ) -> bool:
        """Whether this completion still owns the run; release it if so."""
        if token is not self._library_token:
            return False
        self._library_token = None
        self._capture_cancels.discard(progress.cancel)
        with contextlib.suppress(Exception):
            if self.screen is progress:
                self.pop_screen()
        return True

    def _library_capture_failed(
        self,
        screen: EmuLibraryScreen,
        progress: CaptureProgressScreen,
        token: object,
        message: str,
    ) -> None:
        if not self._retire_capture(progress, token):
            return
        self._say_on(screen, f"capture failed: {message}", refused=True)

    def _finish_library_capture(
        self,
        screen: EmuLibraryScreen,
        progress: CaptureProgressScreen,
        outcome: capmod.CaptureOutcome,
        notes: dict[tuple[str, int], SlotNote],
        token: object,
    ) -> None:
        if not self._retire_capture(progress, token):
            return
        if outcome.cancelled:
            self._say_on(
                screen,
                f"capture cancelled after {outcome.attempted}/"
                f"{outcome.planned} request(s); nothing stored",
                refused=True,
            )
            return
        if not outcome.records:
            self._say_on(
                screen,
                f"nothing captured; {len(outcome.failures)} slot(s) failed, "
                f"{len(outcome.unattempted)} not attempted",
                refused=True,
            )
            return
        if outcome.failures or outcome.unattempted:
            text = (
                f"{len(outcome.records)} captured, "
                f"{len(outcome.failures)} failed, "
                f"{len(outcome.unattempted)} unattempted. "
                f"Import the captured valid subset?"
            )
            self.push_screen(
                ConfirmScreen(text),
                lambda yes: (
                    self._commit_library_capture(screen, outcome, notes)
                    if yes
                    else self._say_on(
                        screen,
                        "capture discarded; nothing stored",
                        refused=True,
                    )
                ),
            )
            return
        self._commit_library_capture(screen, outcome, notes)

    def _commit_library_capture(
        self,
        screen: EmuLibraryScreen,
        outcome: capmod.CaptureOutcome,
        notes: dict[tuple[str, int], SlotNote],
    ) -> None:
        if self._library_screen is not screen or self._library_source is None:
            return
        items: list[CaptureItem] = []
        for captured in outcome.records:
            key = (captured.slot.region.id, captured.slot.number)
            note = notes.get(key, SlotNote())
            name = libdb.CODEC.name(captured.body, captured.slot.kind).rstrip()
            items.append(
                CaptureItem(
                    # The region-local number, like the CLI and the file
                    # importer store it -- not the global SysEx index, which
                    # would mislabel every region but the first in its kind
                    # (e.g. M-CARD slot 0 would read back as source slot 16).
                    slot=captured.slot.number,
                    name=name,
                    record=captured.body,
                    kind=captured.slot.kind,
                    favourite=note.favourite,
                    rating=note.rating,
                    tags=note.tags,
                    note=note.note,
                    source_label=captured.slot.region.id,
                )
            )
        failures = failure_pairs(outcome)
        busy = screen.refuse_if_busy()
        if busy is not None:
            self._say_on(screen, busy, refused=True)
            return
        self._library_source.stage(items, failures)
        screen.capture_staged()
        # The shared walk has copied the items into its own rows; a second
        # ``c`` must not re-insert the same sweep.
        self._library_source.clear()

    def _cancel_library_captures(self) -> None:
        for cancel in list(self._capture_cancels):
            cancel.set()

    # --- complete device backup ---------------------------------------------

    def action_device_backup(self) -> None:
        """``B``: choose stored RAM/card regions for a JSON backup."""
        if self._busy:
            self.notify_status("device backup refused: busy", refused=True)
            return
        try:
            directory = bkmod.default_dir()
        except Exception as exc:
            self.notify_status(f"device backup refused: {exc}", refused=True)
            return
        self.push_screen(
            DeviceBackupScreen(
                DEVICE_BACKUP_REGIONS,
                directory=directory,
                basename="device-backup",
            ),
            self._device_backup_selected,
        )

    def _device_backup_paths(
        self, request: DeviceBackupRequest
    ) -> tuple[str, ...]:
        directory = os.path.abspath(os.path.expanduser(request.directory))
        basename = request.basename.strip()
        if (
            not basename
            or os.path.basename(basename) != basename
            or "/" in basename
            or "\\" in basename
        ):
            raise ValueError("the base name must be one file name, not a path")
        if basename.lower().endswith(".json"):
            stem = basename[:-5]
        else:
            stem = basename
        if not stem:
            raise ValueError("the base name must not be empty")
        if request.separate_files:
            return tuple(
                os.path.join(directory, f"{stem}-{region.lower()}.json")
                for region in request.regions
            )
        return (os.path.join(directory, f"{stem}.json"),)

    def _device_backup_selected(
        self, request: DeviceBackupRequest | None
    ) -> None:
        if request is None:
            self.notify_status("device backup cancelled; nothing read")
            return
        if self._busy:
            self.notify_status("device backup refused: busy", refused=True)
            return
        try:
            selection = capmod.selection(request.regions)
            paths = self._device_backup_paths(request)
        except (LookupError, ValueError, OSError) as exc:
            self.notify_status(
                f"device backup refused: {literal(str(exc))}", refused=True
            )
            return
        existing = [path for path in paths if os.path.exists(path)]
        if existing:
            self.notify_status(
                "device backup refused: output already exists: "
                f"{literal(os.path.basename(existing[0]))}; nothing read",
                refused=True,
            )
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("device backup refused: busy", refused=True)
            return
        progress = CaptureProgressScreen("device backup", len(selection))
        token = object()
        self._device_backup_token = token
        self._capture_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._capture_cancels.discard(progress.cancel)
            self._device_backup_token = None
            self._exchange.release()
            raise
        self.call_after_refresh(
            self._start_device_backup,
            selection,
            paths,
            progress,
            token,
        )

    def _start_device_backup(
        self,
        selection: tuple[banks.Slot, ...],
        paths: tuple[str, ...],
        progress: CaptureProgressScreen,
        token: object,
    ) -> None:
        if token is not self._device_backup_token:
            return
        worker = self._device_backup_worker(selection, paths, progress, token)
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _device_backup_worker(
        self,
        selection: tuple[banks.Slot, ...],
        paths: tuple[str, ...],
        progress: CaptureProgressScreen,
        token: object,
    ) -> None:
        """**MIDI only.** The complete backup is written on the UI thread."""
        outcome: capmod.CaptureOutcome | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                outcome = capmod.capture(
                    self.device,
                    selection,
                    cancel=progress.cancel,
                    progress=lambda _slot, done, _total, **counts: (
                        self.call_from_thread(
                            progress.update_progress, done, **counts
                        )
                    ),
                )
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        if failure is not None:
            self.call_from_thread(
                self._device_backup_failed, progress, token, str(failure)
            )
        elif outcome is not None:
            self.call_from_thread(
                self._finish_device_backup, progress, token, outcome, paths
            )

    def _retire_device_backup(
        self, progress: CaptureProgressScreen, token: object
    ) -> bool:
        if token is not self._device_backup_token:
            return False
        self._device_backup_token = None
        self._capture_cancels.discard(progress.cancel)
        with contextlib.suppress(Exception):
            if self.screen is progress:
                self.pop_screen()
        return True

    def _device_backup_failed(
        self, progress: CaptureProgressScreen, token: object, message: str
    ) -> None:
        if self._retire_device_backup(progress, token):
            self.notify_status(
                f"device backup failed: {literal(message)}; no files written",
                refused=True,
            )

    def _write_device_backup_files(
        self,
        outcome: capmod.CaptureOutcome,
        paths: tuple[str, ...],
    ) -> None:
        by_region: dict[str, list[bkmod.DeviceBackupItem]] = {}
        for captured in outcome.records:
            region = captured.slot.region.id
            by_region.setdefault(region, []).append(
                bkmod.DeviceBackupItem(
                    region=region,
                    number=captured.slot.index - captured.slot.region.first,
                    kind=captured.slot.kind,
                    body=captured.body,
                )
            )
        if len(paths) == 1:
            all_items = [
                item for values in by_region.values() for item in values
            ]
            groups = [(paths[0], all_items)]
        else:
            groups = [
                (path, by_region[region])
                for path, region in zip(
                    paths,
                    by_region,
                    strict=True,
                )
            ]
        written: list[str] = []
        try:
            for path, items in groups:
                bkmod.save_device(
                    items,
                    device_id=self.device.device_id,
                    path=path,
                )
                written.append(path)
        except Exception:
            for path in written:
                with contextlib.suppress(OSError):
                    os.unlink(path)
            raise

    def _finish_device_backup(
        self,
        progress: CaptureProgressScreen,
        token: object,
        outcome: capmod.CaptureOutcome,
        paths: tuple[str, ...],
    ) -> None:
        if not self._retire_device_backup(progress, token):
            return
        if outcome.cancelled:
            self.notify_status(
                f"device backup cancelled after {outcome.attempted}/"
                f"{outcome.planned}; no files written",
                refused=True,
            )
            return
        if outcome.failures or outcome.unattempted:
            self.notify_status(
                f"device backup incomplete: {len(outcome.failures)} failed, "
                f"{len(outcome.unattempted)} unattempted; no files written",
                refused=True,
            )
            return
        try:
            self._write_device_backup_files(outcome, paths)
        except (OSError, ValueError, RuntimeError) as exc:
            self.notify_status(
                f"device backup failed: {literal(str(exc))}; no files written",
                refused=True,
            )
            return
        if len(paths) == 1:
            destination = literal(paths[0])
        else:
            directory = literal(os.path.dirname(paths[0]))
            destination = f"{len(paths)} files in {directory}"
        self.notify_status(
            f"device backup saved {len(outcome.records)} record(s) to "
            f"{destination}; s restores one selected slot"
        )

    # --- the library's send to the unit ------------------------------------

    def request_library_send(self, bank: Any) -> None:
        """Open the load mapping for the rows on screen (``i``).

        Called by the shared library screen with the frozen visible rows.
        The gate is checked before anything is read, then the destination
        names are read -- one Preset List Request, silent -- so the
        mapping can name what each P-RAM slot holds. The mapping and the
        fence write nothing; the mapping's answer goes to the target read,
        the fence, and finally the same fenced ``presetsend.execute`` every
        other send uses. Refusals that can be decided here are raised as
        ``ValueError`` so the shared screen renders them as the send result.
        """
        screen = self._library_screen
        if screen is None:
            raise ValueError("this library is no longer the open one")
        refusal = self._gate.refuse()
        if refusal is not None:
            raise ValueError(f"load: {refusal}; nothing sent")
        if self._busy:
            raise ValueError("busy")
        rows = tuple(getattr(bank, "rows", ()) or ())
        if not rows:
            raise ValueError("load: no rows selected; nothing to load")
        kinds = {str(getattr(row, "kind", "") or "") for row in rows}
        if kinds != {banks.Kind.PRESET}:
            raise ValueError(
                "load covers presets only; a hyperpreset or midimap row "
                "has no P-RAM target"
            )
        items = tuple(
            SourceItem(
                body=bytes(getattr(row, "record", b"")),
                name=str(getattr(row, "name", "") or ""),
                source_label=str(getattr(row, "source_label", "") or ""),
                source_slot=getattr(row, "slot", None),
            )
            for row in rows
        )
        self._begin_mapping(screen, items)

    def _begin_mapping(
        self,
        screen: Any,
        items: tuple[SourceItem, ...],
        *,
        initial: tuple[tuple[int, int], ...] = (),
    ) -> None:
        """Claim the exchange and start reading the P-RAM names.

        Shared by the library send and a file send from another region:
        both read the destination names first, then run the same mapping,
        fence and fenced write on the main thread. ``screen`` is where
        refusals are said; ``None`` (the file path has no library screen)
        falls back to the main status line. Raises ``ValueError("busy")``
        when the exchange is already held.
        """
        if not self._exchange.acquire(blocking=False):
            raise ValueError("busy")
        progress = CaptureProgressScreen("P-RAM names", 1)
        token = object()
        self._library_token = token
        self._capture_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._capture_cancels.discard(progress.cancel)
            self._library_token = None
            self._exchange.release()
            raise
        owner = object()
        self._map_owner = owner
        self.call_after_refresh(
            self._start_load_names,
            screen,
            items,
            progress,
            token,
            owner,
            initial,
        )

    def _start_load_names(  # noqa: PLR0913, PLR0917 -- mapping session handles
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        progress: CaptureProgressScreen,
        token: object,
        owner: object,
        initial: tuple[tuple[int, int], ...] = (),
    ) -> None:
        if token is not self._library_token:
            return
        worker = self._load_names_worker(
            screen, items, progress, token, owner, initial
        )
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _load_names_worker(  # noqa: PLR0913, PLR0917 -- mapping session handles
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        progress: CaptureProgressScreen,
        token: object,
        owner: object,
        initial: tuple[tuple[int, int], ...] = (),
    ) -> None:
        """**MIDI only.** One silent name list; the mapping waits."""
        names: list[str] | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                # One request cannot be interrupted once sent, but a
                # request already cancelled is not sent at all. The
                # empty list routes to ``_finish_load_names``, which
                # reports the cancellation before trusting any names.
                if not progress.cancel.is_set():
                    names = self.device.names(banks.Kind.PRESET)
                else:
                    names = []
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        if failure is not None:
            self.call_from_thread(
                self._load_names_failed,
                screen,
                progress,
                token,
                str(failure) or failure.__class__.__name__,
                owner,
            )
        elif names is not None:
            self.call_from_thread(
                self._finish_load_names,
                screen,
                items,
                names,
                progress,
                token,
                owner,
                initial,
            )

    def _load_names_failed(
        self,
        screen: EmuLibraryScreen,
        progress: CaptureProgressScreen,
        token: object,
        message: str,
        owner: object,
    ) -> None:
        if not self._retire_capture(progress, token):
            return
        self._map_owner = None
        self._say_on(
            screen,
            f"load: could not read P-RAM names: {literal(message)}; "
            "nothing loaded",
            refused=True,
        )

    def _finish_load_names(  # noqa: PLR0913, PLR0917
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        names: list[str],
        progress: CaptureProgressScreen,
        token: object,
        owner: object,
        initial: tuple[tuple[int, int], ...] = (),
    ) -> None:
        if not self._retire_capture(progress, token):
            return
        if progress.cancel.is_set():
            if self._map_owner is owner:
                self._map_owner = None
            self._say_on(
                screen,
                "load cancelled while reading P-RAM names; nothing sent",
                refused=False,
            )
            return
        if self._map_owner is not owner:
            self._say_on(
                screen,
                "load: this selection is no longer the open one",
                refused=True,
            )
            return
        region = banks.region("P-RAM")
        if len(names) < region.count:
            self._map_owner = None
            self._say_on(
                screen,
                f"load: read {len(names)} preset name(s), not {region.count}; "
                "the destination names cannot be trusted, so nothing loaded",
                refused=True,
            )
            return
        # The list is every preset in display order: P-RAM first, then ROM
        # and card. Only the P-RAM prefix is a destination.
        destination = {slot: names[slot] for slot in range(region.count)}
        self.push_screen(
            LoadMapScreen(items, destination, initial=initial),
            lambda choice: self._load_chosen(
                screen, items, destination, choice, owner
            ),
        )

    def _load_chosen(  # noqa: PLR0911
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        names: dict[int, str],
        choice: MappingChoice | None,
        owner: object,
    ) -> None:
        """After the mapping: read the mapped target bodies, then fence."""
        if choice is None:
            self._map_owner = None
            self._say_on(screen, "load cancelled; nothing sent", refused=False)
            return
        if self._map_owner is not owner:
            self._map_owner = None
            self._say_on(
                screen,
                "load: this selection is no longer the open one",
                refused=True,
            )
            return
        if self._busy:
            self._map_owner = None
            self._say_on(screen, "busy", refused=True)
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self._map_owner = None
            self._say_on(
                screen, f"load: {refusal}; nothing sent", refused=True
            )
            return
        pairs = choice.pairs
        if not pairs:
            self._map_owner = None
            self._say_on(
                screen, "load: no rows assigned; nothing sent", refused=True
            )
            return
        region = banks.region("P-RAM")
        slots = sorted({slot for _index, slot in pairs})
        if any(not 0 <= slot < region.count for slot in slots):
            self._map_owner = None
            self._say_on(
                screen,
                f"load: a target is outside 000-{region.count - 1:03d}; "
                "nothing sent",
                refused=True,
            )
            return
        selected = tuple(banks.Slot(region, slot) for slot in slots)
        if not self._exchange.acquire(blocking=False):
            self._map_owner = None
            self._say_on(screen, "busy", refused=True)
            return
        progress = CaptureProgressScreen("P-RAM targets", len(selected))
        token = object()
        self._library_token = token
        self._capture_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._capture_cancels.discard(progress.cancel)
            self._library_token = None
            self._map_owner = None
            self._exchange.release()
            raise
        self.call_after_refresh(
            self._start_load_targets,
            screen,
            items,
            pairs,
            names,
            selected,
            progress,
            token,
            owner,
        )

    def _start_load_targets(  # noqa: PLR0913, PLR0917
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        pairs: tuple[tuple[int, int], ...],
        names: dict[int, str],
        selected: tuple[banks.Slot, ...],
        progress: CaptureProgressScreen,
        token: object,
        owner: object,
    ) -> None:
        if token is not self._library_token:
            return
        worker = self._load_targets_worker(
            screen, items, pairs, names, selected, progress, token, owner
        )
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _load_targets_worker(  # noqa: PLR0913, PLR0917
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        pairs: tuple[tuple[int, int], ...],
        names: dict[int, str],
        selected: tuple[banks.Slot, ...],
        progress: CaptureProgressScreen,
        token: object,
        owner: object,
    ) -> None:
        """**MIDI only.** Read exactly the mapped P-RAM targets."""
        outcome: capmod.CaptureOutcome | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                outcome = capmod.capture(
                    self.device,
                    selected,
                    cancel=progress.cancel,
                    progress=lambda slot, done, total, **counts: (
                        self.call_from_thread(
                            progress.update_progress, done, **counts
                        )
                    ),
                )
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        if failure is not None:
            self.call_from_thread(
                self._load_targets_failed,
                screen,
                progress,
                token,
                str(failure) or failure.__class__.__name__,
                owner,
            )
        elif outcome is not None:
            self.call_from_thread(
                self._finish_load_targets,
                screen,
                items,
                pairs,
                names,
                progress,
                outcome,
                token,
                owner,
            )

    def _load_targets_failed(
        self,
        screen: EmuLibraryScreen,
        progress: CaptureProgressScreen,
        token: object,
        message: str,
        owner: object,
    ) -> None:
        if not self._retire_capture(progress, token):
            return
        self._map_owner = None
        self._say_on(
            screen,
            f"load: could not read the target slots: {literal(message)}; "
            "nothing sent",
            refused=True,
        )

    def _finish_load_targets(  # noqa: PLR0911, PLR0913, PLR0917
        self,
        screen: EmuLibraryScreen,
        items: tuple[SourceItem, ...],
        pairs: tuple[tuple[int, int], ...],
        names: dict[int, str],
        progress: CaptureProgressScreen,
        outcome: capmod.CaptureOutcome,
        token: object,
        owner: object,
    ) -> None:
        if not self._retire_capture(progress, token):
            return
        if outcome.cancelled:
            self._map_owner = None
            self._say_on(
                screen,
                f"load: target read cancelled after {outcome.attempted}/"
                f"{outcome.planned} request(s); nothing sent",
                refused=True,
            )
            return
        missing = outcome.planned - len(outcome.records)
        if outcome.failures or outcome.unattempted or missing:
            self._map_owner = None
            self._say_on(
                screen,
                f"load: could not read the targets completely: "
                f"{len(outcome.failures)} failed, "
                f"{len(outcome.unattempted)} unattempted, "
                f"{missing} slot(s) missing; nothing sent",
                refused=True,
            )
            return
        if self._map_owner is not owner:
            self._map_owner = None
            self._say_on(
                screen,
                "load: this selection is no longer the open one",
                refused=True,
            )
            return
        bodies = {
            record.slot.number: bytes(record.body)
            for record in outcome.records
        }
        plan = loadplan.plan_map(
            items, pairs, Destination(names=names, bodies=bodies)
        )
        if plan.refused:
            reasons = "; ".join(
                f"row {step.source_index + 1}: {step.reason}"
                for step in plan.refused
            )
            self._map_owner = None
            self._say_on(
                screen, f"load: {reasons}; nothing sent", refused=True
            )
            return
        if not plan.writing:
            self._map_owner = None
            self._say_on(
                screen,
                "load: nothing to write -- every mapped slot already holds "
                "the identical preset; nothing sent",
                refused=False,
            )
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self._map_owner = None
            self._say_on(
                screen, f"load: {refusal}; nothing sent", refused=True
            )
            return
        self.push_screen(
            LoadFenceScreen(plan),
            lambda fired: self._load_fired(screen, plan, fired, owner),
        )

    def _load_fired(
        self,
        screen: EmuLibraryScreen,
        plan: loadplan.LoadPlan,
        fired: bool | None,
        owner: object,
    ) -> None:
        if not fired:
            self._map_owner = None
            self._say_on(
                screen,
                "load cancelled at the fence; nothing written",
                refused=False,
            )
            return
        if self._map_owner is not owner:
            self._say_on(
                screen,
                "load: this selection is no longer the open one",
                refused=True,
            )
            return
        self._map_owner = None
        refusal = self._gate.refuse()
        if refusal is not None:
            self._say_on(
                screen, f"load: {refusal}; nothing sent", refused=True
            )
            return
        targets = tuple(
            presetsend.SendTarget(
                index=step.slot,
                body=step.item.body,
                name=step.item.name,
                source_label=step.item.source_label,
                replaces=step.current_name,
                replaces_body=step.current_body,
            )
            for step in plan.writing
        )
        self._send_confirmed(targets, True, screen)

    def _send_confirmed(
        self,
        targets: Any,
        confirmed: bool | None,
        status_screen: Any = None,
    ) -> None:
        if not confirmed:
            self._say_on(
                status_screen,
                "send cancelled; nothing sent",
                refused=True,
            )
            return
        # The gate can be locked again between the prompt and the answer.
        refusal = self._gate.refuse()
        if refusal is not None:
            self._say_on(status_screen, refusal, refused=True)
            return
        if self._busy or not self._exchange.acquire(blocking=False):
            self._say_on(status_screen, "busy", refused=True)
            return
        progress = SendProgressScreen(len(targets))
        token = object()
        self._send_token = token
        self._send_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._send_cancels.discard(progress.cancel)
            self._send_token = None
            self._exchange.release()
            raise
        self.call_after_refresh(
            self._start_library_send, targets, progress, token, status_screen
        )

    def _start_library_send(
        self,
        targets: Any,
        progress: SendProgressScreen,
        token: object,
        status_screen: Any = None,
    ) -> None:
        if token is not self._send_token:
            return
        worker = self._library_send_worker(
            targets, progress, token, status_screen
        )
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _library_send_worker(
        self,
        targets: Any,
        progress: SendProgressScreen,
        token: object,
        status_screen: Any = None,
    ) -> None:
        """**MIDI and the safety copies only.** The screen waits."""
        outcome: presetsend.SendOutcome | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                outcome = presetsend.execute(
                    self.device,
                    targets,
                    cancel=progress.cancel,
                    progress=lambda index, done, total, **counts: (
                        self.call_from_thread(
                            progress.update_progress, done, **counts
                        )
                    ),
                )
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if failure is not None:
            self.call_from_thread(
                self._library_send_failed,
                progress,
                token,
                str(failure),
                status_screen,
            )
        elif outcome is not None:
            self.call_from_thread(
                self._finish_library_send,
                progress,
                outcome,
                token,
                status_screen,
                targets,
            )

    def _retire_send(self, progress: Any, token: object) -> bool:
        """Whether this completion still owns the run; release it if so."""
        if token is not self._send_token:
            return False
        self._send_token = None
        self._send_cancels.discard(progress.cancel)
        with contextlib.suppress(Exception):
            if self.screen is progress:
                self.pop_screen()
        return True

    def _library_send_failed(
        self,
        progress: SendProgressScreen,
        token: object,
        message: str,
        status_screen: Any = None,
    ) -> None:
        if not self._retire_send(progress, token):
            return
        self._say_on(status_screen, f"send failed: {message}", refused=True)

    def _note_live_preset_name(
        self, index: int, name: str, *, region_id: str = "P-RAM"
    ) -> None:
        """Record a slot's written or restored name as the live one.

        The write has already been read back, so the name it agreed on is
        the unit's name for that slot; the browser should show it without
        waiting for ``r``. The default region is P-RAM, the only preset
        send target; a hyperpreset restore passes ``H-RAM`` instead.
        """
        region = banks.region(region_id)
        number = index - region.first
        if not 0 <= number < region.count:
            return
        self.catalog.set_live_name(region.id, number, name)
        if self.favorites is not None:
            self.favorites.refresh_names(
                lambda bank, slot: self.catalog.live_name(bank, slot)
            )
        live_path = getattr(self, "_live_names_path", None)
        if live_path is None:
            return
        try:
            _livenames.save(
                names={_livenames.key(region.id, number): name},
                path=live_path,
            )
        except Exception:
            _ = None

    def _finish_library_send(
        self,
        progress: SendProgressScreen,
        outcome: presetsend.SendOutcome,
        token: object,
        status_screen: Any = None,
        targets: Any = (),
    ) -> None:
        if not self._retire_send(progress, token):
            return
        # One undo record per agreed write, on the main thread, so `z`
        # reverses a send one slot at a time.
        for index, words in outcome.previous:
            self._push_change(PresetChange(index, words))
        by_index = {
            target.index: msg.decode_name(
                msg.from_words(target.body)[: msg.NAME_CHARS]
            ).rstrip()
            for target in targets
        }
        for index in outcome.sent:
            if index in by_index:
                self._note_live_preset_name(index, by_index[index])
        if outcome.sent:
            self._refill_keeping_place()
        parts = [f"wrote {len(outcome.sent)} preset(s)"]
        if outcome.failures:
            parts.append(f"{len(outcome.failures)} failed")
        if outcome.unattempted:
            parts.append(f"{len(outcome.unattempted)} unattempted")
        if outcome.cancelled:
            parts.append("cancelled")
        sentence = ", ".join(parts)
        if outcome.sent:
            sentence += f"; safety copies in {outcome.backup_dir}; z undoes"
        self._say_on(
            status_screen,
            sentence,
            refused=bool(
                outcome.failures
                or outcome.unattempted
                or outcome.cancelled
                or not outcome.sent
            ),
        )

    def _cancel_library_sends(self) -> None:
        for cancel in list(self._send_cancels):
            cancel.set()

    # --- sending one file to the unit --------------------------------------

    def action_send_file(self) -> None:
        """``s``: send the presets in one file straight to the RAM presets.

        The same fenced path as ``db-file-send``: the file is read and every
        target planned before the confirmation, the gate is checked before
        the picker and again before the write, each target is read and
        safety-copied, and every write is read back. The library screen's
        own ``s`` is its sort key, so this action is the main browser's.
        """
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(f"send refused: {refusal}", refused=True)
            return
        self.push_screen(
            FilePickerScreen(self._send_start_folder()),
            self._send_file_picked,
        )

    def _send_start_folder(self) -> str | None:
        if self._config_path is None:
            return None
        try:
            value = cfgmod.settings().load_ui_str(
                "import_dir", self._config_path
            )
        except Exception:
            return None
        return str(value) if value else None

    def _send_file_picked(  # noqa: PLR0911 -- one refusal per source kind
        self, path: str | None
    ) -> None:
        if not path:
            self.notify_status("send cancelled; nothing sent")
            return
        # The gate can be locked while the picker is open.
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(
                f"send refused: {refusal}; nothing sent", refused=True
            )
            return
        # One of our own backup envelopes: `s` restores it instead of
        # treating it as a SysEx container.
        if path.lower().endswith(".json"):
            self._restore_backup(path)
            return
        try:
            source = importer.read_import(path)
        except (OSError, ValueError) as exc:
            self.notify_status(
                f"send refused: {literal(str(exc))}; nothing sent",
                refused=True,
            )
            return
        groups = fileload.groups(source)
        if not groups:
            self.notify_status(
                "send refused: the file holds no preset records; only "
                "presets have a write message in this build; nothing sent",
                refused=True,
            )
            return
        if len(groups) == 1 and groups[0].region_id == fileload.REGION_ID:
            self._send_file_own_slots(path)
            return
        if self._config_path is not None:
            with contextlib.suppress(OSError):
                cfgmod.settings().save_ui_state(
                    "import_dir",
                    os.path.dirname(path),
                    self._config_path,
                )
        if source.issues:
            self.push_screen(
                ConfirmScreen(
                    self._file_send_issue_warning(source, groups),
                    confirm="Continue",
                    cancel="Cancel",
                ),
                lambda yes: self._send_file_issues_acknowledged(
                    source, groups, yes
                ),
            )
            return
        self._offer_file_source_region_choice(source, groups)

    @staticmethod
    def _file_send_issue_warning(
        source: importer.ImportSource,
        groups: tuple[fileload.SourceGroup, ...],
    ) -> str:
        """The acknowledgement text for a mapped file send with damage.

        Names the issue count and the valid records that remain, then
        the first eight issues (location, category and detail, each
        escaped with :func:`literal` because the detail comes from the
        file) plus a count of any remainder -- damage is bounded for
        the dialog, never silently hidden.
        """
        total = sum(group.count for group in groups)
        lines = [
            "The file could not be read completely: "
            f"{len(source.issues)} reader issue(s).",
            f"{len(source.records)} valid record(s) recovered; "
            f"{total} valid preset record(s) can be sent.",
            "Only the valid records are offered; the rest is not sent.",
        ]
        shown = source.issues[:8]
        for issue in shown:
            lines.append(
                f"- {literal(issue.location)} "
                f"({literal(issue.category)}): {literal(issue.detail)}"
            )
        remainder = len(source.issues) - len(shown)
        if remainder:
            lines.append(f"... and {remainder} more reader issue(s) not shown")
        lines.append("Continue with the valid records only?")
        return "\n".join(lines)

    def _send_file_issues_acknowledged(
        self,
        source: importer.ImportSource,
        groups: tuple[fileload.SourceGroup, ...],
        acknowledged: bool,
    ) -> None:
        """After the reader-issue warning: cancel, or offer the regions.

        Cancel ends the send here -- nothing is read from the unit and
        nothing is written. Continue rechecks the gate and the busy
        state (either can have changed while the warning was up) and
        offers the source regions from the already-parsed ``source``;
        the file is not read again.
        """
        if not acknowledged:
            self.notify_status("send cancelled; nothing sent")
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(
                f"send refused: {refusal}; nothing sent", refused=True
            )
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        self._offer_file_source_region_choice(source, groups)

    def _offer_file_source_region_choice(
        self,
        source: importer.ImportSource,
        groups: tuple[fileload.SourceGroup, ...],
    ) -> None:
        """Push the source-region chooser for a mapped file send."""
        skipped = fileload.non_preset_count(source)
        total = sum(group.count for group in groups)
        status_message = (
            f"{total} preset(s) from {len(groups)} source region(s)"
            + (
                f"; {skipped} non-preset record(s) will be skipped"
                if skipped
                else ""
            )
        )
        self.push_screen(
            ChoiceScreen(
                "Send presets from which source region?",
                choices=[group.choice_label() for group in groups],
                current=0,
                status_message=status_message,
            ),
            lambda choice: self._send_file_region_chosen(
                source, groups, choice
            ),
        )

    def _send_file_region_chosen(
        self,
        source: importer.ImportSource,
        groups: tuple[fileload.SourceGroup, ...],
        choice: int | None,
    ) -> None:
        """After the source choice: map that region's records onto P-RAM."""
        if choice is None or not 0 <= choice < len(groups):
            self.notify_status("send cancelled; nothing sent")
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(
                f"send refused: {refusal}; nothing sent", refused=True
            )
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        group = groups[choice]
        try:
            items = fileload.items_for(source, group.region_id)
        except ValueError as exc:
            self.notify_status(
                f"send refused: {literal(str(exc))}; nothing sent",
                refused=True,
            )
            return
        capacity = banks.region("P-RAM").count
        if len(items) <= capacity:
            initial = fileload.whole_bank_mapping(len(items))
            self.notify_status(
                f"load mapping open for {group.region_id}: "
                f"{len(items)} preset(s) proposed for P-RAM slots"
            )
        else:
            initial = ()
            self.notify_status(
                f"load mapping open for {group.region_id}: "
                f"{len(items)} preset(s); P-RAM holds {capacity} and "
                "you must assign the slots to write (A fills them)"
            )
        try:
            self._begin_mapping(None, items, initial=initial)
        except ValueError as exc:
            self.notify_status(
                f"send refused: {literal(str(exc))}; nothing sent",
                refused=True,
            )

    def _send_file_own_slots(self, path: str) -> None:
        from emorphed import dbcli

        try:
            plan = dbcli.plan_file_send(path)
        except (OSError, ValueError) as exc:
            self.notify_status(
                f"send refused: {literal(str(exc))}; nothing sent",
                refused=True,
            )
            return
        if self._config_path is not None:
            with contextlib.suppress(OSError):
                cfgmod.settings().save_ui_state(
                    "import_dir",
                    os.path.dirname(path),
                    self._config_path,
                )
        notes = ""
        if plan.skipped:
            notes += f"\n{plan.skipped} non-preset record(s) will be skipped."
        if plan.source.issues:
            notes += (
                f"\n{len(plan.source.issues)} reader issue(s); only the "
                "valid records are sent."
            )
        text = (
            f"Send {len(plan.targets)} preset(s) from "
            f"{literal(os.path.basename(path))} to "
            f"{banks.region('P-RAM').label}?"
            f"{notes}\n"
            "Every target is read and safety-copied first; each write is "
            "read back, and an agreed one can be undone with z."
        )
        self.push_screen(
            ConfirmScreen(text, confirm="Send", danger=True),
            lambda yes: self._send_confirmed(plan.targets, yes, None),
        )

    def _restore_backup(self, path: str) -> None:
        """``s`` on one of our own backup envelopes: reload it, fenced."""
        try:
            plan = bkmod.restore_plan(path)
        except (OSError, ValueError) as exc:
            try:
                bundle = bkmod.device_restore_plan(path)
            except (OSError, ValueError):
                self.notify_status(
                    f"restore refused: {literal(str(exc))}; nothing sent",
                    refused=True,
                )
                return
            self._offer_device_backup_record(path, bundle)
            return
        if self._config_path is not None:
            with contextlib.suppress(OSError):
                cfgmod.settings().save_ui_state(
                    "import_dir",
                    os.path.dirname(path),
                    self._config_path,
                )
        if plan.kind == bkmod.KIND_MIDIMAP:
            self._restore_midimap_backup(plan)
        else:
            self._restore_preset_backup(plan)

    def _offer_device_backup_record(
        self,
        path: str,
        records_in_file: Sequence[bkmod.DeviceRestoreRecord],
        *,
        selected: tuple[str, ...] | None = None,
        message: str = "",
    ) -> None:
        """Choose record categories before choosing individual slots."""
        present = {item.region for item in records_in_file}
        choices = tuple(
            (region, self._restore_region_label(region, label))
            for region, label in DEVICE_BACKUP_REGIONS
            if region in present
        )
        if selected is None:
            selected = self._default_restore_regions(present)
        self.push_screen(
            MultiSelectScreen(
                f"Restore from {literal(os.path.basename(path))}",
                choices=choices,
                selected=selected,
                hint=(
                    "enter restore selected banks · i choose single slots · "
                    "a all · n none · esc cancel"
                ),
                individual_action=True,
                message=message or self._restore_heads_up(present),
            ),
            lambda result: self._device_restore_types_chosen(
                path, records_in_file, result
            ),
        )

    @staticmethod
    def _restore_heads_up(present: set[str]) -> str:
        """Tell the user, inside the chooser, that a RAM/card pair clashes."""
        for ram, card, label in _RESTORE_SOURCE_PAIRS:
            if ram in present and card in present:
                return (
                    f"This file holds {ram} and {card} {label}s. Mark only "
                    f"one: card data maps to the matching RAM slots, so both "
                    f"cannot be restored together."
                )
        return ""

    @staticmethod
    def _default_restore_regions(present: set[str]) -> tuple[str, ...]:
        """Prefer RAM sources; card data is a fallback, not an extra source."""
        selected: list[str] = []
        for ram, card in (
            ("P-RAM", "P-CARD"),
            ("H-RAM", "H-CARD"),
            ("M-RAM", "M-CARD"),
        ):
            if ram in present:
                selected.append(ram)
            elif card in present:
                selected.append(card)
        return tuple(selected)

    @staticmethod
    def _restore_region_label(region: str, label: str) -> str:
        if region in {"P-CARD", "M-CARD"}:
            return f"{label} → matching RAM slots"
        if region == "H-CARD":
            return f"{label} → matching H-RAM slots"
        if region == "H-RAM":
            return f"{label} (writable)"
        return label

    def _device_restore_types_chosen(
        self,
        path: str,
        records_in_file: Sequence[bkmod.DeviceRestoreRecord],
        result: MultiSelectResult | None,
    ) -> None:
        if result is None:
            self.notify_status("restore cancelled; nothing sent")
            return
        selected_regions = {str(region) for region in result.selected}
        conflict = self._restore_source_conflict(selected_regions)
        if conflict is not None:
            # Re-offer the region choice with the refusal shown inside it:
            # the status line sits behind the modal and cannot be seen.
            self.notify_status(conflict, refused=True)
            self._offer_device_backup_record(
                path,
                records_in_file,
                selected=tuple(sorted(selected_regions)),
                message=conflict,
            )
            return
        records = tuple(
            item for item in records_in_file if item.region in selected_regions
        )
        if not result.individual:
            self._restore_device_records_chosen(
                path,
                records,
                tuple(range(len(records))),
            )
            return
        choices = tuple(
            (
                index,
                f"{item.region} {item.number:03d} · "
                f"{item.name or '(unnamed)'}"
                + (
                    " · read-only"
                    if item.region in {"P-CARD", "M-CARD", "H-CARD"}
                    else ""
                ),
            )
            for index, item in enumerate(records)
        )
        self.push_screen(
            MultiSelectScreen(
                "Restore which slots?",
                choices=choices,
                hint=(
                    "space mark/unmark · a select all slots · n none · "
                    "enter restore · esc cancel"
                ),
            ),
            lambda chosen: self._restore_device_records_chosen(
                path,
                records,
                None if chosen is None else chosen.selected,
            ),
        )

    def _restore_device_records_chosen(
        self,
        path: str,
        records_in_file: Sequence[bkmod.DeviceRestoreRecord],
        selected: tuple[Any, ...] | None,
    ) -> None:
        if selected is None:
            self.notify_status("restore cancelled; nothing sent")
            return
        chosen = tuple(records_in_file[int(index)] for index in selected)
        preset_sources = {
            item.region for item in chosen if item.kind == banks.Kind.PRESET
        }
        hyperpreset_sources = {
            item.region
            for item in chosen
            if item.kind == banks.Kind.HYPERPRESET
        }
        midimap_sources = {
            item.region for item in chosen if item.kind == banks.Kind.MIDIMAP
        }
        # One kind at a time.
        kinds_chosen = sum(
            1
            for s in (preset_sources, hyperpreset_sources, midimap_sources)
            if s
        )
        if kinds_chosen > 1:
            self.notify_status(
                "restore refused: choose one stored type at a time",
                refused=True,
            )
            return
        if preset_sources:
            self._restore_preset_records(path, chosen, preset_sources)
            return
        if hyperpreset_sources:
            self._restore_hyperpreset_records(
                path, chosen, hyperpreset_sources
            )
            return
        if midimap_sources:
            self._restore_midimap_records(path, chosen, midimap_sources)
            return
        self.notify_status(
            "restore refused: no recognised records selected", refused=True
        )

    def _restore_preset_records(
        self,
        path: str,
        chosen: Sequence[bkmod.DeviceRestoreRecord],
        sources: set[str],
    ) -> None:
        if not sources <= {"P-RAM", "P-CARD"}:
            self.notify_status(
                "restore refused: unsupported preset source", refused=True
            )
            return
        if {"P-RAM", "P-CARD"} <= sources:
            self.notify_status(
                "restore refused: P-RAM and P-CARD both target the same "
                "P-RAM slots; choose one preset source",
                refused=True,
            )
            return
        targets = tuple(
            presetsend.SendTarget(
                index=banks.region("P-RAM").first + item.number,
                body=msg.to_words(item.words),
                name=item.name,
                source_label=f"backup {os.path.basename(path)}",
            )
            for item in chosen
            if item.kind == banks.Kind.PRESET
        )
        card_note = (
            "Card presets will be restored into matching P-RAM slots.\n"
            if "P-CARD" in sources
            else ""
        )
        text = (
            f"Restore {len(targets)} P-RAM preset(s) from "
            f"{literal(os.path.basename(path))}?\n"
            f"{card_note}"
            "Every target is read and safety-copied first; each write is "
            "read back, and an agreed one can be undone with z."
        )
        self.push_screen(
            ConfirmScreen(text, confirm="Restore", danger=True),
            lambda yes: self._send_confirmed(targets, yes, None),
        )

    def _restore_hyperpreset_records(
        self,
        path: str,
        chosen: Sequence[bkmod.DeviceRestoreRecord],
        sources: set[str],
    ) -> None:
        if not sources <= {"H-RAM", "H-CARD"}:
            self.notify_status(
                "restore refused: unsupported hyperpreset source", refused=True
            )
            return
        if {"H-RAM", "H-CARD"} <= sources:
            self.notify_status(
                "restore refused: H-RAM and H-CARD both target the same "
                "H-RAM slots; choose one hyperpreset source",
                refused=True,
            )
            return
        # Filter to hyperpreset items only
        hyper_items = tuple(
            item for item in chosen if item.kind == banks.Kind.HYPERPRESET
        )
        if not hyper_items:
            self.notify_status(
                "restore refused: no hyperpreset records selected",
                refused=True,
            )
            return
        # H-CARD sources restore into their matching H-RAM slot; H-RAM
        # stays where it is. Plan every target before the confirmation:
        # H-RAM only, no duplicates, whole 237-word bodies.
        ram_region = banks.region("H-RAM")
        planned: list[hypersend.SendTarget] = []
        for item in hyper_items:
            target_index = ram_region.first + item.number
            if not ram_region.first <= target_index <= ram_region.last:
                self.notify_status(
                    "restore refused: hyperpreset "
                    f"{item.number:03d} is outside writable "
                    f"H-RAM {ram_region.first:03d}-{ram_region.last:03d}",
                    refused=True,
                )
                return
            planned.append(
                hypersend.SendTarget(
                    index=target_index,
                    body=msg.to_words(item.words),
                    name=item.name,
                    source_label=f"backup {os.path.basename(path)}",
                )
            )
        # `plan` refuses a row whose source label names an unknown region,
        # so the planning rows carry an empty label: their indexes already
        # name the H-RAM targets, and execute re-validates them for real.
        try:
            targets = hypersend.plan(
                tuple(
                    hypersend.SendTarget(
                        index=target.index,
                        body=target.body,
                        name=target.name,
                        source_label="",
                    )
                    for target in planned
                )
            )
        except hypersend.HyperSendError as exc:
            self.notify_status(
                f"restore refused: {exc}; nothing sent", refused=True
            )
            return
        card_note = (
            "Card hyperpresets will be restored into matching H-RAM slots.\n"
            "Preset references inside each hyperpreset are written "
            "as recorded, not remapped.\n"
            if "H-CARD" in sources
            else ""
        )
        text = (
            f"Restore {len(targets)} H-RAM hyperpreset(s) from "
            f"{literal(os.path.basename(path))}?\n"
            f"{card_note}"
            "Every target is read and safety-copied first; each write is "
            "read back, and an agreed one can be undone with z."
        )
        self.push_screen(
            ConfirmScreen(text, confirm="Restore", danger=True),
            lambda yes: self._restore_hyperpreset_confirmed(targets, yes),
        )

    def _restore_hyperpreset_confirmed(
        self,
        targets: tuple[hypersend.SendTarget, ...],
        confirmed: bool | None,
    ) -> None:
        if not confirmed:
            self.notify_status("restore cancelled; nothing sent")
            return
        # The gate can be locked again between the prompt and the answer.
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(f"restore refused: {refusal}", refused=True)
            return
        if self._busy or not self._exchange.acquire(blocking=False):
            self.notify_status("restore refused: busy", refused=True)
            return
        progress = HyperSendProgressScreen(len(targets))
        token = object()
        self._send_token = token
        self._send_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._send_cancels.discard(progress.cancel)
            self._send_token = None
            self._exchange.release()
            raise
        self.call_after_refresh(
            self._start_restore_hyperpresets, targets, progress, token
        )

    def _restore_midimap_records(
        self,
        path: str,
        chosen: Sequence[bkmod.DeviceRestoreRecord],
        sources: set[str],
    ) -> None:
        if not sources <= {"M-RAM", "M-CARD"}:
            self.notify_status(
                "restore refused: unsupported midimap source", refused=True
            )
            return
        if {"M-RAM", "M-CARD"} <= sources:
            self.notify_status(
                "restore refused: M-RAM and M-CARD both target the same "
                "M-RAM slots; choose one midimap source",
                refused=True,
            )
            return
        midimap_items = tuple(
            item for item in chosen if item.kind == banks.Kind.MIDIMAP
        )
        if len(midimap_items) == 1:
            item = midimap_items[0]
            plan = bkmod.RestorePlan(
                path=path,
                kind=bkmod.KIND_MIDIMAP,
                slot=str(banks.region("M-RAM").first + item.number),
                name=item.name,
                words=item.words,
            )
            self._restore_midimap_backup(plan)
            return
        self._restore_midimap_records_worker_entry(path, chosen)

    @staticmethod
    def _restore_source_conflict(regions: set[str]) -> str | None:
        for ram, card, label in _RESTORE_SOURCE_PAIRS:
            if ram in regions and card in regions:
                return (
                    "restore refused: choose either "
                    f"{ram} or {card} for {label}s; "
                    "card data maps to the matching RAM slots"
                )
        return None

    def _restore_midimap_records_worker_entry(
        self,
        path: str,
        items: Sequence[bkmod.DeviceRestoreRecord],
    ) -> None:
        """Restore several M-RAM records with one safety/read-back sweep."""
        refusal = self._editor.gate.refuse()
        if refusal is not None:
            self.notify_status(f"restore refused: {refusal}", refused=True)
            return
        if self._busy or not self._exchange.acquire(blocking=False):
            self.notify_status("restore refused: busy", refused=True)
            return
        indices = tuple(
            banks.region("M-RAM").first + item.number for item in items
        )
        words = tuple(item.words for item in items)
        self.notify_status(
            f"restoring {len(items)} M-RAM midimap(s) from "
            f"{literal(os.path.basename(path))}"
        )
        worker = self._restore_midimap_records_worker(indices, words)
        self._active_workers.add(id(worker))

    @work(thread=True)
    def _restore_midimap_records_worker(
        self,
        indices: tuple[int, ...],
        words: tuple[tuple[int, ...], ...],
    ) -> None:
        """**MIDI only** -- safety-copy, store and read back several maps."""
        previous: list[tuple[int, tuple[int, ...]]] = []
        results: list[tuple[int, bool, str]] = []
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                # Prepare every target before the first store.
                for index in indices:
                    current = tuple(self.device.read_midimap(index))
                    bkmod.save_midimap(
                        current,
                        device_id=self.device.device_id,
                        slot=index,
                        directory=self._backup_dir(),
                        source="emorphed (device restore safety)",
                    )
                    previous.append((index, current))
                for index, sent in zip(indices, words, strict=True):
                    self.device.send_midimap(index, list(sent))
                    stored = tuple(self.device.read_midimap(index))
                    agreed = sum(
                        a == b for a, b in zip(sent, stored, strict=False)
                    )
                    ok = len(stored) == len(sent) and agreed == len(sent)
                    results.append(
                        (
                            index,
                            ok,
                            f"read back {agreed}/{len(sent)} words agree",
                        )
                    )
                    if not ok:
                        break
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        self.call_from_thread(
            self._finish_midimap_records,
            previous,
            results,
            failure,
        )

    def _finish_midimap_records(
        self,
        previous: Sequence[tuple[int, tuple[int, ...]]],
        results: Sequence[tuple[int, bool, str]],
        failure: BaseException | None,
    ) -> None:
        if failure is not None:
            self.notify_status(
                f"restore midimaps failed: {literal(str(failure))}",
                refused=True,
            )
            return
        agreed = [result for result in results if result[1]]
        for index, old_words in previous[: len(agreed)]:
            self._push_change(MidimapChange(index, old_words))
        if len(agreed) == len(previous) and len(results) == len(previous):
            self._midimap_backed_up = True
            self.notify_status(
                f"restored {len(agreed)} M-RAM midimap(s); "
                "safety-copied and read back; z undoes"
            )
            return
        self.notify_status(
            f"restore midimaps incomplete: {len(agreed)} agreed, "
            f"{len(previous) - len(agreed)} not restored",
            refused=True,
        )

    def _start_restore_hyperpresets(
        self,
        targets: tuple[hypersend.SendTarget, ...],
        progress: HyperSendProgressScreen,
        token: object,
    ) -> None:
        if token is not self._send_token:
            return
        worker = self._restore_hyperpresets_worker(targets, progress, token)
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _restore_hyperpresets_worker(
        self,
        targets: tuple[hypersend.SendTarget, ...],
        progress: HyperSendProgressScreen,
        token: object,
    ) -> None:
        """**MIDI only** -- one fenced ``hypersend.execute`` sweep.

        Reads and safety-copies every H-RAM target, writes and reads each
        back, and stops at the first uncertain write. The safety copies go
        into a fresh directory via :func:`emu.hypersend.new_safety_dir`, so
        repeated restores never collide on a fixed path.
        """
        outcome: hypersend.SendOutcome | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                outcome = hypersend.execute(
                    self.device,
                    targets,
                    cancel=progress.cancel,
                    progress=lambda index, done, total, **counts: (
                        self.call_from_thread(
                            progress.update_progress,
                            index,
                            done,
                            total,
                            **counts,
                        )
                    ),
                )
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        self.call_from_thread(
            self._finish_restore_hyperpresets,
            progress,
            token,
            outcome,
            failure,
            targets,
        )

    def _finish_restore_hyperpresets(
        self,
        progress: HyperSendProgressScreen,
        token: object,
        outcome: hypersend.SendOutcome | None,
        failure: BaseException | None,
        targets: tuple[hypersend.SendTarget, ...],
    ) -> None:
        if not self._retire_send(progress, token):
            return
        if failure is not None:
            self.notify_status(
                f"restore hyperpresets failed: {literal(str(failure))}",
                refused=True,
            )
            return
        if outcome is None:
            self.notify_status(
                "restore hyperpresets failed: no outcome; nothing sent",
                refused=True,
            )
            return
        by_index = {
            target.index: msg.decode_name(
                msg.from_words(target.body)[: msg.NAME_CHARS]
            ).rstrip()
            for target in targets
        }
        previous = dict(outcome.previous)
        # Only agreed writes are undone and reflected as live names: an
        # uncertain slot's state is unknown, and an unattempted slot was
        # never touched, so neither gets an undo record or a name refresh.
        for index in outcome.sent:
            self._push_change(HyperpresetChange(index, previous[index]))
            self._note_live_preset_name(
                index, by_index[index], region_id="H-RAM"
            )
        if outcome.sent:
            self._refill_keeping_place()
        # The progress modal is already retired above, so its outcome
        # text would be lost with it. The recovery details therefore go
        # on the persistent status line -- failed slots and reasons,
        # unattempted slots, and the safety-copy directory even when
        # ``sent`` is empty -- and, when the restore is incomplete, into
        # a report screen that stays until the user closes it.
        sentence = _hyperpreset_restore_sentence(outcome)
        refused = bool(
            outcome.failures
            or outcome.unattempted
            or outcome.cancelled
            or not outcome.sent
        )
        self.notify_status(sentence, refused=refused)
        if refused and (
            outcome.failures
            or outcome.uncertain
            or outcome.unattempted
            or outcome.cancelled
        ):
            self.push_screen(
                ReportScreen(
                    "Restore hyperpresets",
                    _hyperpreset_restore_report(outcome),
                )
            )

    def _restore_preset_backup(self, plan: Any) -> None:
        try:
            index = int(plan.slot)
        except (TypeError, ValueError):
            self.notify_status(
                "restore refused: "
                f"{literal(os.path.basename(plan.path))} names no preset "
                "slot; nothing sent",
                refused=True,
            )
            return
        region = banks.region("P-RAM")
        if not region.first <= index <= region.last:
            self.notify_status(
                f"restore refused: preset {index} is not a writable P-RAM "
                "slot; nothing sent",
                refused=True,
            )
            return
        try:
            body = msg.to_words(plan.words)
            records.validate_body(body, banks.Kind.PRESET)
        except (ValueError, msg.ProtocolError) as exc:
            self.notify_status(
                f"restore refused: {literal(str(exc))}; nothing sent",
                refused=True,
            )
            return
        name = (
            plan.name or msg.decode_name(plan.words[: msg.NAME_CHARS]).rstrip()
        )
        number = index - region.first
        text = (
            f"Restore {region.id} {number:03d} from backup "
            f"{literal(os.path.basename(plan.path))} ({literal(name)})?\n"
            "This overwrites the stored preset. The target is read and "
            "safety-copied first; the write is read back, and it can be "
            "undone with z."
        )
        target = presetsend.SendTarget(
            index=index,
            body=body,
            name=name,
            source_label=f"backup {os.path.basename(plan.path)}",
        )
        self.push_screen(
            ConfirmScreen(text, confirm="Restore", danger=True),
            lambda yes: self._send_confirmed((target,), yes, None),
        )

    def _restore_midimap_backup(self, plan: Any) -> None:
        try:
            loc = int(plan.slot)
        except (TypeError, ValueError):
            self.notify_status(
                "restore refused: "
                f"{literal(os.path.basename(plan.path))} names no midimap "
                "location; nothing sent",
                refused=True,
            )
            return
        region = banks.region("M-RAM")
        if not region.first <= loc < region.first + region.count:
            self.notify_status(
                f"restore refused: midimap {loc} is outside writable "
                f"M-RAM {region.first:02d}-{region.last:02d}; card "
                "midimaps are not writable; nothing sent",
                refused=True,
            )
            return
        text = (
            f"Restore midimap M{loc:02d} from backup "
            f"{literal(os.path.basename(plan.path))} "
            f"({literal(plan.name or 'no name')})?\n"
            "This erases the stored midimap. It is read and safety-copied "
            "first; the store is read back, and it can be undone with z."
        )
        self.push_screen(
            ConfirmScreen(text, confirm="Restore", danger=True),
            lambda yes: self._restore_midimap_confirmed(loc, plan, yes),
        )

    def _restore_midimap_confirmed(
        self, loc: int, plan: Any, confirmed: bool | None
    ) -> None:
        if not confirmed:
            self.notify_status("restore cancelled; nothing sent")
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(f"restore refused: {refusal}", refused=True)
            return
        if self._busy or not self._exchange.acquire(blocking=False):
            self.notify_status("restore refused: busy", refused=True)
            return
        _worker = self._restore_midimap_backup_worker(loc, list(plan.words))
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _restore_midimap_backup_worker(
        self, loc: int, words: list[int]
    ) -> None:
        """**MIDI only** -- safety-copy the target, store, read it back."""
        failure: BaseException | None = None
        backup_failed: BaseException | None = None
        current: list[int] | None = None
        stored: list[int] | None = None
        try:
            with self._busy_gate:
                current = list(self.device.read_midimap(loc))
                try:
                    bkmod.save_midimap(
                        current,
                        device_id=self.device.device_id,
                        slot=loc,
                        directory=self._backup_dir(),
                        source="emorphed (midimap restore)",
                    )
                except Exception as exc:
                    backup_failed = exc
                else:
                    self.device.send_midimap(loc, list(words))
                    stored = list(self.device.read_midimap(loc))
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        self.call_from_thread(
            self._finish_midimap_restore,
            loc,
            list(words),
            stored,
            failure,
            backup_failed,
            current,
        )

    def _finish_midimap_restore(  # noqa: C901, PLR0913, PLR0917
        self,
        loc: int,
        words: list[int],
        stored: list[int] | None,
        failure: BaseException | None,
        backup_failed: BaseException | None,
        current: list[int] | None = None,
    ) -> None:
        top = getattr(self, "_edit_screen", None)
        if top is None:
            top = self.screen
        refused = True
        if failure is not None:
            sentence = f"restore failed: {failure}"
        elif backup_failed is not None:
            sentence = (
                f"restore refused: could not back up M{loc:02d}: "
                f"{backup_failed}; nothing sent"
            )
        elif stored is None or len(stored) != len(words):
            sentence = (
                f"restore M{loc:02d}: read-back was "
                f"{0 if stored is None else len(stored)} words, not "
                f"{len(words)}"
            )
        else:
            agreed = sum(
                1 for a, b in zip(words, stored, strict=False) if a == b
            )
            if agreed == len(words):
                refused = False
                self._remember_midimap_name(loc, words)
                opened = getattr(self, "_current_midimap_index", None) == loc
                if opened:
                    self._current_midimap_words = list(words)
                    self._mark_midimap_unstored(False)
                    if top is not None and hasattr(top, "update_params"):
                        params = {off: words[off] for off in range(len(words))}
                        with contextlib.suppress(Exception):
                            top.update_params(params)
                    if top is not None and hasattr(top, "set_unstored"):
                        with contextlib.suppress(Exception):
                            top.set_unstored(False)
                if current is not None and len(current) == len(words):
                    self._changes.append(MidimapChange(loc, tuple(current)))
                with contextlib.suppress(Exception):
                    self._after_midimap_edit()
                sentence = (
                    f"restored M{loc:02d} from backup "
                    f"(read back {agreed}/{len(words)} words agree); "
                    "z undoes"
                )
            else:
                sentence = (
                    f"restore M{loc:02d}: read-back disagreed "
                    f"({agreed}/{len(words)} words agree); nothing logged"
                )
        self.notify_status(sentence, refused=refused)
        if top is not None and hasattr(top, "say"):
            with contextlib.suppress(Exception):
                top.say(sentence, refused=refused)

    def action_midimap_edit(self) -> None:
        """Read the current midimap in a worker, then open the editor."""
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        _worker = self._read_midimap_worker()
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _read_midimap_worker(self) -> None:
        """**MIDI only** -- read the current midimap, then open the screen."""
        failure = None
        words = None
        index = 0
        assumed = False
        try:
            with self._busy_gate:
                cm = getattr(self.device, "current_midimap", None)
                _cm: int | None = cm
                assumed = _cm is None
                index = 0 if assumed else (_cm if _cm is not None else 0)
                words = self.device.read_midimap(index)
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if failure is not None:
            self.call_from_thread(
                self.notify_status, f"midimap: {failure}", refused=True
            )
            return
        self.call_from_thread(self._open_midimap_screen, index, words, assumed)

    def _re_read_midimap_scratch(self) -> None:
        """Re-read the scratch map (r inside the editor)."""
        if self._busy:
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        _worker = self._read_midimap_scratch_worker()
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _read_midimap_scratch_worker(self) -> None:
        """**MIDI only** -- 360 Parameter Requests against the scratch map."""
        failure = None
        values: list[int | None] | None = None
        try:
            with self._busy_gate:
                values = self.device.read_scratch_params()
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if failure is not None:
            self.call_from_thread(
                self.notify_status, f"re-read scratch: {failure}", refused=True
            )
            top = getattr(self, "_edit_screen", None)
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    self.call_later(
                        top.say, f"re-read scratch: {failure}", refused=True
                    )
            return
        if values is None:
            return
        silent = sum(v is None for v in values)
        self.call_from_thread(self._finish_re_read_scratch, values, silent)

    def _finish_re_read_scratch(self, values: list[Any], silent: int) -> None:
        top = getattr(self, "_edit_screen", None)
        # Update the screen cell-by-cell so rows that stayed silent keep
        # their previous value rather than disappearing.
        if top is not None and hasattr(top, "result"):
            for off, v in enumerate(values):
                if v is None:
                    continue
                with contextlib.suppress(Exception):
                    top.result(True, "", parameter_id=off, value=v)
        if getattr(self, "_current_midimap_words", None) is not None:
            for off, v in enumerate(values):
                if v is not None:
                    self._current_midimap_words[off] = v
        msg = (
            "re-read the scratch (360 parameter requests); "
            f"{silent} did not answer"
        )
        if top is not None and hasattr(top, "say"):
            with contextlib.suppress(Exception):
                top.say(msg)
        self.notify_status(msg)

    def _open_midimap_screen(  # noqa: C901, PLR0915
        self, index: int, words: list[int], assumed: bool = False
    ) -> None:
        self._current_midimap_index = index
        self._current_midimap_words = list(words)
        params = {off: words[off] for off in range(len(words))}
        import inspect

        from emorphed.midimapui import MidimapEditScreen

        editor = self._editor

        def _on_edit(offset: int, value: int) -> None:
            self._apply_parameter(offset, value)

        def _on_undo(count: int | None) -> None:
            # The undo body awaits a preset-restore worker, so it is
            # scheduled: awaiting it inside this key handler would hold the
            # App's message pump for the whole restore.
            self._schedule_undo(count)

        ui_kwargs: dict[str, Any] = {
            "on_edit": _on_edit,
            "on_re_read": self._re_read_midimap_scratch,
            "on_undo": _on_undo,
            "on_store": self._store_midimap,
        }
        # The parallel midimapui agent is adding on_name(text); wire it when
        # available and otherwise stay compatible with the old screen.
        sig = inspect.signature(MidimapEditScreen.__init__).parameters
        if "index" in sig:
            ui_kwargs["index"] = index
        if "on_name" in sig:
            ui_kwargs["on_name"] = self._apply_midimap_name
        if "name_for" in sig:
            ui_kwargs["name_for"] = lambda bank, number: (
                self.catalog.display_name(mm.channel_bank(bank), number)
            )
        if "on_channel" in sig:
            ui_kwargs["on_channel"] = self._apply_channel_preset
        if "on_pick" in sig:
            ui_kwargs["on_pick"] = self._open_preset_picker
        if "on_reset" in sig:
            ui_kwargs["on_reset"] = self._reset_midimap_to_default

        screen = MidimapEditScreen(editor, params, **ui_kwargs)
        self._edit_screen = screen
        self._midimap_unstored = False
        self._mark_midimap_unstored(False)

        original_close = screen.action_close

        def _guarded_close() -> None:
            unstored = (
                bool(self._midimap_unstored)
                or bool(getattr(screen, "_unstored", False))
                or bool(getattr(screen, "unstored", False))
            )
            if not unstored:
                original_close()
                return
            sentence = (
                "scratch edits are not stored; they will be lost on a "
                "power cycle"
            )
            self.notify_status(sentence, refused=True)
            if hasattr(screen, "say"):
                with contextlib.suppress(Exception):
                    screen.say(sentence, refused=True)

            def answered(confirmed: bool | None) -> None:
                if confirmed:
                    self._midimap_unstored = False
                    if hasattr(screen, "set_unstored"):
                        with contextlib.suppress(Exception):
                            screen.set_unstored(False)
                    with contextlib.suppress(Exception):
                        screen.dismiss(None)

            self.push_screen(
                ConfirmScreen(
                    "Closing now discards the scratch edits made this "
                    "session; they are not stored and will be lost on a "
                    "power cycle"
                ),
                answered,
            )

        screen.action_close = _guarded_close  # type: ignore[method-assign]
        self.push_screen(screen, self._after_midimap_edit)
        if assumed:
            msg = f"midimap {index} (assumed -- nothing selected this session)"
            self.call_later(screen.say, msg)
            self.notify_status(msg)
        else:
            self.call_later(screen.say, f"stored map (midimap {index})")

    def _open_preset_picker(self, channel: int) -> None:
        screen = PresetPickerScreen(self.catalog, favorites=self.favorites)

        def done(result: tuple[int, int] | None) -> None:
            if result is None:
                return
            bank, number = result
            self._apply_channel_preset(channel, bank, number)

        self.push_screen(screen, done)

    def _apply_midimap_name(self, text: str) -> None:
        """Write a midimap name through twelve parameter writes."""
        # Gate every character first (offsets 0..11) -- the same gate a single
        # parameter write goes through. Refuse the whole write on the first
        # refusal; nothing is sent in that case.
        padded = (text[:12] if len(text) > 12 else text).ljust(12)
        for off, char in enumerate(padded):
            refusal = self._editor.allow(off, ord(char))
            if refusal is not None:
                self.notify_status(refusal, refused=True)
                top = getattr(self, "_edit_screen", None)
                if top is None:
                    top = self.screen
                if top is not None and hasattr(top, "say"):
                    with contextlib.suppress(Exception):
                        top.say(refusal, refused=True)
                return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        _worker = self._write_midimap_name_worker(text)
        self._active_workers.add(id(_worker))

    def _apply_name_text(self, text: str) -> bool:
        """Restore a name (undo path): writes without a new undo record."""
        padded = (text[:12] if len(text) > 12 else text).ljust(12)
        for off, char in enumerate(padded):
            refusal = self._editor.allow(off, ord(char))
            if refusal is not None:
                self.notify_status(refusal, refused=True)
                top = getattr(self, "_edit_screen", None)
                if top is None:
                    top = self.screen
                if top is not None and hasattr(top, "say"):
                    with contextlib.suppress(Exception):
                        top.say(refusal, refused=True)
                return False
        if self._busy:
            self.notify_status("busy", refused=True)
            return False
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return False
        _worker = self._write_midimap_name_worker(text, record=False)
        self._active_workers.add(id(_worker))
        return True

    @work(thread=True)
    def _write_midimap_name_worker(  # noqa: C901
        self, text: str, record: bool = True
    ) -> None:
        """**MIDI only**: twelve writes, twelve reads, report agreement."""
        failure = None
        agreed = False
        mismatch = 0
        new_text = text
        try:
            with self._busy_gate:
                if not self._backup_before_write():
                    return
                words = list(
                    getattr(self, "_current_midimap_words", None) or [0] * 360
                )
                if len(words) < 360:
                    words = words + [0] * (360 - len(words))
                old_text = mm.name_of(words)
                new_words = mm.set_name(words, text)
                for off in range(12):
                    self.device.write_parameter(
                        mm.PARAM_BASE + off, new_words[off]
                    )
                read_back = [
                    self.device.read_parameter(mm.PARAM_BASE + off)
                    for off in range(12)
                ]
                expected = new_words[:12]
                agreed = read_back == expected
                mismatch = sum(
                    1
                    for a, b in zip(read_back, expected, strict=True)
                    if a != b
                )
                new_text = mm.name_of(new_words)
                if (
                    agreed
                    and getattr(self, "_current_midimap_words", None)
                    is not None
                ):
                    for off in range(12):
                        self._current_midimap_words[off] = new_words[off]
                if record and agreed:
                    self._push_change(NameChange(old_text, new_text))
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if failure is not None:
            sentence = f"name: {failure}"
            self.call_from_thread(self.notify_status, sentence, refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    self.call_from_thread(top.say, sentence, refused=True)
            return
        self.call_from_thread(
            self._finish_name_write, new_text, agreed, mismatch
        )

    def _finish_name_write(
        self, new_text: str, agreed: bool, mismatch: int
    ) -> None:
        top = getattr(self, "_edit_screen", None)
        if top is None:
            top = self.screen
        if (
            top is not None
            and hasattr(top, "update_params")
            and getattr(self, "_current_midimap_words", None) is not None
        ):
            words = self._current_midimap_words
            params = {off: words[off] for off in range(len(words))}
            with contextlib.suppress(Exception):
                top.update_params(params)
        shown_name = literal(new_text)
        if agreed:
            msg = f"name written: {shown_name!r}; read-back agreed (12/12)"
            self._mark_midimap_unstored(True)
            index = getattr(self, "_current_midimap_index", None)
            words_now = self._current_midimap_words
            if index is not None and words_now is not None:
                self._remember_midimap_name(index, list(words_now))
        else:
            msg = (
                f"name written: {shown_name!r}; read-back disagreed "
                f"({12 - mismatch}/12)"
            )
        if top is not None and hasattr(top, "say"):
            with contextlib.suppress(Exception):
                top.say(msg)
        self.notify_status(msg)

    def _apply_parameter(  # noqa: C901
        self, offset: int, value: int, *, record: bool = True
    ) -> bool:
        refusal = self._editor.allow(offset, value)
        if refusal is not None:
            self.notify_status(refusal, refused=True)
            top = self.screen
            if hasattr(top, "say"):
                try:
                    top.say(refusal, refused=True)
                except Exception:  # noqa: S110
                    pass
            if hasattr(top, "result"):
                try:
                    top.result(
                        False, refusal, parameter_id=offset, value=value
                    )
                except Exception:  # noqa: S110
                    pass
            return False
        if self._busy:
            self.notify_status("busy", refused=True)
            top = self.screen
            if hasattr(top, "result"):
                try:
                    top.result(False, "busy", parameter_id=offset, value=value)
                except Exception:  # noqa: S110
                    pass
            return False
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            top = self.screen
            if hasattr(top, "result"):
                try:
                    top.result(False, "busy", parameter_id=offset, value=value)
                except Exception:  # noqa: S110
                    pass
            return False
        _worker = self._apply_parameter_worker(offset, value, record)
        self._active_workers.add(id(_worker))
        return True

    @work(thread=True)
    def _apply_parameter_worker(
        self, offset: int, value: int, record: bool = True
    ) -> None:
        """**MIDI only**: write, then read back."""
        failure = None
        old = None
        read_back = None
        try:
            with self._busy_gate:
                param_id = mm.PARAM_BASE + offset
                old = self.device.read_parameter(param_id)
                if not self._backup_before_write():
                    return
                self.device.write_parameter(param_id, value)
                read_back = self.device.read_parameter(param_id)
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self._parameter_edited,
            offset,
            value,
            old,
            read_back,
            failure,
            record=record,
        )

    def _apply_channel_preset(  # noqa: C901
        self, channel: int, bank: int, number: int, *, record: bool = True
    ) -> bool:
        bank_offset = mm.channel_bank_offset(channel)
        program_offset = mm.channel_program_offset(channel)
        # Gate both offsets before anything else; refuse the whole pair on
        # the first refusal and send nothing.
        for offset, value in (
            (bank_offset, bank),
            (program_offset, number),
        ):
            refusal = self._editor.allow(offset, value)
            if refusal is not None:
                self.notify_status(refusal, refused=True)
                top = getattr(self, "_edit_screen", None)
                if top is None:
                    top = self.screen
                if top is not None and hasattr(top, "say"):
                    with contextlib.suppress(Exception):
                        top.say(refusal, refused=True)
                if top is not None and hasattr(top, "result"):
                    with contextlib.suppress(Exception):
                        top.result(
                            False, refusal, parameter_id=offset, value=value
                        )
                return False
        if self._busy:
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "result"):
                with contextlib.suppress(Exception):
                    top.result(
                        False, "busy", parameter_id=bank_offset, value=bank
                    )
            return False
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "result"):
                with contextlib.suppress(Exception):
                    top.result(
                        False, "busy", parameter_id=bank_offset, value=bank
                    )
            return False
        _worker = self._apply_channel_preset_worker(
            channel, bank, number, record=record
        )
        self._active_workers.add(id(_worker))
        return True

    @work(thread=True)
    def _apply_channel_preset_worker(
        self, channel: int, bank: int, number: int, *, record: bool = True
    ) -> None:
        """**MIDI only**: write the bank word, then the program word."""
        failure: BaseException | None = None
        old_bank: int | None = None
        old_number: int | None = None
        bank_read: int | None = None
        program_read: int | None = None
        try:
            with self._busy_gate:
                bank_offset = mm.channel_bank_offset(channel)
                program_offset = mm.channel_program_offset(channel)
                bank_param = mm.PARAM_BASE + bank_offset
                program_param = mm.PARAM_BASE + program_offset
                words = getattr(self, "_current_midimap_words", None)
                if words is not None and len(words) > program_offset:
                    old_bank = words[bank_offset]
                    old_number = words[program_offset]
                else:
                    old_bank = self.device.read_parameter(bank_param)
                    old_number = self.device.read_parameter(program_param)
                if not self._backup_before_write():
                    return
                self.device.write_parameter(bank_param, bank)
                bank_read = self.device.read_parameter(bank_param)
                self.device.write_parameter(program_param, number)
                program_read = self.device.read_parameter(program_param)
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self._finish_channel_preset_write,
            channel,
            bank,
            number,
            old_bank,
            old_number,
            bank_read,
            program_read,
            failure,
            record,
        )

    def _finish_channel_preset_write(  # noqa: PLR0913, PLR0917
        self,
        channel: int,
        bank: int,
        number: int,
        old_bank: int | None,
        old_number: int | None,
        bank_read: int | None,
        program_read: int | None,
        failure: BaseException | None,
        record: bool,
    ) -> None:
        bank_offset = mm.channel_bank_offset(channel)
        program_offset = mm.channel_program_offset(channel)
        if failure is not None:
            sentence = f"channel {channel} preset: {failure}"
            ok = False
        elif bank_read is None or program_read is None:
            sentence = (
                f"channel {channel} preset: the unit stayed silent "
                "(no read-back)"
            )
            ok = False
        else:
            agreed = bank_read == bank and program_read == number
            ok = agreed
            if agreed:
                if getattr(self, "_current_midimap_words", None) is not None:
                    self._current_midimap_words[bank_offset] = bank
                    self._current_midimap_words[program_offset] = number
                if record:
                    self._push_change(
                        ChannelPresetChange(
                            channel,
                            old_bank if old_bank is not None else bank,
                            old_number if old_number is not None else number,
                        )
                    )
                self._mark_midimap_unstored(True)
                sentence = (
                    f"channel {channel} preset written: "
                    f"bank {bank}, program {number}; read-back agreed"
                )
            else:
                sentence = (
                    f"channel {channel} preset: read-back disagreed "
                    f"(bank {bank_read!r} != {bank}, "
                    f"program {program_read!r} != {number}); "
                    "did not take"
                )
        refused = failure is not None or not ok
        self.notify_status(sentence, refused=refused)
        top = getattr(self, "_edit_screen", None)
        if top is None:
            top = self.screen
        if (
            top is not None
            and hasattr(top, "update_params")
            and getattr(self, "_current_midimap_words", None) is not None
        ):
            words = self._current_midimap_words
            params = {off: words[off] for off in range(len(words))}
            with contextlib.suppress(Exception):
                top.update_params(params)
        if top is not None and hasattr(top, "say"):
            with contextlib.suppress(Exception):
                top.say(sentence, refused=refused)

    def _mark_midimap_unstored(self, value: bool) -> None:
        """Track scratch edits and tell the editor screen (defensively)."""
        self._midimap_unstored = value
        screen = getattr(self, "_edit_screen", None)
        if screen is not None and hasattr(screen, "set_unstored"):
            with contextlib.suppress(Exception):
                screen.set_unstored(value)

    def _remember_midimap_name(self, index: int, words: list[int]) -> None:
        """Name a midimap in the catalog after a write.

        A rename, a store or a reset changes what the unit calls a midimap,
        but the browser's catalog is only refreshed by reading names off
        the unit. This keeps the one slot that changed in step, so the
        browser is not stale when the editor closes.
        """
        for region in banks.regions(banks.Kind.MIDIMAP):
            if region.first <= index <= region.last:
                try:
                    name = mm.name_of(words)
                except Exception:
                    return
                self.catalog.set_live_name(
                    region.id, index - region.first, name
                )
                return

    def _after_midimap_edit(self, _result: Any = None) -> None:
        """Reload the browser when the midimap editor closes.

        An edit can change a midimap's name (a rename, a store to another
        location, a reset to the default), so the slot pane is rebuilt from
        the catalog -- which the write paths above have kept in step --
        rather than left showing a name the unit no longer holds.
        """
        self._edit_screen = None
        if getattr(self, "_current_bank", None):
            with contextlib.suppress(Exception):
                self._refill_keeping_place()

    def _backup_before_write(self) -> bool:
        if self._midimap_backed_up:
            return True
        try:
            _cm = getattr(self.device, "current_midimap", None)
            index = 0 if _cm is None else _cm
            words = self.device.read_midimap(index)
            record = bkmod.save_midimap(
                words,
                device_id=self.device.device_id,
                slot=index,
                directory=self._backup_dir(),
                source="emorphed (midimap edit)",
            )
        except Exception as exc:
            self.call_from_thread(
                self.notify_status,
                f"could not back up the midimap: {exc}",
                refused=True,
            )
            return False
        self._midimap_backed_up = True
        self.call_from_thread(
            self.notify_status, f"backed up the midimap as {record.id}"
        )
        return True

    def _backup_dir(self) -> str | None:
        # config maybe; keep None default under data dir
        return None

    def _parameter_edited(  # noqa: PLR0913
        self,
        offset: int,
        value: int,
        old: int | None,
        read_back: int | None,
        failure: BaseException | None,
        *,
        record: bool = True,
    ) -> None:
        if failure is not None:
            sentence = f"offset {offset}: {failure}"
            ok = False
        elif read_back is None:
            sentence = (
                f"offset {offset}: the unit stayed silent (no read-back)"
            )
            ok = False
        else:
            rb = read_back
            old_val = old if old is not None else value
            ok, sentence = self._editor.finish(offset, value, rb, old=old_val)
            if ok and record:
                self._push_change(ParamChange(offset, old_val, value))
        self.notify_status(sentence, refused=not ok)
        top = self.screen
        if hasattr(top, "result"):
            try:
                top.result(ok, sentence, parameter_id=offset, value=value)
            except Exception:  # noqa: S110
                pass
        # update current words
        if ok and getattr(self, "_current_midimap_words", None) is not None:
            self._current_midimap_words[offset] = value
        if ok:
            self._mark_midimap_unstored(True)

    def _store_midimap(self) -> None:
        refusal = self._editor.gate.refuse()
        if refusal is not None:
            self.notify_status(refusal, refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say(refusal, refused=True)
            return
        if not self._midimap_backed_up:
            sentence = "store refused: no midimap backup this session"
            self.notify_status(sentence, refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say(sentence, refused=True)
            return
        _idx = getattr(self, "_current_midimap_index", None)
        if _idx is None:
            _cm = getattr(self.device, "current_midimap", None)
            _idx = 0 if _cm is None else _cm
        index = _idx
        words = list(getattr(self, "_current_midimap_words", []))

        def answered(loc: int | None) -> None:
            if loc is None:
                return
            # The picker chose a location by bank and name; the erase is
            # still the destructive step, so it keeps its own confirmation
            # (manual p.36).
            self.push_screen(
                ConfirmScreen(f"STORE to M{loc:02d}: erases what is there"),
                lambda confirmed: self._store_confirmed(
                    loc, words, confirmed, index=index
                ),
            )

        self.push_screen(
            MidimapPickerScreen(self.catalog, current=index),
            answered,
        )

    def _store_confirmed(
        self,
        loc: int,
        words: list[int],
        confirmed: bool | None,
        *,
        index: int | None = None,
    ) -> None:
        if not confirmed:
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say("busy", refused=True)
            return
        _worker = self._store_midimap_worker(loc, words, index=index)
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _store_midimap_worker(
        self,
        loc: int,
        words: list[int],
        index: int | None = None,
        *,
        record: bool = True,
        backup: bool = False,
    ) -> None:
        failure = None
        stored: list[int] | None = None
        final_words = list(words)
        old_words: list[int] | None = None
        try:
            with self._busy_gate:
                # Read the target's current words before sending, best-effort:
                # a failed read leaves ``old_words`` as ``None`` and the store
                # still proceeds.
                try:
                    old_words = list(self.device.read_midimap(loc))
                except Exception:
                    old_words = None
                if not final_words:
                    try:
                        final_words = list(
                            self.device.read_midimap(
                                0 if index is None else index
                            )
                        )
                    except Exception:
                        final_words = []
                if backup and old_words is not None:
                    # Best-effort backup of what is about to be overwritten.
                    with contextlib.suppress(Exception):
                        bkmod.save_midimap(
                            old_words,
                            device_id=self.device.device_id,
                            slot=loc,
                            directory=self._backup_dir(),
                            source="emorphed (midimap undo)",
                        )
                self.device.send_midimap(loc, final_words)
                stored = list(self.device.read_midimap(loc))
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self._finish_store,
            loc,
            final_words,
            stored,
            failure,
            old_words,
            record,
        )

    def _finish_store(  # noqa: PLR0913, PLR0917
        self,
        loc: int,
        words: list[int],
        stored: list[int] | None,
        failure: BaseException | None,
        old_words: list[int] | None = None,
        record: bool = True,
    ) -> None:
        top = getattr(self, "_edit_screen", None)
        if top is None:
            top = self.screen
        if failure is not None:
            sentence = f"store: {failure}"
            refused = True
        else:
            stored_list = stored if stored is not None else []
            total = len(words)
            if stored is None or total == 0 or len(stored_list) != total:
                sentence = (
                    f"store to M{loc:02d}: read-back was "
                    f"{len(stored_list)} words, not {total}; "
                    "did not take it"
                )
                refused = True
            else:
                agreed = sum(
                    1
                    for sent, got in zip(words, stored_list, strict=False)
                    if sent == got
                )
                if agreed == total and total > 0:
                    sentence = (
                        f"stored to M{loc:02d} -- survives a power cycle "
                        f"(read back {agreed}/{total} words)"
                    )
                    refused = False
                else:
                    sentence = (
                        f"store to M{loc:02d}: read-back disagreed "
                        f"({agreed}/{total} words agree); did not take it"
                    )
                    refused = True
        self.notify_status(sentence, refused=refused)
        if top is not None and hasattr(top, "say"):
            with contextlib.suppress(Exception):
                top.say(sentence, refused=refused)
        if not refused:
            self._mark_midimap_unstored(False)
            self._remember_midimap_name(loc, words)
            if record and old_words is not None and len(old_words) == 360:
                self._changes.append(MidimapChange(loc, tuple(old_words)))

    def _reset_midimap_to_default(self, index: int | None = None) -> None:
        """Reset a midimap to the factory default (the captured ``Dry`` map).

        The default is the application's captured factory-default midimap
        (``mm.DEFAULT_WORDS``, the unit's internal map named ``Dry``), not
        ``M00`` (which is an ordinary user map). A reset stores that map
        over the given location. It is a store, so it is fenced the same
        way -- a backup first, a confirmation that says what is erased, and
        a read-back. Like every write it is behind the gate: a locked gate
        refuses before the confirmation.

        When ``index`` is ``None`` the open editor's location is used
        (``self._current_midimap_index``, else ``device.current_midimap``,
        else ``0``), preserving the editor's behaviour.
        """
        refusal = self._editor.gate.refuse()
        if refusal is not None:
            self.notify_status(refusal, refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say(refusal, refused=True)
            return
        if index is None:
            _idx = getattr(self, "_current_midimap_index", None)
            if _idx is None:
                _cm = getattr(self.device, "current_midimap", None)
                _idx = 0 if _cm is None else _cm
            index = _idx

        def answered(confirmed: bool | None) -> None:
            if not confirmed:
                return
            if self._busy:
                self.notify_status("busy", refused=True)
                return
            if not self._exchange.acquire(blocking=False):
                self.notify_status("busy", refused=True)
                return
            _worker = self._reset_midimap_worker(index)
            self._active_workers.add(id(_worker))

        self.push_screen(
            ConfirmScreen(
                f"reset M{index:02d} to the factory default midimap? "
                f"this erases the map there"
            ),
            answered,
        )

    @work(thread=True)
    def _reset_midimap_worker(
        self, index: int, *, record: bool = True
    ) -> None:
        """**MIDI only** -- back up, write the captured default, store it."""
        failure: BaseException | None = None
        backup_failed: BaseException | None = None
        default: list[int] = []
        stored: list[int] | None = None
        current: list[int] = []
        try:
            with self._busy_gate:
                # Back up what is about to be overwritten first: a store
                # without a successful backup is not offered (the fence).
                current = list(self.device.read_midimap(index))
                try:
                    bkmod.save_midimap(
                        current,
                        device_id=self.device.device_id,
                        slot=index,
                        directory=self._backup_dir(),
                        source="emorphed (midimap reset)",
                    )
                except Exception as exc:
                    backup_failed = exc
                else:
                    self._midimap_backed_up = True
                    default = list(mm.DEFAULT_WORDS)
                    self.device.send_midimap(index, default)
                    stored = list(self.device.read_midimap(index))
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self._finish_reset,
            index,
            default,
            stored,
            failure,
            backup_failed,
            current,
            record,
        )

    def _finish_reset(  # noqa: PLR0913, PLR0917
        self,
        index: int,
        default: list[int],
        stored: list[int] | None,
        failure: BaseException | None,
        backup_failed: BaseException | None,
        current: list[int] | None = None,
        record: bool = True,
    ) -> None:
        top = getattr(self, "_edit_screen", None)
        if top is None:
            top = self.screen
        refused = True
        if failure is not None:
            sentence = f"reset: {failure}"
        elif backup_failed is not None:
            sentence = (
                f"reset refused: could not back up the midimap: "
                f"{backup_failed}"
            )
        elif stored is None or not default or len(stored) != len(default):
            sentence = (
                f"reset M{index:02d}: read-back was "
                f"{0 if stored is None else len(stored)} words, not "
                f"{len(default)}"
            )
        else:
            agreed = sum(
                1 for a, b in zip(default, stored, strict=False) if a == b
            )
            if agreed == len(default):
                refused = False
                self._current_midimap_words = list(default)
                self._midimap_unstored = False
                self._remember_midimap_name(index, default)
                if record and current is not None and len(current) == 360:
                    self._changes.append(MidimapChange(index, tuple(current)))
                if top is not None and hasattr(top, "update_params"):
                    params = {off: default[off] for off in range(len(default))}
                    with contextlib.suppress(Exception):
                        top.update_params(params)
                if top is not None and hasattr(top, "set_unstored"):
                    with contextlib.suppress(Exception):
                        top.set_unstored(False)
                with contextlib.suppress(Exception):
                    self._after_midimap_edit()
                sentence = (
                    f"reset M{index:02d} to the default midimap "
                    f"(read back {agreed}/{len(default)} words agree)"
                )
            else:
                sentence = (
                    f"reset M{index:02d}: read-back disagreed "
                    f"({agreed}/{len(default)} words agree)"
                )
        self.notify_status(sentence, refused=refused)
        if top is not None and hasattr(top, "say"):
            with contextlib.suppress(Exception):
                top.say(sentence, refused=refused)

    async def action_undo(self) -> None:
        self._schedule_undo(1)

    async def action_undo_all(self) -> None:
        self._schedule_undo(None)

    def _schedule_undo(self, count: int | None) -> None:
        """Start the undo as a task and return at once.

        ``_undo_master_edits`` awaits a preset- or hyperpreset-restore
        worker; awaiting it inside a key handler would stop the App
        processing messages until the restore finished, so it is scheduled
        instead. Not exclusive: a second press must not cancel the first
        task mid-restore, because the records it consumed from the log
        would be lost. The busy guard is what keeps a second press from
        racing the first.
        """
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        self.run_worker(self._undo_master_edits(count), group="undo")

    async def _restore_preset(
        self, index: int, words: tuple[int, ...]
    ) -> tuple[bool, str]:
        """Put one preset back (one send), with a read-back.

        The device work runs in a worker, and this awaits it: the slot is
        read and safety-copied before the write, the frame is sent, and the
        slot is re-read. Nothing is sent when the gate is locked, when
        busy, when the exchange cannot be acquired, or when the safety copy
        cannot be completed. ``z`` is the confirmation, so this is not
        logged again; the caller re-pushes the undo record on ``False``.
        """
        refusal = self._editor.gate.refuse()
        if refusal is not None:
            self.notify_status(refusal, refused=True)
            return False, refusal
        if self._busy or not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return False, "busy"
        worker = self._restore_preset_worker(index, words)
        self._active_workers.add(id(worker))
        try:
            ok, sentence = cast(tuple[bool, str], await worker.wait())
        except Exception as exc:  # WorkerFailed or an unexpected fault
            ok, sentence = False, f"restore preset {index:03d}: {exc}"
        finally:
            self._active_workers.discard(id(worker))
        self.notify_status(sentence, refused=not ok)
        return ok, sentence

    @work(thread=True)
    def _restore_preset_worker(
        self, index: int, words: tuple[int, ...]
    ) -> tuple[bool, str]:
        """Read, safety-copy, send and read back one preset (thread)."""
        ok = False
        sentence = ""
        try:
            with self._busy_gate:
                try:
                    current = list(self.device.read_preset(index))
                except _BRIDGE_ERRORS as exc:
                    raise ValueError(
                        f"cannot read the current preset; nothing sent: {exc}"
                    ) from exc
                if len(current) != msg.PRESET_WORDS:
                    raise ValueError(
                        f"the slot read {len(current)} words, not "
                        f"{msg.PRESET_WORDS}; nothing sent"
                    )
                try:
                    record = bkmod.save_preset(
                        current,
                        device_id=self.device.device_id,
                        slot=index,
                        directory=self._backup_dir(),
                        source="emorphed (preset undo)",
                    )
                except Exception as exc:
                    raise ValueError(
                        f"the safety copy failed; nothing sent: {exc}"
                    ) from exc
                error = getattr(record, "error", "")
                if error:
                    raise ValueError(
                        f"the safety copy failed; nothing sent: {error}"
                    )
                self.device.send_preset(index, list(words))
                stored = list(self.device.read_preset(index))
        except _BRIDGE_ERRORS as exc:
            sentence = f"restore preset {index:03d}: {exc}"
        else:
            agreed = sum(
                1
                for sent_word, got in zip(words, stored, strict=False)
                if sent_word == got
            )
            if len(stored) == len(words) and agreed == len(words):
                ok = True
                sentence = (
                    f"restored preset {index:03d} (read back {agreed}/"
                    f"{len(words)} words agree)"
                )
            else:
                sentence = (
                    f"restore preset {index:03d}: read-back disagreed "
                    f"({agreed}/{len(words)} words agree)"
                )
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        return ok, sentence

    async def _restore_hyperpreset(
        self, index: int, words: tuple[int, ...]
    ) -> tuple[bool, str]:
        """Put one stored hyperpreset back (one H-RAM write), with a read-back.

        This is the same fence a hyperpreset send uses, through
        :func:`emu.hypersend.execute`: the slot is read and safety-copied
        first, the 237 words are written, and all of them are read back.
        Only a full agreement is reported as restored; a write that
        errors, times out or disagrees leaves the slot uncertain and its
        undo record is kept by the caller. Nothing is sent when the gate
        is locked, when busy, or when the exchange cannot be acquired.
        ``z`` is the confirmation, so this is not logged again; the caller
        re-pushes the record on ``False``. The path is synthetic -- no
        hardware claim is made for it.
        """
        refusal = self._editor.gate.refuse()
        if refusal is not None:
            self.notify_status(refusal, refused=True)
            return False, refusal
        if self._busy or not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return False, "busy"
        worker = self._restore_hyperpreset_worker(index, words)
        self._active_workers.add(id(worker))
        try:
            ok, sentence = cast(tuple[bool, str], await worker.wait())
        except Exception as exc:  # WorkerFailed or an unexpected fault
            ok, sentence = False, f"restore hyperpreset {index:03d}: {exc}"
        finally:
            self._active_workers.discard(id(worker))
        self.notify_status(sentence, refused=not ok)
        return ok, sentence

    @work(thread=True)
    def _restore_hyperpreset_worker(
        self, index: int, words: tuple[int, ...]
    ) -> tuple[bool, str]:
        """Read, safety-copy, send and read back one hyperpreset (thread)."""
        try:
            with self._busy_gate:
                target = hypersend.SendTarget(
                    index=index,
                    body=msg.to_words(list(words)),
                    name="",
                    source_label=banks.region("H-RAM").id,
                )
                outcome = hypersend.execute(
                    self.device, (target,), directory=self._backup_dir()
                )
        except _BRIDGE_ERRORS as exc:
            return False, f"restore hyperpreset {index:03d}: {exc}"
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if index in outcome.sent:
            return (
                True,
                f"restored hyperpreset {index:03d} "
                f"(read back {msg.HYPERPRESET_WORDS}/"
                f"{msg.HYPERPRESET_WORDS} words agree); "
                f"safety copies in {outcome.backup_dir}",
            )
        reason = outcome.failures[0].reason if outcome.failures else "not sent"
        return (
            False,
            f"restore hyperpreset {index:03d}: {reason}; the slot is "
            "uncertain, so the undo record is kept",
        )

    def _restore_midimap(self, index: int, words: tuple[int, ...]) -> bool:  # noqa: C901
        """Restore a whole map to ``index`` (one store).

        Best-effort backup first, then a read-back (the store's fence). The
        ``z`` keypress is the confirmation; this is not logged, so a second
        ``z`` is a no-op. Returns ``False`` without sending when busy, when
        the write gate is locked, or when the exchange cannot be acquired.
        """
        refusal = self._editor.gate.refuse()
        if refusal is not None:
            self.notify_status(refusal, refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say(refusal, refused=True)
            return False
        if self._busy:
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say("busy", refused=True)
            return False
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            top = getattr(self, "_edit_screen", None)
            if top is None:
                top = self.screen
            if top is not None and hasattr(top, "say"):
                with contextlib.suppress(Exception):
                    top.say("busy", refused=True)
            return False

        # Synchronous restore with read-back verification
        import threading

        done_event = threading.Event()
        result: dict[str, Any] = {"ok": False, "sentence": ""}

        def on_done(ok: bool, sentence: str) -> None:
            result["ok"] = ok
            result["sentence"] = sentence
            done_event.set()

        # Run the worker synchronously by calling it directly
        # (we already hold the exchange lock)
        self._store_midimap_worker_sync(index, list(words), on_done=on_done)
        done_event.wait()

        if result["ok"]:
            self.notify_status(result["sentence"])
            return True
        else:
            self.notify_status(result["sentence"], refused=True)
            return False

    def _store_midimap_worker_sync(
        self, index: int, words: list[int], on_done: Any
    ) -> None:
        """Synchronous version of store worker for undo restore."""
        failure = None
        stored: list[int] | None = None
        try:
            with self._busy_gate:
                # Back up what is about to be overwritten first.
                current = list(self.device.read_midimap(index))
                try:
                    bkmod.save_midimap(
                        current,
                        device_id=self.device.device_id,
                        slot=index,
                        directory=self._backup_dir(),
                        source="emorphed (midimap undo)",
                    )
                except Exception:  # noqa: S110
                    # If backup fails, proceed but do not mark as backed up
                    pass
                else:
                    self._midimap_backed_up = True

                final_words = list(words)
                self.device.send_midimap(index, final_words)
                stored = list(self.device.read_midimap(index))
        except Exception as exc:
            failure = exc
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        if failure is not None:
            on_done(False, f"restore: {failure}")
            return

        stored_list = stored if stored is not None else []
        total = len(final_words)
        if stored is None or total == 0 or len(stored_list) != total:
            on_done(
                False,
                f"restore M{index:02d}: read-back was {len(stored_list)} "
                f"words, not {total}",
            )
            return

        agreed = sum(
            1
            for sent, got in zip(final_words, stored_list, strict=False)
            if sent == got
        )
        if agreed == total and total > 0:
            if (
                getattr(self, "_current_midimap_words", None) is not None
                and getattr(self, "_current_midimap_index", None) == index
            ):
                self._current_midimap_words = list(final_words)
            on_done(
                True,
                f"restored M{index:02d} (read back {agreed}/{total} "
                f"words agree)",
            )
        else:
            on_done(
                False,
                f"restore M{index:02d}: read-back disagreed "
                f"({agreed}/{total} words agree)",
            )

    async def _undo_master_edits(self, count: int | None = None) -> None:  # noqa: C901, PLR0912, PLR0915
        # P2: refuse before consuming when the write gate is locked and the
        # batch contains a ParamChange or NameChange.
        if self._busy:
            # A preset restore holds the exchange while it awaits its
            # worker; a second z must not plan against the same log.
            self.notify_status("busy", refused=True)
            return
        n = (
            len(self._changes)
            if count is None
            else min(count, len(self._changes))
        )
        newest = self._changes[-n:] if n > 0 else []
        gate_refusal = self._editor.gate.refuse()
        if gate_refusal is not None and any(
            isinstance(
                c,
                (
                    ParamChange,
                    NameChange,
                    ChannelPresetChange,
                    MidimapChange,
                    PresetChange,
                    HyperpresetChange,
                ),
            )
            for c in newest
        ):
            self.notify_status(gate_refusal, refused=True)
            return
        taken = self._undo_log.plan(
            len(self._changes) if count is None else count
        )
        if not taken:
            refusal = self._undo_log.last_refusal
            if refusal is not None:
                self.notify_status(refusal, refused=True)
            elif not self._changes:
                self.notify_status("nothing to undo")
            return
        favourites = 0
        ratings = 0
        tags_notes = 0
        params = 0
        names = 0
        channel_presets = 0
        midimaps = 0
        presets = 0
        hyperpresets = 0
        refusals: list[str] = []
        not_applied: list[Any] = []
        for position, record in enumerate(taken):
            change = record.payload
            if isinstance(change, FavouriteChange):
                favourites += 1
                self._undo_favourite(change)
            elif isinstance(change, RatingChange):
                ratings += 1
                self._undo_rating(change)
            elif isinstance(change, TagNoteChange):
                tags_notes += 1
                self._undo_tag_note(change)
            elif isinstance(change, ParamChange):
                if self._apply_parameter(
                    change.offset, change.old, record=False
                ):
                    params += 1
                else:
                    not_applied.append(record)
            elif isinstance(change, NameChange):
                if self._apply_name_text(change.old_text):
                    names += 1
                else:
                    not_applied.append(record)
            elif isinstance(change, ChannelPresetChange):
                if self._apply_channel_preset(
                    change.channel,
                    change.old_bank,
                    change.old_number,
                    record=False,
                ):
                    channel_presets += 1
                else:
                    not_applied.append(record)
            elif isinstance(change, MidimapChange):
                if self._restore_midimap(change.index, change.words):
                    midimaps += 1
                else:
                    not_applied.append(record)
            elif isinstance(change, PresetChange):
                try:
                    ok, why = await self._restore_preset(
                        change.index, change.words
                    )
                except asyncio.CancelledError:
                    # The records plan() consumed must go back on the log;
                    # a cancelled undo otherwise loses them. The restore in
                    # flight may still land, and re-running it is idempotent.
                    not_applied.append(record)
                    pending = not_applied + list(taken[position + 1 :])
                    for lost in reversed(pending):
                        self._undo_log.push(lost)
                    raise
                if ok:
                    presets += 1
                    self._note_live_preset_name(
                        change.index,
                        msg.decode_name(
                            tuple(change.words)[: msg.NAME_CHARS]
                        ).rstrip(),
                    )
                else:
                    not_applied.append(record)
                    if why:
                        refusals.append(why)
            elif isinstance(change, HyperpresetChange):
                try:
                    ok, why = await self._restore_hyperpreset(
                        change.index, change.words
                    )
                except asyncio.CancelledError:
                    # Same rule as a preset restore: a cancelled z must not
                    # lose the records plan() consumed. The write in flight
                    # may still land, and repeating it is idempotent.
                    not_applied.append(record)
                    pending = not_applied + list(taken[position + 1 :])
                    for lost in reversed(pending):
                        self._undo_log.push(lost)
                    raise
                if ok:
                    hyperpresets += 1
                    self._note_live_preset_name(
                        change.index,
                        msg.decode_name(
                            tuple(change.words)[: msg.NAME_CHARS]
                        ).rstrip(),
                        region_id="H-RAM",
                    )
                else:
                    not_applied.append(record)
                    if why:
                        refusals.append(why)
        # Push back what was not applied, oldest-first.
        for record in reversed(not_applied):
            self._undo_log.push(record)
        if self.favorites is not None or presets or hyperpresets:
            self._refill_keeping_place()
        parts = []
        if favourites:
            parts.append(
                f"{favourites} favourite{'s' if favourites != 1 else ''}"
            )
        if ratings:
            parts.append(f"{ratings} rating{'s' if ratings != 1 else ''}")
        if tags_notes:
            parts.append(
                f"{tags_notes} tag/note{'s' if tags_notes != 1 else ''}"
            )
        if params:
            parts.append(f"{params} parameter{'s' if params != 1 else ''}")
        if names:
            parts.append(f"{names} name{'s' if names != 1 else ''}")
        if channel_presets:
            parts.append(
                f"{channel_presets} channel "
                f"preset{'s' if channel_presets != 1 else ''}"
            )
        if midimaps:
            parts.append(f"{midimaps} midimap{'s' if midimaps != 1 else ''}")
        if presets:
            parts.append(f"{presets} preset{'s' if presets != 1 else ''}")
        if hyperpresets:
            parts.append(
                f"{hyperpresets} hyperpreset{'s' if hyperpresets != 1 else ''}"
            )
        if parts:
            text = "undid " + ", ".join(parts)
            if not_applied:
                text += (
                    f"; {len(not_applied)} could not be applied "
                    "-- press z again"
                )
                if refusals:
                    text += f" ({refusals[0]})"

        elif not_applied:
            text = f"{len(not_applied)} could not be applied -- press z again"
            if refusals:
                text += f" ({refusals[0]})"
        else:
            text = "undid"
        self.notify_status(text)

    def _undo_favourite(self, change: FavouriteChange) -> None:
        if self.favorites is None:
            return
        name = self.catalog.display_name(change.bank_id, change.number)
        self.favorites.toggle(change.bank_id, change.number, name=name)

    def _undo_rating(self, change: RatingChange) -> None:
        if self.favorites is None:
            return
        self.favorites.set_rating(
            change.bank_id, change.number, change.was_rating
        )

    def _undo_tag_note(self, change: TagNoteChange) -> None:
        if self.favorites is None:
            return
        text = change.old_text if change.old_text is not None else ""
        if change.field == "note":
            self.favorites.set_note(change.bank_id, change.number, text)
        else:
            self.favorites.set_tags(change.bank_id, change.number, text)

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="panes"):
            yield DataTable(id="bank-table", cursor_type="row")
            yield DataTable(id="slot-table", cursor_type="row")
        yield Static("", id="detail")
        yield Static("", id="status")
        # KEY_HINTS passed explicitly: the shared widget defaults to the
        # canonical family legend, and this tool's own hints -- `d device ID`
        # -- are its business, not the library's.
        yield KeyHints(KEY_HINTS)

    def on_mount(self) -> None:  # noqa: C901
        self.title = "emorphed"
        table = self.query_one("#bank-table", DataTable)
        for label, key in (
            ("region", "bank"),
            ("n", "n"),
            ("", "src"),
            ("♥", "fav"),
        ):
            table.add_column(label, key=key)
        for bank_id in self._bank_ids:
            entry = banks.region(bank_id)
            marked = len(self._favorite_keys(bank_id))
            table.add_row(
                entry.label,
                str(entry.count),
                (
                    "card"
                    if entry.needs_card
                    else ("" if entry.writable else "rom")
                ),
                # blank rather than "0": a column of zeroes is
                # noise, and the eye wants the few that differ
                str(marked) if marked else "",
                key=bank_id,
            )

        slots = self.query_one("#slot-table", DataTable)
        # The favourite marker leads the row rather than trailing it: it is
        # a gutter mark the eye runs down, and gluing it to the name would
        # carry it into anything that sorts or searches.
        for label, key in (
            ("♥", "fav"),
            ("#", "num"),
            ("name", "name"),
            # PC is the program number only under the default Program Map;
            # the detail line says so. LSB is the measured Bank Select (CC32)
            # value and MSB is the controller-0 byte the sequence holds at
            # zero (CLAUDE.md rule 5).
            ("PC", "pc"),
            ("LSB", "lsb"),
            ("MSB", "msb"),
            ("index", "index"),
        ):
            slots.add_column(label, key=key)
        # Open on the bank that was on screen last time: the left pane's
        # cursor has to sit on it before anything else moves, and its
        # row-highlighted event is safe because its bank is the one
        # already showing.
        table.move_cursor(row=self._bank_ids.index(self._current_bank))
        self._fill(self._current_bank)
        # The saved slot row, clamped to whatever this fill produced --
        # one use only, and only where the list has a row to take.
        saved_slot_cursor = self._saved_slot_cursor
        if saved_slot_cursor is not None and self._current:
            slots.move_cursor(
                row=min(saved_slot_cursor, len(self._current) - 1)
            )
        self._saved_slot_cursor = None
        if saved_slot_cursor is not None and self._current:
            slots.focus()
        else:
            table.focus()
        printed = len(self.catalog)
        live = self.catalog.live_count
        if printed and live:
            self.notify_status(
                f"{printed} names from the catalog · {live} read from the unit"
            )
        elif printed:
            self.notify_status(f"{printed} names from the catalog")
        elif live:
            # Not "no catalog": the unit supplied them, they are kept in
            # the sidecar, and saying otherwise read as "the scan never
            # made it" on every startup.
            self.notify_status(
                f"{live} names read from the unit (no printed catalog)"
            )
        else:
            self.notify_status(
                "no names yet -- press r to read the unit, or build a "
                "catalog with tools/extract_catalog.py"
            )
        if self._offer_scan:
            self.set_timer(0.6, self._maybe_offer_scan)
        if (
            self._verify_catalog_at_startup
            and not self._demo
            and (self.catalog or self.catalog.live_count)
        ):
            # The catalog painted this window; correct it from the unit in
            # the background once the first frame is up. Empty means the
            # scan offer handles the first run.
            self.set_timer(0.4, self._verify_catalog_now)

    # --- filling ------------------------------------------------------------

    def _favorite_keys(self, bank_id: str) -> set[int]:
        if self.favorites is None:
            return set()
        return self.favorites.keys_for_bank(bank_id)

    def _all_favourites(self) -> list[banks.Slot]:
        """Every favourite in every bank, in bank order then number.

        Built from the slots rather than from the favourites rows, so a row
        naming a bank this build does not know is skipped rather than
        breaking the list.
        """
        if self.favorites is None:
            return []
        wanted: dict[str, set[int]] = {}
        for favourite in self.favorites.all(order="bank"):
            wanted.setdefault(favourite.bank_id, set()).add(favourite.number)
        out: list[banks.Slot] = []
        for bank_id in banks.region_ids():
            numbers = wanted.get(bank_id)
            if not numbers:
                continue
            out.extend(e for e in banks.slots(bank_id) if e.number in numbers)
        return out

    def _visible(self, bank_id: str) -> list[banks.Slot]:
        if self.view_mode == VIEW_ALL_FAVOURITES:
            entries = self._all_favourites()
        else:
            entries = banks.slots(bank_id)
            if self.view_mode == VIEW_BANK_FAVOURITES:
                marked = self._favorite_keys(bank_id)
                entries = [e for e in entries if e.number in marked]
        return self._by_rating(entries)

    def _by_rating(self, entries: list[banks.Slot]) -> list[banks.Slot]:
        if self.rating_filter is None or self.favorites is None:
            return entries
        flt = self.rating_filter
        out = []
        for entry in entries:
            fav = self.favorites.get(entry.bank_id, entry.number)
            rating = fav.rating if fav is not None else 0
            if flt.at_least:
                if rating >= flt.stars:
                    out.append(entry)
            elif rating == flt.stars:
                out.append(entry)
        return out

    def action_rating_filter(self) -> None:
        current = self.rating_filter or RatingFilter(stars=0, at_least=False)

        def apply(value: RatingFilter | None) -> None:
            if value is None:
                return
            if value.stars == 0 and value.at_least:
                self.rating_filter = None
            else:
                self.rating_filter = value
            self._save_rating_filter()
            self._refill_keeping_place()

        self.push_screen(RatingFilterScreen(current), apply)

    def _save_rating_filter(self) -> None:
        if self._config_path is None:
            return
        try:
            from emu import config as _cfg

            if self.rating_filter is None:
                _cfg.save_ui_state("rating_stars", None, self._config_path)
                _cfg.save_ui_state("rating_at_least", None, self._config_path)
            else:
                _cfg.save_ui_state(
                    "rating_stars", self.rating_filter.stars, self._config_path
                )
                _cfg.save_ui_state(
                    "rating_at_least",
                    bool(self.rating_filter.at_least),
                    self._config_path,
                )
        except Exception:
            # The cache is best-effort.
            _ = None

    def _save_ui_state(
        self,
        *,
        bank_index: Any = UNSET,
        slot_cursor: Any = UNSET,
        view_mode: Any = UNSET,
        kind_view: Any = UNSET,
    ) -> None:
        """Persist UI state (bank, slot cursor, both cycling views).

        :data:`UNSET` forwards nothing, so saving the view leaves the
        bank position alone: the four keys are saved individually, and
        only the ones named matter this time. ``None`` is the family's
        "remove the key", and this helper never has a reason to spell
        it -- the browser remembers where it was, it does not forget.

        Only :class:`OSError` is swallowed -- a read-only directory or
        a full disk, where forgetting the position is better than
        refusing to run. A programming error (a list where an int
        belongs) raises and is heard.
        """
        if self._config_path is None:
            return
        from emu import config as _cfg

        try:
            for key, value in (
                ("bank_index", bank_index),
                ("slot_cursor", slot_cursor),
                ("view_mode", view_mode),
                ("kind_view", kind_view),
            ):
                if value is UNSET:
                    continue
                _cfg.save_ui_state(key, value, self._config_path)
        except OSError:
            pass

    def _cursor_entry(self) -> banks.Slot | None:
        """The row under the cursor, or None."""
        table = self.query_one("#slot-table", DataTable)
        row = table.cursor_row
        if not self._current or row is None or row >= len(self._current):
            return None
        return self._current[row]

    # --- initialising stored presets from the default ----------------------

    def action_init_slot(self) -> None:
        """``N``: initialise the slot under the cursor from P-ROM's default."""
        self._init_begin(whole_bank=False)

    def action_init_bank(self) -> None:
        """``ctrl+n``: initialise every P-RAM preset from P-ROM's default."""
        self._init_begin(whole_bank=True)

    def _init_begin(self, *, whole_bank: bool) -> None:
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(f"init refused: {refusal}", refused=True)
            return
        if self._busy:
            self.notify_status("init refused: busy", refused=True)
            return
        region = banks.region("P-RAM")
        if whole_bank:
            if self._current_bank != region.id:
                self.notify_status(
                    f"init bank refused: only {region.id} holds writable "
                    f"presets; {self._current_bank} has no write message "
                    "in this build",
                    refused=True,
                )
                return
            indices = list(range(region.first, region.last + 1))
            text = (
                f"Initialise all {len(indices)} {region.id} presets from "
                "the unit's default preset (P-ROM 127)?\n"
                "Every stored P-RAM preset is replaced. Every target is read "
                "and safety-copied first; each write is read back, and an "
                "agreed one can be undone with z."
            )
        else:
            entry = self._cursor_entry()
            if entry is None:
                self.notify_status(
                    "init refused: no slot under the cursor", refused=True
                )
                return
            if entry.kind != banks.Kind.PRESET or entry.bank_id != region.id:
                self.notify_status(
                    f"init refused: only {region.id} presets can be "
                    f"initialised; {entry.bank_id} is not writable",
                    refused=True,
                )
                return
            indices = [entry.index]
            number = entry.index - region.first
            text = (
                f"Initialise {region.id} {number:03d} from the unit's "
                "default preset (P-ROM 127)?\n"
                "This overwrites the stored preset. The target is read and "
                "safety-copied first; the write is read back, and it can "
                "be undone with z."
            )
        self.push_screen(
            ConfirmScreen(text, confirm="Initialise", danger=True),
            lambda yes: self._init_confirmed(indices, yes),
        )

    def _init_confirmed(
        self, indices: list[int], confirmed: bool | None
    ) -> None:
        if not confirmed:
            self.notify_status("init cancelled; nothing sent")
            return
        refusal = self._gate.refuse()
        if refusal is not None:
            self.notify_status(f"init refused: {refusal}", refused=True)
            return
        if self._busy or not self._exchange.acquire(blocking=False):
            self.notify_status("init refused: busy", refused=True)
            return
        _worker = self._init_default_worker(indices)
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _init_default_worker(self, indices: list[int]) -> None:
        """**MIDI only.** Read the unit's own default preset once."""
        words: list[int] | None = None
        failure: BaseException | None = None
        try:
            with self._busy_gate:
                words = self.device.read_preset(DEFAULT_PRESET_INDEX)
        except _BRIDGE_ERRORS as exc:
            failure = exc
        finally:
            self._exchange.release()
            with contextlib.suppress(Exception):
                self._active_workers.discard(id(get_current_worker()))
        self.call_from_thread(
            self._init_default_ready, indices, words, failure
        )

    def _init_default_ready(
        self,
        indices: list[int],
        words: list[int] | None,
        failure: BaseException | None,
    ) -> None:
        if failure is not None or words is None:
            reason = str(failure) if failure is not None else "no reply"
            self.notify_status(
                "init refused: could not read the default preset "
                f"(P-ROM 127): {reason}; nothing sent",
                refused=True,
            )
            return
        try:
            body = msg.to_words(words)
            records.validate_body(body, banks.Kind.PRESET)
        except (ValueError, msg.ProtocolError) as exc:
            self.notify_status(
                f"init refused: the default preset did not read back as a "
                f"valid preset: {exc}; nothing sent",
                refused=True,
            )
            return
        name = msg.decode_name(words[: msg.NAME_CHARS]).rstrip()
        targets = tuple(
            presetsend.SendTarget(
                index=index,
                body=body,
                name=name,
                source_label="P-ROM 127",
            )
            for index in indices
        )
        self._send_confirmed(targets, True, None)

    def action_reset_midimap(self) -> None:
        entry = self._cursor_entry()
        if entry is None:
            return
        if entry.kind != banks.Kind.MIDIMAP:
            self.notify_status(
                "only a midimap can be reset to its default", refused=True
            )
            return
        self._reset_midimap_to_default(entry.index)

    # --- the send channel ---------------------------------------------------

    def _channel(self) -> int:
        return getattr(self.device, "channel", 0)

    def _set_channel(self, channel: int) -> None:
        """Change the channel selections are sent on, and remember it."""
        channel = max(0, min(15, channel))
        try:
            self.device.channel = channel
        except Exception:
            self.notify_status(
                "this device has no settable channel", refused=True
            )
            return
        self._remember_channel(channel)
        self.notify_status(f"sending on MIDI channel {channel + 1}")

    def _remember_channel(self, channel: int) -> None:
        """Save it for next time. Only OSError is swallowed."""
        if getattr(self, "_config_path", None) is None:
            return
        from emu import config

        try:
            config.save_channel(channel, self._config_path)
        except OSError:
            pass

    def action_channel_up(self) -> None:
        self._set_channel(self._channel() + 1)

    def action_channel_down(self) -> None:
        self._set_channel(self._channel() - 1)

    def action_pick_device_id(self) -> None:
        """Set the SysEx device ID. Not the MIDI channel: this instrument
        has both and they are set in different places on it."""

        def done(text: str | None) -> None:
            if not text:
                return
            try:
                value = int(text)
            except ValueError:
                self.notify_status(
                    f"{literal(text)!r} is not a number", refused=True
                )
                return
            if not 0 <= value <= 15:
                self.notify_status("a device ID is 0-15", refused=True)
                return
            self.device.device_id = value
            self._remember_device_id(value)
            self.notify_status(f"device ID {value}")

        self.push_screen(
            PromptScreen(
                "SysEx device ID (0-15), not the MIDI channel:",
                str(getattr(self.device, "device_id", 0)),
            ),
            done,
        )

    def _remember_device_id(self, value: int) -> None:
        if self._config_path is None:
            return
        from emu import config

        try:
            config.save_device_id(value, self._config_path)
        except OSError:
            pass

    def action_pick_channel(self) -> None:
        def apply(text: str | None) -> None:
            if not text:
                return
            try:
                value = int(text)
            except ValueError:
                self.notify_status(
                    f"{literal(text)!r} is not a number", refused=True
                )
                return
            if not 1 <= value <= 16:
                self.notify_status("MIDI channels are 1-16", refused=True)
                return
            self._set_channel(value - 1)

        self.push_screen(
            PromptScreen("MIDI channel (1-16):", str(self._channel() + 1)),
            apply,
        )

    def action_toggle_favorite(self) -> None:
        """Mark or unmark the slot under the cursor. Sends no MIDI."""
        if self.favorites is None:
            self.notify_status("no favourites database")
            return
        table = self.query_one("#slot-table", DataTable)
        row = table.cursor_row
        if not self._current or row is None or row >= len(self._current):
            return
        entry = self._current[row]
        # entry.bank_id, not self._current_bank. In the all-favourites view
        # the rows come from every bank while the bank pane sits on one of
        # them, so using the pane's bank favourited a slot the user was not
        # looking at and left the one they were. _fill has always read the
        # row's own bank; these did not.
        bank_id = entry.bank_id
        name = self.catalog.display_name(bank_id, entry.number)
        # Favorites.toggle, not remove-then-add: un-favouriting keeps
        # the row so a rating, tags, a note and the original date
        # survive being toggled off and on. As a delete followed by a
        # fresh add this destroyed all four, and this is one keystroke.
        was = self.favorites.get(bank_id, entry.number) is not None
        now = self.favorites.toggle(bank_id, entry.number, name=name)
        self._push_change(FavouriteChange(bank_id, entry.number, was))
        self.notify_status(
            f"{'favourited' if now else 'unfavourited'} {literal(name)}"
        )
        self._refill_keeping_place()

    def _favourite_under_cursor(
        self,
    ) -> tuple[tuple[str, int] | None, Favorite | None]:
        """The favourite row for the slot under the cursor, if there is one.

        Tags and notes hang off a favourite, so there is nothing to attach
        them to until `f` has been pressed. Saying so is better than
        silently creating one: the user asked to annotate, not to favourite.
        """
        entry = self._cursor_entry()
        if entry is None or self.favorites is None:
            return None, None
        # The row's bank, for the reason action_toggle_favorite gives: in
        # the all-favourites view a tag or a note written against the bank
        # pane's bank lands on a different slot than the one on screen.
        bank_id = entry.bank_id
        number = entry.number
        return (bank_id, number), self.favorites.get(bank_id, number)

    def action_edit_tags(self) -> None:
        if self.favorites is None:
            return
        favorites = self.favorites
        where, existing = self._favourite_under_cursor()
        if where is None:
            return
        if existing is None:
            self.notify_status(
                "not a favourite yet -- press f first", refused=True
            )
            return

        def apply(value: str | None) -> None:
            if value is None:
                return
            old = existing.tags
            favorites.set_tags(where[0], where[1], value)
            self._push_change(
                TagNoteChange(where[0], where[1], "tags", old=old)
            )
            self._refill_keeping_place()
            self.notify_status("tags set")

        self.push_screen(
            PromptScreen("Tags (comma separated):", existing.tags), apply
        )

    def action_edit_note(self) -> None:
        if self.favorites is None:
            return
        favorites = self.favorites
        where, existing = self._favourite_under_cursor()
        if where is None:
            return
        if existing is None:
            self.notify_status(
                "not a favourite yet -- press f first", refused=True
            )
            return

        def apply(value: str | None) -> None:
            if value is None:
                return
            old = existing.note
            favorites.set_note(where[0], where[1], value)
            self._push_change(
                TagNoteChange(where[0], where[1], "note", old=old)
            )
            self._refill_keeping_place()
            self.notify_status("note set")

        self.push_screen(PromptScreen("Note:", existing.note), apply)

    def action_cycle_favorites(self) -> None:
        """Step: all slots -> this bank's favourites -> every favourite.

        Always exactly three steps, even when a view is empty: skipping one
        to be helpful makes a keypress land somewhere different depending on
        what happens to be favourited.
        """
        if self.favorites is None:
            self.notify_status("no favourites database")
            return
        index = VIEW_CYCLE.index(self.view_mode)
        self.view_mode = VIEW_CYCLE[(index + 1) % len(VIEW_CYCLE)]
        self._save_ui_state(view_mode=self.view_mode)
        self._refill_keeping_place()
        shown = len(self._current)
        if self.view_mode == VIEW_ALL:
            self.notify_status(VIEW_LABELS[self.view_mode])
        elif not shown:
            where = (
                "this bank"
                if self.view_mode == VIEW_BANK_FAVOURITES
                else "any bank"
            )
            self.notify_status(
                f"{VIEW_LABELS[self.view_mode]} - nothing favourited in "
                f"{where} yet"
            )
        else:
            self.notify_status(f"{VIEW_LABELS[self.view_mode]} - {shown}")

    def _refill_keeping_place(self) -> None:
        table = self.query_one("#slot-table", DataTable)
        row = table.cursor_row or 0
        self._fill(self._current_bank)
        if self._current:
            table.move_cursor(row=min(row, len(self._current) - 1))

    def _fill(self, bank_id: str) -> None:
        table = self.query_one("#slot-table", DataTable)
        self._current_bank = bank_id
        self._current = self._visible(bank_id)
        marked = self._favorite_keys(bank_id)
        self._filling = True
        try:
            table.clear()
            for entry in self._current:
                name = literal(
                    self.catalog.display_name(entry.bank_id, entry.number)
                )
                if self.catalog.differs(entry.bank_id, entry.number):
                    shown = f"[b]{name}[/b] [dim]*[/dim]"
                elif self.catalog.is_live(entry.bank_id, entry.number):
                    shown = f"[b]{name}[/b]"
                else:
                    shown = name
                here = (
                    self._favorite_keys(entry.bank_id)
                    if self.view_mode == VIEW_ALL_FAVOURITES
                    else marked
                )
                if entry.kind == banks.Kind.MIDIMAP:
                    # A midimap has no Program Change and no Bank Select
                    # bank; System Exclusive is the only way to it. Blanks,
                    # never an invented number.
                    pc = lsb = msb = ""
                else:
                    pc = str(entry.program_change)
                    lsb = str(entry.bank_select)
                    msb = "0"
                table.add_row(
                    "[b]♥[/b]" if entry.number in here else "",
                    f"{entry.number:03d}",
                    shown,
                    pc,
                    lsb,
                    msb,
                    str(entry.index),
                    key=entry.key,
                )
        finally:
            self._filling = False
        self._detail(0)

    def _detail(self, row: int) -> None:
        if not self._current or row >= len(self._current):
            self.query_one("#detail", Static).update("")
            return
        entry = self._current[row]
        name = literal(self.catalog.display_name(entry.bank_id, entry.number))
        source = (
            "read from the unit"
            if self.catalog.is_live(entry.bank_id, entry.number)
            else "from the catalog"
        )
        if entry.region.needs_card:
            source += " · needs a card fitted"
        if entry.kind == banks.Kind.PRESET:
            bank = banks.bank_of(entry.kind, entry.index)
            how = (
                f"PC [b]{entry.number}[/b] [dim](under the default "
                f"Program Map)[/dim] · Bank Select LSB [b]{bank}[/b] · "
                f"MSB [b]0[/b]"
            )
        elif entry.kind == banks.Kind.MIDIMAP:
            how = (
                "[dim]no program change reaches a midimap; System "
                "Exclusive is the only way[/dim]"
            )
        else:
            bank = banks.bank_select_bank(entry.bank_id)
            how = (
                f"PC [b]{entry.number}[/b] [dim](under the default "
                f"Program Map)[/dim] · Bank Select LSB [b]{bank}[/b] · "
                f"MSB [b]0[/b]"
            )
        self.query_one("#detail", Static).update(
            f"[b]{entry.display}[/b]  {name}   [dim]index "
            f"{entry.index}[/dim]\n{how} · {source}"
        )

    def notify_status(self, message: str, *, refused: bool = False) -> None:
        """Say the last thing; a refusal goes red and bold.

        The family's shape (rxved): the widget carries a ``refused`` class
        rather than a text prefix, so a locked write gate is a red bar the
        eye cannot miss instead of another grey status line.
        """
        status = self.query_one("#status", Static)
        status.update(message)
        status.set_class(refused, "refused")

    # --- navigation ---------------------------------------------------------

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        if self._filling:
            return
        if event.data_table.id == "bank-table":
            row = event.cursor_row
            if 0 <= row < len(self._bank_ids):
                bank_id = self._bank_ids[row]
                # Idempotent on purpose. `_filling` cannot guard this --
                # the message is delivered after the flag is cleared --
                # so the handler has to be safe to receive for the bank
                # it is already showing. Saving is part of that: it
                # rewrites the same value, which is what idempotent
                # means to a cache.
                if bank_id != self._current_bank:
                    self._fill(bank_id)
                    self._save_ui_state(bank_index=row)
        elif event.data_table.id == "slot-table":
            self._detail(event.cursor_row)
            # Only save the slot cursor when the slot table is focused --
            # the user is actively navigating. Programmatic cursor moves
            # during startup (while the bank pane has focus) must not
            # overwrite the saved position they are busy restoring.
            if event.data_table.has_focus:
                self._save_ui_state(slot_cursor=event.cursor_row)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Enter on a slot. It arrives here, not as a binding."""
        if event.data_table.id == "slot-table":
            self.action_select()

    def action_switch_pane(self) -> None:
        left = self.query_one("#bank-table", DataTable)
        right = self.query_one("#slot-table", DataTable)
        (right if left.has_focus else left).focus()

    def action_cycle_kind(self) -> None:
        """Cycle the right pane's view: preset -> hyperpreset -> midimap.

        A pure read-side switch: it sends nothing to the unit. It only
        changes which kind's slots are being browsed (and which kind the
        next `r` would read), so there is no sound and no MIDI.
        """
        kinds = list(banks.Kind.ALL)
        current = getattr(self, "kind_view", banks.Kind.PRESET)
        idx = kinds.index(current)
        nxt = kinds[(idx + 1) % len(kinds)]
        self.kind_view = nxt
        self._kind_view = nxt
        self._save_ui_state(kind_view=nxt)
        # Land on the first region of the newly selected kind.
        ids = banks.region_ids(nxt)
        if ids:
            self._current_bank = ids[0]
            self._fill(self._current_bank)
        self.notify_status(f"{nxt} view")

    # --- operations ---------------------------------------------------------

    def action_select(self) -> None:
        table = self.query_one("#slot-table", DataTable)
        row = table.cursor_row
        if not 0 <= row < len(self._current):
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        entry = self._current[row]
        if entry.kind == banks.Kind.MIDIMAP:
            # A midimap has no program change, but it can be made current
            # over System Exclusive -- two frames, per the manual's
            # page 159. That changes what plays, so it gets its own
            # confirmation before anything is sent.
            self._confirm_midimap(entry)
            return
        if entry.kind not in (
            banks.Kind.PRESET,
            banks.Kind.HYPERPRESET,
        ):
            self.notify_status(
                f"a {entry.kind} is not selected with a program change; "
                f"only presets and hyperpresets are",
                refused=True,
            )
            return
        # Claim the one exchange on the main thread before spawning: a
        # @work method returns at once, so two quick presses would
        # otherwise both pass.
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        _worker = self._select_worker(entry)
        self._active_workers.add(id(_worker))

    def _confirm_midimap(self, entry: banks.Slot) -> None:
        midimap_name = f"M{entry.index:02d}"
        prompt = (
            f"make Midimap {midimap_name} current on the unit; "
            f"this switches it to Multi mode and changes what plays"
        )
        self.push_screen(
            ConfirmScreen(prompt),
            lambda confirmed: self._midimap_answered(entry, confirmed),
        )

    def _midimap_answered(
        self, entry: banks.Slot, confirmed: bool | None
    ) -> None:
        if not confirmed:
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        _worker = self._select_midimap_worker(entry)
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _select_worker(self, entry: banks.Slot) -> None:
        """**MIDI only.** The gate tracks the exchange in progress."""
        try:
            with self._busy_gate:
                self.device.select(entry)
        except _BRIDGE_ERRORS as exc:
            self.call_from_thread(
                self.notify_status, f"select: {exc}", refused=True
            )
            return
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self.notify_status,
            f"selected {entry.display} — Bank Select (CC32) "
            f"{banks.bank_select_bank(entry.bank_id)} then Program Change "
            f"{entry.number} on channel {self.device.channel + 1}; "
            f"that number reaches it under the default Program Map",
        )

    @work(thread=True)
    def _select_midimap_worker(self, entry: banks.Slot) -> None:
        """**MIDI only.** Makes a midimap current. The gate tracks
        the exchange in progress."""
        try:
            with self._busy_gate:
                self.device.select_midimap(entry.index)
        except _BRIDGE_ERRORS as exc:
            self.call_from_thread(
                self.notify_status, f"select midimap: {exc}", refused=True
            )
            return
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self.notify_status,
            f"made Midimap M{entry.index:02d} current on the unit",
        )

    def action_read_names(self) -> None:
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        entry = banks.region(self._current_bank)
        _worker = self._read_worker(entry.kind)
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _read_worker(self, kind: str) -> None:
        """**MIDI only** -- the catalog is updated on the main thread.

        One request for the whole kind. The gate tracks the exchange in
        progress.
        """
        try:
            with self._busy_gate:
                self.call_from_thread(
                    self.notify_status,
                    f"asking for every {kind} name in one message (silent)...",
                )
                names = self.device.names(kind)
        except _BRIDGE_ERRORS as exc:
            self.call_from_thread(
                self.notify_status, f"read: {exc}", refused=True
            )
            return
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(self._adopt_kind, kind, names)

    def _verify_catalog_now(self) -> None:
        """Re-read every kind's names once, in the background, with progress.

        The catalog on disk is a cache: it paints the window, but it can be
        a day old. This corrects it from the unit -- one list request per
        kind, silent -- without blocking the first frame and without moving
        the cursor. It holds the one exchange while it runs, so a progress
        modal says so and owns the keys; escape/q stops after the list in
        flight. If the wire is already busy it does not run this time.
        """
        if self._demo:
            return
        if self._busy:
            return
        if not self._exchange.acquire(blocking=False):
            return
        progress = StartupProgressScreen(tuple(banks.Kind.ALL))
        token = object()
        self._startup_token = token
        self._startup_progress = progress
        self._capture_cancels.add(progress.cancel)
        try:
            self.push_screen(progress)
        except Exception:
            self._capture_cancels.discard(progress.cancel)
            self._startup_token = None
            self._startup_progress = None
            self._exchange.release()
            raise
        worker = self._verify_catalog_worker(progress, token)
        self._active_workers.add(id(worker))
        if worker.is_finished:
            self._active_workers.discard(id(worker))

    @work(thread=True)
    def _verify_catalog_worker(
        self, progress: StartupProgressScreen, token: object
    ) -> None:
        """**MIDI only** -- all three name lists, best-effort.

        Whatever was read last time is already on screen when this runs, so
        it only ever *corrects* the display. A failure keeps the stored names
        (and says so); the progress modal reports each kind as it lands.
        Cancellation is between lists, after the reply in flight.
        """
        kinds = tuple(banks.Kind.ALL)
        total = len(kinds)
        cancelled = False
        try:
            with self._busy_gate:
                for done, kind in enumerate(kinds, start=1):
                    if progress.cancel.is_set():
                        cancelled = True
                        break
                    try:
                        names = self.device.names(kind)
                    except _BRIDGE_ERRORS as exc:
                        self.call_from_thread(
                            self.notify_status,
                            f"could not verify {kind} names ({exc}); "
                            f"keeping the ones read last time",
                            refused=True,
                        )
                        self.call_from_thread(
                            progress.set_progress, kind, done, total
                        )
                        if progress.cancel.is_set():
                            cancelled = True
                            break
                        continue
                    self.call_from_thread(
                        self._startup_kind_done,
                        progress,
                        kind,
                        names,
                        done,
                        total,
                    )
                    if progress.cancel.is_set():
                        cancelled = True
                        break
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(
            self._finish_startup_verify, progress, token, cancelled
        )

    def _startup_kind_done(
        self,
        progress: StartupProgressScreen,
        kind: str,
        names: list[str],
        done: int,
        total: int,
    ) -> None:
        self._adopt_kind_quiet(kind, names)
        progress.set_progress(kind, done, total)

    def _finish_startup_verify(
        self,
        progress: StartupProgressScreen,
        token: object,
        cancelled: bool,
    ) -> None:
        if token is not self._startup_token:
            return
        self._startup_token = None
        self._startup_progress = None
        self._capture_cancels.discard(progress.cancel)
        with contextlib.suppress(Exception):
            if self.screen is progress:
                self.pop_screen()
        if cancelled:
            self.notify_status(
                "name check stopped; the names already shown stay"
            )
        else:
            self.notify_status("names checked against the unit")

    def _adopt_kind_quiet(self, kind: str, names: list[str]) -> None:
        self._adopt_kind(kind, names, quiet=True)

    def _adopt_kind(  # noqa: C901, PLR0912
        self, kind: str, names: list[str], *, quiet: bool = False
    ) -> None:
        """File a flat list of names back into the regions it spans.

        The reply is "every preset, in the order they appear" -- one list
        across RAM, ROM and card. Splitting it by region here is the only
        place that mapping exists, and it has to skip the regions a
        missing card leaves out, which is why it walks the returned length
        rather than the declared one.
        """
        adopted = 0
        cursor = 0
        for region in banks.regions(kind):
            for number in range(region.count):
                if cursor >= len(names):
                    break
                self.catalog.set_live_name(
                    region.id, number, names[cursor].rstrip()
                )
                cursor += 1
                adopted += 1
        if self.favorites is not None:
            self.favorites.refresh_names(
                lambda bank, number: self.catalog.live_name(bank, number)
            )
        # Persist the live names just read, keyed the way the catalog is.
        live_path = getattr(self, "_live_names_path", None)
        if live_path is not None:
            to_save: dict[str, str] = {}
            cursor = 0
            for region in banks.regions(kind):
                for number in range(region.count):
                    if cursor >= len(names):
                        break
                    name = names[cursor].rstrip()
                    to_save[_livenames.key(region.id, number)] = name
                    cursor += 1
                if cursor >= len(names):
                    break
            try:
                _livenames.save(names=to_save, path=live_path)
            except Exception:
                # The cache is best-effort.
                _ = None
        if quiet:
            # Preserve cursor position during background verification
            self._refill_keeping_place()
        else:
            self._fill(self._current_bank)
        short = ""
        expected = sum(r.count for r in banks.regions(kind))
        if adopted < expected:
            short = (
                f"; {expected - adopted} short of {expected}, which "
                f"is what no card fitted looks like"
            )
        if not quiet:
            self.notify_status(f"read {adopted} {kind} name(s){short}")

    def _maybe_offer_scan(self) -> None:
        """Offer a scan when there is nothing to start from.

        "Nothing" means neither layer: a catalog from the generated file
        *or* names already read from the unit. Offering while the sidecar
        is full is how the offer came back on every launch.
        """
        if self._demo or self._busy:
            return
        if self.catalog or self.catalog.live_count:
            return
        from emu import config as _cfg

        try:
            if self._config_path is not None:
                dismissed = _cfg.load_ui_bool(
                    "scan_offer_dismissed", self._config_path, default=False
                )
            else:
                dismissed = _cfg.load_ui_bool(
                    "scan_offer_dismissed", default=False
                )
            if dismissed:
                return
        except Exception:  # noqa: S110
            pass
        self.push_screen(
            ScanOfferScreen(SCAN_OFFER),
            self._scan_offer_answered,
        )

    def _scan_offer_answered(self, answer: str | None) -> None:
        if answer == "never":
            from emu import config as _cfg

            if self._config_path is not None:
                try:
                    _cfg.save_ui_state(
                        "scan_offer_dismissed", True, self._config_path
                    )
                except Exception:  # noqa: S110
                    pass
            else:
                try:
                    _cfg.save_ui_state("scan_offer_dismissed", True)
                except Exception:  # noqa: S110
                    pass
            return
        if answer == "scan":
            self.action_scan_device()

    def action_scan_device(self) -> None:
        if self._demo:
            self.notify_status(
                "the demo invents its names; nothing to scan", refused=True
            )
            return
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        kinds = list(banks.Kind.ALL)
        if not kinds:
            self.notify_status(
                "nothing to scan: no unit answered", refused=True
            )
            return
        # One claim for the whole scan, not one per kind: a scan is a
        # single exchange even though it sends a message per kind.
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        self._scan_cancel = threading.Event()
        self.push_screen(ScanScreen(self._scan_cancel))
        _worker = self._scan_worker(kinds)
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _scan_worker(self, kinds: list[str]) -> None:
        """**MIDI only** -- one request per kind, cancel between kinds."""
        done = 0
        total = len(kinds)
        try:
            with self._busy_gate:
                for kind in kinds:
                    if self._scan_cancel.is_set():
                        break
                    try:
                        names = self.device.names(kind)
                    except _BRIDGE_ERRORS as exc:
                        self.call_from_thread(
                            self.notify_status, f"scan: {exc}", refused=True
                        )
                        continue
                    done += 1
                    self.call_from_thread(
                        self._scan_progress, kind, done, total
                    )
                    self.call_from_thread(self._adopt_kind, kind, names)
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
            self.call_from_thread(self._scan_finished, done, total)

    def _scan_progress(self, kind: str, done: int, total: int) -> None:
        screen = self.screen
        if isinstance(screen, ScanScreen):
            screen.set_progress(
                f"reading {kind} names ({done}/{total} kinds, silent)"
            )

    def _scan_finished(self, done: int, total: int) -> None:
        screen = self.screen
        if isinstance(screen, ScanScreen):
            screen.dismiss()
        cancelled = self._scan_cancel.is_set()
        if cancelled:
            self.notify_status(f"scan stopped after {done} of {total} kinds")
        else:
            self.notify_status(
                f"scanned {done} kind(s); names kept for next time"
            )

    def action_search(self) -> None:
        def done(text: str | None) -> None:
            if not text:
                return
            hits = self.catalog.search(text)
            if not hits:
                self.notify_status(f"nothing matching {literal(text)!r}")
                return
            lines = [f"{len(hits)} match(es) for {literal(text)!r}", ""]
            for bank_id, number, name, _disagrees in hits[:400]:
                try:
                    entry = banks.slot(bank_id, number)
                except LookupError:
                    continue
                lines.append(
                    f"{entry.display:<6} {literal(name):<12} "
                    f"PC {entry.number:>3}"
                )
            if len(hits) > 400:
                lines.append(f"... and {len(hits) - 400} more")
            self.push_screen(ReportScreen("Search", "\n".join(lines)))

        self.push_screen(PromptScreen("Search names:"), done)

    def action_device_info(self) -> None:
        if self._busy:
            self.notify_status("busy", refused=True)
            return
        if not self._exchange.acquire(blocking=False):
            self.notify_status("busy", refused=True)
            return
        _worker = self._info_worker()
        self._active_workers.add(id(_worker))

    @work(thread=True)
    def _info_worker(self) -> None:
        """**MIDI only** -- the report is built on the main thread."""
        try:
            with self._busy_gate:
                version = self.device.version()
                try:
                    configuration = self.device.configuration()
                except Exception:
                    configuration = None
        except _BRIDGE_ERRORS as exc:
            self.call_from_thread(
                self.notify_status, f"device: {exc}", refused=True
            )
            return
        finally:
            self._exchange.release()
            try:
                self._active_workers.discard(id(get_current_worker()))
            except Exception:  # noqa: S110
                pass
        self.call_from_thread(self._show_info, version, configuration)

    def _show_info(
        self, version: list[int], configuration: list[int] | None
    ) -> None:
        lines = [
            _build_line(),
            "",
            f"connection      {literal(self.device.description)}",
            f"device ID       {self.device.device_id}",
            f"MIDI channel    {self.device.channel + 1}",
            "",
        ]
        lines.append("manufacturer    " + f"{msg.EMU_ID:02X}  (E-mu)")
        lines.append(f"product         {msg.MORPHEUS_ID:02X}  (Morpheus)")
        lines.append(
            "version bytes   " + " ".join(f"{b:02X}" for b in version)
        )
        if configuration is not None:
            lines.append(
                "configuration   "
                + " ".join(f"{b:02X}" for b in configuration)
            )
        lines.append("")
        lines.append("The device ID and the MIDI channel are different")
        lines.append("things and are set in different places on the unit.")
        lines.append("A request with the wrong device ID is answered with")
        lines.append("silence, which looks exactly like a wrong cable.")
        lines.append("")
        lines.append("The last byte of a version reply may be a checksum;")
        lines.append("whether unnumbered replies carry one is not")
        lines.append("established. See TODO item 1.")
        lines.append("")
        lines.append(
            f"catalog         {len(self.catalog)} names"
            + (f" from {self.catalog.source}" if self.catalog.source else "")
        )
        lines.append(
            "favourites      "
            + (
                f"{len(self.favorites)}"
                if self.favorites is not None
                else "(none open)"
            )
        )
        self.push_screen(ReportScreen("Device", "\n".join(lines)))

    def action_help(self) -> None:
        self.push_screen(
            ReportScreen("emorphed", f"{_build_line()}\n\n{_HELP}")
        )

    async def action_quit(self) -> None:
        # Ask a library sweep to stop before the wait: one checked read is
        # bounded by the bridge timeout, which fits inside the deadline.
        self._cancel_library_captures()
        self._cancel_library_sends()
        self._preview_cancel.set()
        if self._preview_progress is not None:
            self._preview_progress.cancel.set()
        # Give in-flight workers a chance to finish before the app exits;
        # main() force-closes the device if any are still running after
        # the timeout.
        deadline = time.monotonic() + 5.0
        while (
            getattr(self, "_active_workers", None)
            and time.monotonic() < deadline
        ):
            await asyncio.sleep(0.05)
        # A cancelled preview leaves the buffer partly loaded, and the
        # library may still be open: put the original words back first.
        await self._restore_preview_on_quit()
        self.exit()


_HELP = """What the Morpheus holds

  Presets       RAM 0-127 (yours), ROM 128-255, card 256-383.
  Hyperpresets  RAM 0-127, card 128-255. Each stacks up to 16 zones
                of presets across the keyboard.
  Midimaps      RAM 0-15, card 16-31. One preset per MIDI channel --
                and **no program change reaches a midimap at all**.
                System Exclusive is the only way in.

Two regions need a card fitted. A request for one without a card is
ignored outright, so a read that comes back short is saying "no card",
not failing.

Numbers

An *index* is what SysEx addresses. A *program change* is what selects,
and for presets and hyperpresets -- a Program Map sits between the
two, so the number shown is the one that works under the default map.
Bank Select is Controller 32 with Controller 0 held at zero.

Names

`r` reads every name of the current kind in **one** message, which this
instrument can do and its siblings cannot. Names read from the unit show
in bold; a `*` marks a slot where the unit and the catalog disagree.

Keys

  ↑↓        move; this never sends anything
  tab       switch pane
  ⏎         select on the unit -- presets and hyperpresets, or a
            midimap (confirms)
  r         read every name of this kind (silent, one message)
  /         search the names
  [ ]       previous / next MIDI channel
  c         set the MIDI channel
  d         set the SysEx device ID -- a different thing
  f         favourite the slot under the cursor
  v         all slots / favourites here / every favourite
  t n       tags, note
  *         rate the slot under the cursor
  V         rating filter
  z Z       undo / undo all
  k         kind view
  L         sysex library: import, capture, send, annotate
            in the library: l preview · p auto-play
  S         scan names
  B         choose RAM/card regions and save a JSON device backup
  N         init this P-RAM slot from P-ROM 127 (the default preset)
  ctrl+n    init every P-RAM preset from P-ROM 127
  i         what the unit says it is
  q         quit
"""


def _say_sweep(bridge: Any) -> None:
    """One line when the unit was found by a sweep, and silence otherwise.

    A sweep takes minutes on a busy host; saying so, once, is what keeps a
    slow launch from being mistaken for the normal one.
    """
    if not getattr(bridge, "swept", False):
        return
    print(
        f"swept for {bridge.probe_seconds:.1f} s; found "
        f"{bridge.port} (device {bridge.device_id})",
        file=sys.stderr,
    )


def _build_line() -> str:
    """One line naming both builds: this tool, and the library under it."""
    parts = []
    for name, origin in (("emorphed", __file__), ("vinsynlib", None)):
        build = build_of(name, origin=origin)
        where = build.version or "an unknown version"
        if build.commit:
            tagged = ""
            if build.tag:
                tagged = f", {build.tag.removeprefix('refs/tags/')}"
            where += f" ({build.commit[:7]}{tagged})"
        parts.append(f"{name} {where}")
    return "built from " + " and ".join(parts)


def build_parser() -> argparse.ArgumentParser:
    parser = make_parser(
        "emorphed", "Browse an E-mu Morpheus.", distribution="emorphed"
    )
    # Every flag's help text is the family's, from vinsynlib.spec. This tool
    # used to word four of them its own way, which is how "SysEx device ID
    # 0-15; not the MIDI channel" came to be in one program and something
    # else in the other eight.
    #
    # --midi-channel is the family's older spelling of --device-channel and
    # is still accepted: the Morpheus's own base channel is a different
    # number from the channel a program change is sent on, and the old name
    # is on nine command lines already.
    add_common_arguments(
        parser,
        port=True,
        scan=True,
        recv_port=True,
        device_channel=True,
        device_id=True,
        catalog=True,
        config=True,
        favorites=True,
        allow_write=True,
    )
    parser.add_argument(
        "--live-names",
        default=None,
        help="where names read from the unit are kept between runs "
        "(default: beside the favourites database)",
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="PATH",
        help="the sysex library file (default: beside the favourites "
        "database; a demo with no path uses memory)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915, PLR0912, C901
    args = build_parser().parse_args(argv)
    from emu import config as cfg

    config_path = getattr(args, "config", None) or cfg.DEFAULT_PATH
    # The family's range checks, before anything is opened: a mistyped
    # channel costs a message rather than a wrong program change sent to a
    # real instrument.
    validate_common(args)
    # ...and then this unit's own narrower one. A SysEx device ID is a byte
    # family-wide, but the Morpheus only answers to the low sixteen of them,
    # and the shared check cannot know that.
    if args.device_id is not None and not 0 <= args.device_id <= 15:
        sys.exit("error: --device-id is 0-15 on a Morpheus")

    device: Device | None = None
    if args.demo:
        from emorphed.demo import DemoDevice

        device = DemoDevice()
    else:
        from emu import bridge as b

        # The channel on the command line wins; otherwise the one used last
        # time, so it does not have to be given again every run.
        remembered = cfg.load_channel(config_path)
        try:
            channel = (
                (args.device_channel - 1)
                if args.device_channel is not None
                else (remembered if remembered is not None else 0)
            )
            device_id = (
                args.device_id
                if args.device_id is not None
                else (cfg.load_device_id(config_path) or 0)
            )
            if args.port:
                bridge = b.MorpheusBridge.open(
                    args.port,
                    recv_port=(
                        args.recv_port or cfg.load_last_recv_port(config_path)
                    ),
                    device_id=device_id,
                    channel=channel,
                )
            else:
                # One Version Request to the remembered port; the sweep only
                # when there is nothing remembered, when the remembered port
                # no longer answers, or when --scan asks for it.
                bridge = b.MorpheusBridge.connect(
                    config_path=config_path,
                    channel=channel,
                    device_id=device_id,
                    scan=args.scan,
                    on_try=lambda n: print(f"  probing {n}", file=sys.stderr),
                )
            device = bridge
            _say_sweep(bridge)
        except Exception as exc:
            sys.exit(f"error: {exc}")

        # Remember whatever channel is actually in use -- which after a
        # sweep is the one the unit reported, not the one asked for.
        try:
            cfg.save_channel(bridge.channel, config_path)
            if bridge.port:
                cfg.save_last_port(bridge.port, config_path)
                cfg.save_device_id(bridge.device_id, config_path)
            recv = bridge.recv_port
            if recv and recv != bridge.port:
                cfg.save_last_recv_port(recv, config_path)
        except OSError:
            pass

    from emu import livenames as _ln
    from emu.favorites import Favorites

    catalog = cat.load(args.catalog)
    try:
        _ln.apply_to(catalog, getattr(args, "live_names", None))
    except Exception:
        # The cache is best-effort.
        _ = None
    try:
        store = Favorites(args.favorites)
    except Exception as exc:
        # _migrate refuses a database written by a newer build, which is the
        # right refusal, and sqlite3 raises on a file that is not a database
        # at all. Every other startup failure here leaves by sys.exit; these
        # two used to print a traceback.
        raise SystemExit(f"error: {exc}")
    app = EmorphedApp(
        device,
        catalog=catalog,
        favorites=store,
        config_path=config_path,
        live_names_path=getattr(args, "live_names", None)
        or _ln.default_path(),
        demo=args.demo,
        offer_scan=not args.demo,
        allow_write=args.allow_write,
        verify_catalog_at_startup=not args.demo,
        library_path=getattr(args, "db", None),
        favorites_explicit=(not args.demo or args.favorites is not None),
    )
    try:
        app.run()
    finally:
        if app._quit_notice:
            print(f"emorphed: {app._quit_notice}", file=sys.stderr)
        app.close_library()
        store.close()
        emptied = app._wait_for_active_workers(5.0)
        with close_when_idle(device, gate=app._busy_gate):
            pass
        if not emptied and device is not None and hasattr(device, "close"):
            with contextlib.suppress(Exception):
                device.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
