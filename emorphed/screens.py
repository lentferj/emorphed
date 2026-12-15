# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 2 of the License, or (at your option) any later
# version.
#

"""Modal screens, the key legend.

Split out of :mod:`emorphed.app` so the browser itself stays readable, on the
same shape as :mod:`rxved.screens`. This module holds every widget the
application opens, plus the legend. It imports nothing from
:mod:`emorphed.app`, so the dependency runs one way only.
"""

from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass
from typing import Any, ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Checkbox,
    DataTable,
    Input,
    Label,
    RadioButton,
    RadioSet,
    Static,
)

from emorphed.text import escape, literal
from emu import banks
from vinsynlib import keys
from vinsynlib.keys import wrap_blocks
from vinsynlib.ui.hints import KeyHints as _LibraryKeyHints
from vinsynlib.ui.prompt import PromptScreen
from vinsynlib.ui.report import ReportScreen as _Frame

__all__ = [
    "KEY_HINTS",
    "VIEW_ALL",
    "VIEW_ALL_FAVOURITES",
    "VIEW_BANK_FAVOURITES",
    "VIEW_CYCLE",
    "VIEW_LABEL",
    "DeviceBackupRequest",
    "DeviceBackupScreen",
    "HyperSendProgressScreen",
    "KeyHints",
    "MidimapPickerScreen",
    "MultiSelectResult",
    "MultiSelectScreen",
    "PickerPosition",
    "PresetPickerScreen",
    "PreviewProgressScreen",
    "PromptScreen",
    "ReportScreen",
    "StartupProgressScreen",
    "escape",
    "literal",
    "wrap_blocks",
]


#: rxved's shape: ``enter`` closes as well. Three lines, no rewrite --
#: so the frame's words are the library's and the only difference is the
#: key that closes it.
class ReportScreen(_Frame):
    """emorphed's shape: ``enter`` closes as well. Three lines, no rewrite."""

    BINDINGS: ClassVar[list[Any]] = [
        ("escape", "close", "Close"),
        ("q", "close", "Close"),
        ("enter", "close", "Close"),
    ]


@dataclass(frozen=True)
class DeviceBackupRequest:
    """The regions and output shape chosen for one device backup."""

    regions: tuple[str, ...]
    directory: str
    basename: str
    separate_files: bool


class DeviceBackupScreen(ModalScreen[DeviceBackupRequest | None]):
    """Choose the stored RAM/card regions for a device backup."""

    DEFAULT_CSS = """
    DeviceBackupScreen {
        align: center middle;
        background: $surface;
    }
    DeviceBackupScreen > Vertical {
        width: 64%;
        height: auto;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    DeviceBackupScreen .hint {
        color: $text-muted;
    }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("q", "cancel", "Cancel"),
        Binding("a", "select_all", "Select all"),
        Binding("n", "select_none", "Select none"),
        Binding("enter", "confirm", "Backup", priority=True),
    ]

    def __init__(
        self,
        regions: tuple[tuple[str, str], ...],
        *,
        selected: tuple[str, ...] | None = None,
        directory: str = "",
        basename: str = "device-backup",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._regions = regions
        self._selected = (
            set(selected)
            if selected is not None
            else {key for key, _ in regions}
        )
        self._directory = directory
        self._basename = basename

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Device backup")
            yield Static(
                "Choose stored regions to read. "
                "Nothing is written to the unit."
            )
            for key, label in self._regions:
                yield Checkbox(
                    label,
                    value=key in self._selected,
                    id=f"device-backup-{key}",
                )
            yield Label("Output")
            with RadioSet(id="device-backup-output"):
                yield RadioButton(
                    "save into a single file",
                    value=True,
                    name="single",
                )
                yield RadioButton(
                    "one file per selected region",
                    name="separate",
                )
            yield Label("Directory")
            yield Input(
                value=self._directory,
                placeholder="directory path",
                id="device-backup-directory",
            )
            yield Label("Base name")
            yield Input(
                value=self._basename,
                placeholder="backup file base name",
                id="device-backup-basename",
            )
            yield Static("", id="device-backup-error", classes="hint")
            yield Static(
                "space mark/unmark · a all · n none · "
                "tab move · enter start · esc cancel",
                classes="hint",
            )

    def on_mount(self) -> None:
        checkboxes = self.query(Checkbox)
        if checkboxes:
            checkboxes.first().focus()

    def _set_all(self, value: bool) -> None:
        for checkbox in self.query(Checkbox):
            checkbox.value = value

    def action_select_all(self) -> None:
        self._set_all(True)

    def action_select_none(self) -> None:
        self._set_all(False)

    def action_confirm(self) -> None:
        selected = tuple(
            key
            for key, _label in self._regions
            if self.query_one(f"#device-backup-{key}", Checkbox).value
        )
        directory = self.query_one("#device-backup-directory", Input).value
        basename = self.query_one("#device-backup-basename", Input).value
        output = self.query_one("#device-backup-output", RadioSet)
        separate = output.pressed_button is not None and (
            output.pressed_button.name == "separate"
        )
        if not selected:
            self.query_one("#device-backup-error", Static).update(
                "mark at least one region"
            )
            return
        if not directory.strip():
            self.query_one("#device-backup-error", Static).update(
                "enter an output directory"
            )
            return
        if not basename.strip():
            self.query_one("#device-backup-error", Static).update(
                "enter a base name"
            )
            return
        self.dismiss(
            DeviceBackupRequest(
                selected,
                directory.strip(),
                basename.strip(),
                separate,
            )
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class MultiSelectResult:
    """A checked set, and whether the user chose individual-slot mode."""

    selected: tuple[Any, ...]
    individual: bool = False


class MultiSelectScreen(ModalScreen[MultiSelectResult | None]):
    """Checkbox selection for restore categories or stored slots."""

    DEFAULT_CSS = """
    MultiSelectScreen {
        align: center middle;
        background: $surface;
    }
    MultiSelectScreen > Vertical {
        width: 72%;
        height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    MultiSelectScreen #multi-select-list {
        height: 1fr;
        scrollbar-size: 1 1;
    }
    MultiSelectScreen .hint {
        color: $text-muted;
    }
    MultiSelectScreen .message {
        color: $warning;
        height: auto;
        margin-bottom: 1;
    }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("q", "cancel", "Cancel"),
        Binding("a", "select_all", "Select all"),
        Binding("n", "select_none", "Select none"),
        Binding("i", "single_slots", "Choose single slots"),
        Binding("enter", "confirm", "Confirm", priority=True),
        Binding("up", "focus_previous_choice", "Previous", priority=True),
        Binding("down", "focus_next_choice", "Next", priority=True),
    ]

    def __init__(  # noqa: PLR0913 -- one knob per dialog option
        self,
        title: str,
        choices: tuple[tuple[Any, str], ...],
        *,
        selected: tuple[Any, ...] | None = None,
        hint: str = "space mark/unmark · a all · n none · enter continue",
        individual_action: bool = False,
        message: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._choices = choices
        self._selected = (
            set(selected)
            if selected is not None
            else {key for key, _label in choices}
        )
        self._hint = hint
        self._individual_action = individual_action
        #: A line shown inside the dialog: a refusal, or a heads-up. The
        #: status line sits behind this modal, so it cannot carry one.
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._title)
            if self._message:
                yield Static(
                    self._message,
                    classes="message",
                    id="multi-select-message",
                )
            with ScrollableContainer(id="multi-select-list"):
                for index, (key, label) in enumerate(self._choices):
                    yield Checkbox(
                        label,
                        value=key in self._selected,
                        id=f"multi-select-{index}",
                    )
            yield Static(self._hint, classes="hint")

    def on_mount(self) -> None:
        checkboxes = self.query(Checkbox)
        if checkboxes:
            checkboxes.first().focus()

    def _set_all(self, value: bool) -> None:
        for checkbox in self.query(Checkbox):
            checkbox.value = value

    def action_select_all(self) -> None:
        self._set_all(True)

    def action_select_none(self) -> None:
        self._set_all(False)

    def action_confirm(self) -> None:
        selected = tuple(
            key
            for index, (key, _label) in enumerate(self._choices)
            if self.query_one(f"#multi-select-{index}", Checkbox).value
        )
        self.dismiss(
            MultiSelectResult(selected, individual=False) if selected else None
        )

    def action_single_slots(self) -> None:
        if not self._individual_action:
            return
        selected = tuple(
            key
            for index, (key, _label) in enumerate(self._choices)
            if self.query_one(f"#multi-select-{index}", Checkbox).value
        )
        self.dismiss(
            MultiSelectResult(selected, individual=True) if selected else None
        )

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_focus_previous_choice(self) -> None:
        """Up arrow: move the focus to the previous checkbox."""
        self.focus_previous(Checkbox)

    def action_focus_next_choice(self) -> None:
        """Down arrow: move the focus to the next checkbox."""
        self.focus_next(Checkbox)


class KeyHints(_LibraryKeyHints):
    """The library legend, relaid out after every re-wrap.

    The library widget re-wraps its text on mount and on resize but never
    asks for a layout, so ``height: auto`` keeps whatever height the first
    render gave it. That first render happens before the widget has a width:
    the wrap falls back to its minimum, the whole legend stacks into a
    tall block, and the footer stays that tall -- a band of empty panel
    under the keys -- until the terminal is resized. The library's cap keeps
    that block to ``MAX_LINES``, but it is still the wrong height for the
    settled width, so requesting the layout after each re-wrap is what makes
    the footer only as tall as the wrapped text at the width it is shown at.

    The deferred refresh alone is not enough: it can land before the first
    layout gives this widget its width, and then no resize event ever
    re-renders it. The timer below re-renders once the size has settled.
    """

    # The family caps the shared legend and lets an app pick the cap. The
    # default of two lines is right for the canonical list, but emorphed's
    # is longer: with `s send file`, `N init slot` and `ctrl+n init bank`
    # it needs four lines at 120 columns and five at 80, and a lower cap
    # would hide `*` rating, `z` undo, `w` write gate, `i` device -- and
    # `?` help and `q` quit, the two keys that tell you the rest exist and
    # how to leave. Five shows the whole list at 80 columns and still caps
    # it on a narrower terminal.
    MAX_LINES = 5

    def on_mount(self) -> None:
        super().on_mount()
        self.call_after_refresh(self.refresh, layout=True)
        self.set_timer(0.4, self._recheck_size)

    def on_resize(self) -> None:
        super().on_resize()
        self.call_after_refresh(self.refresh, layout=True)

    def _recheck_size(self) -> None:
        """Re-wrap at the settled width, then take the matching height."""
        self._render_hints()
        self.refresh(layout=True)


#: Re-exported from vinsynlib: one line of text, submits on enter, cancels
#: on escape. Kept as a name so call sites read exactly as they did.


def _view_key(blocks: tuple[str, ...]) -> tuple[str, ...]:
    """Swap the family's ``F favourites view`` for this tool's ``v``.

    ``f`` writes the favourites database and ``F`` does not, so the family's
    shift-pair left a write one slip away from a read; ``v`` has no such
    twin. rxved and p2ked made the same swap, and the family asks a tool
    that renames a shared key to say why in its own test -- see
    tests/test_conformance.py, where the whole divergence is two sentences.

    The extras are this tool's own keys: the legend is a promise about which
    keys work, and the app binds every one of them.
    """
    return tuple(
        "v favourites view" if block == "F favourites view" else block
        for block in blocks
    )


#: The legend. Every binding the app has, in the order somebody meets them.
KEY_HINTS = _view_key(
    keys.legend(
        (
            "d device ID",
            "k kind",
            "S scan device",
            "B device backup",
            "s send file",
            "N init slot",
            "ctrl+n init bank",
            "* rating",
            "V rating filter",
            "z undo",
            "Z undo all",
            "m midimap edit",
            "L library",
            "w write gate",
        )
    )
)


#: What the slot pane is showing. Cycled by `v`.
VIEW_ALL = "all"
VIEW_BANK_FAVOURITES = "bank-favourites"
VIEW_ALL_FAVOURITES = "all-favourites"

#: The order `v` steps through.
VIEW_CYCLE = (VIEW_ALL, VIEW_BANK_FAVOURITES, VIEW_ALL_FAVOURITES)

VIEW_LABEL = {
    VIEW_ALL: "all slots",
    VIEW_BANK_FAVOURITES: "favourites in this bank",
    VIEW_ALL_FAVOURITES: "all favourites",
}


@dataclass(frozen=True)
class PickerPosition:
    """Where the preset picker was left."""

    bank: str | None = None
    slot: str | None = None
    focus: str = "picker-banks"


class PresetPickerScreen(ModalScreen[tuple[int, int] | None]):
    """Pick a preset (bank word + slot number) for a midimap channel.

    Two panes: the five preset-bearing regions, and the selected region's
    slots. ``tab`` switches panes; arrows move; ``⏎`` confirms; ``escape`` /
    ``q`` cancel. ``v`` cycles the slot pane through all slots, this bank's
    favourites, and every favourite.
    """

    DEFAULT_CSS = """
    PresetPickerScreen { align: center middle; }
    PresetPickerScreen > Vertical {
        width: 90%; height: 90%; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    PresetPickerScreen DataTable { height: 1fr; width: 1fr; }
    PresetPickerScreen .hint { color: $text-muted; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("q", "cancel", "Cancel"),
        Binding("tab", "switch_pane", "Switch pane", show=False),
        Binding("v", "cycle_view", "Favourites view", show=False),
    ]

    def __init__(
        self,
        catalog: Any,
        *args: Any,
        favorites: Any = None,
        current: Any = None,
        view: int = 0,
        position: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._catalog = catalog
        positional_favorites: Any = None
        positional_current: Any = None
        if len(args) >= 1:
            first = args[0]
            if hasattr(first, "keys_for_bank"):
                positional_favorites = first
            else:
                positional_current = first
        if len(args) >= 2:  # noqa: PLR2004
            second = args[1]
            if hasattr(second, "keys_for_bank"):
                positional_favorites = second
            else:
                positional_current = second
        self._favorites = (
            favorites if favorites is not None else positional_favorites
        )
        self._current = current if current is not None else positional_current
        self._view = view
        self._position = position
        self._filled_bank: str | None = None
        #: The five preset-bearing regions, keyed by bank word.
        self._bank_ids: list[str] = [
            rid
            for rid, _ in sorted(
                banks.BANK_SELECT.items(), key=lambda kv: kv[1]
            )
        ]
        self._bank_id_set: set[str] = set(self._bank_ids)

    @property
    def view(self) -> int:
        return self._view

    @property
    def position(self) -> PickerPosition:
        return PickerPosition(
            bank=self._bank_id(),
            slot=self._cursor_key("#picker-slots"),
            focus=self._focused_pane(),
        )

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._title(), id="picker-title")
            with Horizontal():
                yield DataTable(
                    id="picker-banks", cursor_type="row", zebra_stripes=True
                )
                yield DataTable(
                    id="picker-slots", cursor_type="row", zebra_stripes=True
                )
            yield Static(
                "[dim]tab pane · v view · enter pick · esc cancel[/dim]",
                classes="hint",
            )

    def on_mount(self) -> None:
        table = self.query_one("#picker-banks", DataTable)
        table.add_column("bank", key="bank")
        for region_id in self._bank_ids:
            table.add_row(region_id, key=region_id)
        table.focus()
        self._fill_slots()
        self._restore_position()

    def _bank_id(self) -> str | None:
        return self._cursor_key("#picker-banks")

    def _cursor_key(self, table_id: str) -> str | None:
        table = self.query_one(table_id, DataTable)
        if not table.row_count:
            return None
        return str(
            table.coordinate_to_cell_key(table.cursor_coordinate)[0].value
        )

    def _select_row(self, table_id: str, key: str | None) -> None:
        if key is None:
            return
        table = self.query_one(table_id, DataTable)
        for index, row_key in enumerate(table.rows):
            if str(row_key.value) == key:
                table.move_cursor(row=index)
                return

    def _focused_pane(self) -> str:
        focused = self.focused
        if isinstance(focused, DataTable) and focused.id is not None:
            return focused.id
        return "picker-banks"

    def _restore_position(self) -> None:
        position = self._position
        if position is None:
            return
        with contextlib.suppress(Exception):
            self._select_row("#picker-banks", position.bank)
            self._fill_slots()
            self._select_row("#picker-slots", position.slot)
            if position.focus in ("picker-banks", "picker-slots"):
                self.query_one(f"#{position.focus}", DataTable).focus()

    def _fill_slots(self) -> None:
        self._filled_bank = self._bank_id()
        table = self.query_one("#picker-slots", DataTable)
        table.clear(columns=True)
        table.add_column("#", key="number")
        table.add_column("name", key="name")
        for slot in self._visible_slots():
            name = self._catalog.display_name(slot.bank_id, slot.number)
            table.add_row(
                f"{slot.bank_id} {slot.number:03d}",
                name,
                key=slot.key,
            )

    def _visible_slots(self) -> list[Any]:
        view = VIEW_CYCLE[self._view]
        if view == VIEW_ALL:
            bank_id = self._bank_id()
            if bank_id is None:
                return []
            return banks.slots(bank_id)
        if self._favorites is None:
            return []
        if view == VIEW_BANK_FAVOURITES:
            bank_id = self._bank_id()
            if bank_id is None:
                return []
            marked = self._favorites.keys_for_bank(bank_id)
            return [s for s in banks.slots(bank_id) if s.number in marked]
        rows: list[Any] = []
        for favourite in self._favorites.all(order="bank"):
            if favourite.bank_id not in self._bank_id_set:
                continue
            try:
                rows.append(banks.slot(favourite.bank_id, favourite.number))
            except (LookupError, ValueError):
                continue
        return rows

    def _title(self) -> str:
        view = VIEW_CYCLE[self._view]
        return f"[b]Pick a preset[/b]  [dim]· {VIEW_LABEL[view]}[/dim]"

    def on_data_table_row_highlighted(self, event: Any) -> None:
        if getattr(event, "data_table", None) is None:
            return
        if event.data_table.id != "picker-banks":
            return
        if VIEW_CYCLE[self._view] == VIEW_ALL_FAVOURITES:
            return
        if self._bank_id() == self._filled_bank:
            return
        self._fill_slots()

    def on_data_table_row_selected(self, event: Any) -> None:
        if getattr(event, "data_table", None) is None:
            return
        if event.data_table.id != "picker-slots":
            return
        self.dismiss(self._slot())

    def _slot(self) -> tuple[int, int] | None:
        table = self.query_one("#picker-slots", DataTable)
        if not table.row_count:
            return None
        key = str(
            table.coordinate_to_cell_key(table.cursor_coordinate)[0].value
        )
        bank_id, _, number_str = key.rpartition(":")
        try:
            number = int(number_str)
        except ValueError:
            return None
        if bank_id not in self._bank_id_set:
            return None
        bank_word = banks.BANK_SELECT[bank_id]
        return (int(bank_word), number)

    def action_switch_pane(self) -> None:
        focused = self.focused
        if isinstance(focused, DataTable) and focused.id == "picker-banks":
            self.query_one("#picker-slots", DataTable).focus()
        else:
            self.query_one("#picker-banks", DataTable).focus()

    def action_cycle_view(self) -> None:
        self._view = (self._view + 1) % len(VIEW_CYCLE)
        self.query_one("#picker-title", Label).update(self._title())
        self._fill_slots()

    def action_cancel(self) -> None:
        self.dismiss(None)


class MidimapPickerScreen(ModalScreen[int | None]):
    """Pick the midimap location to store to, by bank and name.

    Two panes: the midimap regions -- RAM 0-15, card 16-31 (manual p.233)
    -- and the selected bank's stored midimaps, named from the catalog.
    ``tab`` switches panes; arrows move; ``⏎`` picks; ``escape``/``q``
    cancel. Returns the location 0-31 -- the number a Midimap Data store
    writes to -- or ``None``.
    """

    DEFAULT_CSS = """
    MidimapPickerScreen { align: center middle; }
    MidimapPickerScreen > Vertical {
        width: 90%; height: 90%; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    MidimapPickerScreen DataTable { height: 1fr; width: 1fr; }
    MidimapPickerScreen .hint { color: $text-muted; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("q", "cancel", "Cancel"),
        Binding("tab", "switch_pane", "Switch pane", show=False),
    ]

    #: The midimap regions: RAM 0-15, card 16-31 (manual p.233).
    BANK_IDS: ClassVar[tuple[str, ...]] = ("M-RAM", "M-CARD")

    def __init__(
        self,
        catalog: Any,
        *,
        current: int | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._catalog = catalog
        self._current = current
        self._filled_bank: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("[b]Store to a midimap[/b]", id="picker-title")
            with Horizontal():
                yield DataTable(
                    id="picker-banks", cursor_type="row", zebra_stripes=True
                )
                yield DataTable(
                    id="picker-slots", cursor_type="row", zebra_stripes=True
                )
            yield Static(
                "[dim]tab pane · enter store here · esc cancel[/dim]",
                classes="hint",
            )

    def on_mount(self) -> None:
        table = self.query_one("#picker-banks", DataTable)
        table.add_column("bank", key="bank")
        for region_id in self.BANK_IDS:
            table.add_row(banks.region(region_id).label, key=region_id)
        table.focus()
        self._fill_slots()
        self._select_current()

    def _bank_id(self) -> str | None:
        return self._cursor_key("#picker-banks")

    def _cursor_key(self, table_id: str) -> str | None:
        table = self.query_one(table_id, DataTable)
        if not table.row_count:
            return None
        return str(
            table.coordinate_to_cell_key(table.cursor_coordinate)[0].value
        )

    def _select_row(self, table_id: str, key: str) -> None:
        table = self.query_one(table_id, DataTable)
        for index, row_key in enumerate(table.rows):
            if str(row_key.value) == key:
                table.move_cursor(row=index)
                return

    def _fill_slots(self) -> None:
        self._filled_bank = self._bank_id()
        table = self.query_one("#picker-slots", DataTable)
        table.clear(columns=True)
        table.add_column("midimap", key="number")
        table.add_column("name", key="name")
        if self._filled_bank is None:
            return
        for slot in banks.slots(self._filled_bank):
            name = self._catalog.display_name(self._filled_bank, slot.number)
            here = "  <- current" if slot.index == self._current else ""
            table.add_row(f"{slot.index:02d}", name + here, key=slot.key)

    def _select_current(self) -> None:
        if self._current is None:
            return
        for region_id in self.BANK_IDS:
            region = banks.region(region_id)
            if region.first <= self._current <= region.last:
                self._select_row("#picker-banks", region_id)
                self._fill_slots()
                self._select_row(
                    "#picker-slots",
                    f"{region_id}:{self._current - region.first:03d}",
                )
                return

    def _location(self) -> int | None:
        table = self.query_one("#picker-slots", DataTable)
        if not table.row_count:
            return None
        key = str(
            table.coordinate_to_cell_key(table.cursor_coordinate)[0].value
        )
        region_id, _, number_str = key.rpartition(":")
        if region_id not in self.BANK_IDS:
            return None
        try:
            number = int(number_str)
        except ValueError:
            return None
        return banks.region(region_id).first + number

    def on_data_table_row_highlighted(self, event: Any) -> None:
        if getattr(event, "data_table", None) is None:
            return
        if event.data_table.id != "picker-banks":
            return
        if self._bank_id() == self._filled_bank:
            return
        self._fill_slots()

    def on_data_table_row_selected(self, event: Any) -> None:
        if getattr(event, "data_table", None) is None:
            return
        if event.data_table.id != "picker-slots":
            return
        self.dismiss(self._location())

    def action_switch_pane(self) -> None:
        focused = self.focused
        if isinstance(focused, DataTable) and focused.id == "picker-banks":
            self.query_one("#picker-slots", DataTable).focus()
        else:
            self.query_one("#picker-banks", DataTable).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)


#: How each phase of :mod:`emu.preview` reads in the popup. The phase names
#: are the module's; the sentences are the interface's.
_PREVIEW_PHASES = {
    "snapshot": "reading the edit buffer",
    "writing": "writing the sound",
    "checking": "reading the sound back",
    "writing name": "writing the name (last)",
    "checking name": "reading the name back",
}


class PreviewProgressScreen(ModalScreen[None]):
    """A modal for the whole preview exchange, with a cooperative cancel.

    Every key is stopped, so a second ``l`` or a cursor move cannot reach the
    library under the dialog while the edit buffer is being written. The
    worker checks :attr:`cancel` between words; the dialog stays mounted
    until it actually stops. ``esc``/``q`` ask the worker to stop; the
    snapshot refuses and the load reports its partial prefix, both read back
    where they were written.
    """

    DEFAULT_CSS = """
    PreviewProgressScreen { align: center middle; background: $surface; }
    PreviewProgressScreen > Vertical {
        width: 76%; height: auto; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    PreviewProgressScreen .notice { color: $warning; height: auto; }
    PreviewProgressScreen .hint { color: $text-muted; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "request_cancel", "Cancel"),
        Binding("q", "request_cancel", "Cancel"),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        #: The exchange's cooperative stop. The worker checks it between
        #: words; it never closes a port underneath a frame.
        self.cancel = threading.Event()
        self._phase: str | None = None
        self._done = 0
        self._total = 0
        self._notice = ""
        self._cancelling = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Previewing a preset", id="preview-title")
            yield Static("starting…", id="preview-line")
            yield Static("", id="preview-notice", classes="notice")
            yield Static(
                "nothing is stored · esc/q cancels after the word in flight",
                id="preview-hint",
                classes="hint",
            )

    def on_mount(self) -> None:
        self._show()
        if self._notice:
            with contextlib.suppress(Exception):
                self.query_one("#preview-notice", Static).update(self._notice)

    def set_notice(self, text: str) -> None:
        """One advisory line, e.g. the unreadable Compare-mode caveat."""
        self._notice = text
        with contextlib.suppress(Exception):
            self.query_one("#preview-notice", Static).update(text)

    def set_progress(self, phase: str, done: int, total: int) -> None:
        """The worker's main-thread report."""
        self._phase = phase
        self._done = done
        self._total = total
        self._show()

    def _show(self) -> None:
        if self._cancelling:
            line = "cancelling — finishing the word in flight…"
        elif self._phase is None:
            line = "starting…"
        else:
            label = _PREVIEW_PHASES.get(self._phase, self._phase)
            line = f"{label} · {self._done}/{self._total}"
        with contextlib.suppress(Exception):
            self.query_one("#preview-line", Static).update(line)

    def action_request_cancel(self) -> None:
        """Ask the worker to stop; stay mounted until it actually does."""
        if self._cancelling:
            return
        self._cancelling = True
        self.cancel.set()
        self._show()

    def on_key(self, event: Any) -> None:
        """Stop every key the screen below would otherwise act on."""
        event.stop()
        if event.key in ("escape", "q"):
            self.action_request_cancel()


#: How each phase of :mod:`emu.hypersend` reads in the popup. The phase
#: names are that module's progress callback's; the sentences are the
#: interface's.
_HYPERSEND_PHASES = {
    "reading": "reading the slot it will replace",
    "copying": "saving a safety copy",
    "writing": "writing and reading back",
}

#: The one region a hyperpreset send targets. The screen names slots by
#: their region-local number, never by a program change.
_HYPERSEND_REGION_ID = "H-RAM"


def _hyper_slot(index: Any) -> str:
    """A hyperpreset index as the interface names it: ``H-RAM 003``."""
    try:
        number = int(index) - banks.region(_HYPERSEND_REGION_ID).first
    except (TypeError, ValueError):
        return str(index)
    return f"{_HYPERSEND_REGION_ID} {number:03d}"


class HyperSendProgressScreen(ModalScreen[None]):
    """Progress for one hyperpreset send, with a cooperative cancel.

    A hyperpreset send reads every target, saves a safety copy of each,
    then writes and reads each back. The sweep stops at the first
    uncertain write, so the screen keeps one counter per phase -- a
    finished phase is evidence, not something the next phase erases --
    and reports the slots the send marked uncertain or never attempted
    when the outcome supplies them.

    Every key is stopped, so a second ``i`` or a cursor move cannot reach
    the library under the dialog while a write is in flight. The worker
    checks :attr:`cancel` between slots; the dialog stays mounted until
    it actually stops.
    """

    DEFAULT_CSS = """
    HyperSendProgressScreen { align: center middle; background: $surface; }
    HyperSendProgressScreen > Vertical {
        width: 76%; height: auto; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    HyperSendProgressScreen .hint { color: $text-muted; }
    HyperSendProgressScreen .state { color: $warning; height: auto; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "request_cancel", "Cancel"),
        Binding("q", "request_cancel", "Cancel"),
    ]

    def __init__(self, planned: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        #: The send's cooperative stop. The worker checks it between
        #: slots; it never closes a port underneath a frame.
        self.cancel = threading.Event()
        self._planned = planned
        #: One counter per phase the sweep runs in: the safety read, the
        #: safety copy and the write/read-back loop. All three stay on
        #: screen, so a finished phase does not erase its own evidence.
        self._done = {"reading": 0, "copying": 0, "writing": 0}
        self._failures = 0
        self._phase: str | None = None
        self._slot: int | None = None
        #: The outcome's fields, each ``None`` until the worker supplies
        #: it, so a partial report never claims a slot was unattempted.
        self._sent: tuple[int, ...] | None = None
        self._uncertain: tuple[int, ...] | None = None
        self._unattempted: tuple[int, ...] | None = None
        self._outcome_cancelled = False
        self._cancelling = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("", id="hypersend-title")
            yield Static("", id="hypersend-slot")
            yield Static("", id="hypersend-counts")
            yield Static("", id="hypersend-state", classes="state")
            yield Static(
                "safety read → safety copy → write and read back · "
                "replaces the stored hyperpreset · "
                "esc/q cancels between slots",
                id="hypersend-hint",
                classes="hint",
            )

    def on_mount(self) -> None:
        self._show()

    def update_progress(
        self,
        index: int,
        done: int,
        total: int,
        *,
        failures: int = 0,
        phase: str = "writing",
    ) -> None:
        """The worker's main-thread report, in ``emu.hypersend``'s shape."""
        self._slot = index
        if total > 0:
            self._planned = total
        if phase in self._done:
            self._done[phase] = done
        self._phase = phase
        self._failures = failures
        self._show()

    def set_outcome(self, outcome: Any) -> None:
        """Show what the sweep did, including what it never attempted.

        ``outcome`` is :class:`emu.hypersend.SendOutcome` by duck type:
        ``sent``, ``uncertain``, ``unattempted`` and ``cancelled``. A
        field the object does not carry stays unclaimed; nothing is
        inferred from its absence.
        """
        sent = getattr(outcome, "sent", None)
        uncertain = getattr(outcome, "uncertain", None)
        unattempted = getattr(outcome, "unattempted", None)
        self._sent = None if sent is None else tuple(sent)
        self._uncertain = None if uncertain is None else tuple(uncertain)
        self._unattempted = None if unattempted is None else tuple(unattempted)
        self._outcome_cancelled = bool(getattr(outcome, "cancelled", False))
        self._show()

    def _state_text(self) -> str:
        lines: list[str] = []
        if self._sent is not None:
            names = ", ".join(_hyper_slot(item) for item in self._sent)
            lines.append(f"sent: {names or 'none'}")
        if self._uncertain:
            names = ", ".join(_hyper_slot(item) for item in self._uncertain)
            lines.append(
                f"uncertain: {names} — the read-back did not agree, so "
                f"the slot is not counted as sent"
            )
        if self._unattempted:
            names = ", ".join(_hyper_slot(item) for item in self._unattempted)
            lines.append(f"unattempted: {names}")
        if self._outcome_cancelled:
            lines.append("cancelled: the sweep stopped where it was")
        return "\n".join(lines)

    def _show(self) -> None:
        state = " · cancelling…" if self._cancelling else ""
        done = self._done
        if self._phase is None:
            slot = "waiting for the first request…"
        else:
            label = _HYPERSEND_PHASES.get(self._phase, self._phase)
            slot = f"{label} · {_hyper_slot(self._slot)}"
        with contextlib.suppress(Exception):
            self.query_one("#hypersend-title", Label).update(
                f"Writing {self._planned} hyperpreset(s) to RAM"
            )
            self.query_one("#hypersend-slot", Static).update(slot)
            self.query_one("#hypersend-counts", Static).update(
                f"read {done['reading']}/{self._planned} · "
                f"safety copied {done['copying']}/{self._planned}\n"
                f"written {done['writing']}/{self._planned} · "
                f"{self._failures} failed{state}"
            )
            self.query_one("#hypersend-state", Static).update(
                self._state_text()
            )

    def action_request_cancel(self) -> None:
        """Ask the worker to stop; stay mounted until it actually does."""
        if self._cancelling:
            return
        self._cancelling = True
        self.cancel.set()
        self._show()

    def on_key(self, event: Any) -> None:
        """Stop every key the screen below would otherwise act on."""
        event.stop()
        if event.key in ("escape", "q"):
            self.action_request_cancel()


#: Width of the startup check's bar, in cells.
_STARTUP_BAR_WIDTH = 24


def _startup_bar(done: int, total: int) -> str:
    """A plain block bar; no clock, only what the worker reported."""
    if total <= 0:
        return "░" * _STARTUP_BAR_WIDTH
    filled = round(_STARTUP_BAR_WIDTH * max(0, min(done, total)) / total)
    return "█" * filled + "░" * (_STARTUP_BAR_WIDTH - filled)


class StartupProgressScreen(ModalScreen[None]):
    """Progress for the startup name check, and a cooperative cancel.

    The catalog paints the first frame; the check then re-reads one silent
    name list per kind from the unit. That holds the one exchange, so the
    screen says what is happening instead of letting a keypress meet a bare
    "busy". Every key is stopped; ``esc``/``q`` ask the worker to stop
    between lists, and the dialog stays mounted until it actually does.
    """

    DEFAULT_CSS = """
    StartupProgressScreen { align: center middle; background: $surface; }
    StartupProgressScreen > Vertical {
        width: 64%; height: auto; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    StartupProgressScreen .hint { color: $text-muted; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "request_cancel", "Cancel"),
        Binding("q", "request_cancel", "Cancel"),
    ]

    def __init__(self, kinds: tuple[str, ...], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        #: The check's cooperative stop, set from the keyboard or quit.
        self.cancel = threading.Event()
        self._kinds = tuple(kinds)
        self._total = len(self._kinds)
        self._done = 0
        self._current = self._kinds[0] if self._kinds else ""
        self._cancelling = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Checking names on the unit", id="startup-title")
            yield Static("", id="startup-bar")
            yield Static("", id="startup-line")
            yield Static(
                "one silent name list per kind · esc/q stops after this list",
                id="startup-hint",
                classes="hint",
            )

    def on_mount(self) -> None:
        self._show()

    def set_progress(self, kind: str, done: int, total: int) -> None:
        """The worker's main-thread report after each list."""
        self._current = kind
        self._done = done
        self._total = total
        self._show()

    def _show(self) -> None:
        if self._cancelling:
            line = "stopping — finishing the list in flight…"
        else:
            line = (
                f"{self._current} names · {self._done}/{self._total} "
                "kinds checked"
            )
        with contextlib.suppress(Exception):
            self.query_one("#startup-bar", Static).update(
                _startup_bar(self._done, self._total)
            )
            self.query_one("#startup-line", Static).update(line)

    def action_request_cancel(self) -> None:
        """Ask the worker to stop; stay mounted until it actually does."""
        if self._cancelling:
            return
        self._cancelling = True
        self.cancel.set()
        self._show()

    def on_key(self, event: Any) -> None:
        """Stop every key the browser below would otherwise act on."""
        event.stop()
        if event.key in ("escape", "q"):
            self.action_request_cancel()
