# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""The mapping screen's source column: provenance beside the destination.

All names and bodies are invented fixtures. The host below is a bare
Textual app: it owns no bridge and no device, so moving the cursor in
these tests cannot send MIDI -- and the screen itself holds no device
either. These tests establish synthetic consistency only.
"""

from __future__ import annotations

from typing import Any

import library_fixtures as fx
from rich.text import Text
from textual.app import App
from textual.widgets import DataTable

from emorphed.loadui import LoadMapScreen, _source_display
from emu import banks
from emu.loadplan import SourceItem


def _item(
    name: str,
    *,
    seed: int,
    source_label: str = "",
    source_slot: int | None = None,
) -> SourceItem:
    return SourceItem(
        body=fx.body_for(banks.Kind.PRESET, name, seed=seed),
        name=name,
        source_label=source_label,
        source_slot=source_slot,
    )


class Host(App[None]):
    """Pushes the mapping screen once, with no device behind it."""

    def __init__(self, items: tuple[SourceItem, ...]) -> None:
        super().__init__()
        self._items = items

    def on_mount(self) -> None:
        self.push_screen(LoadMapScreen(self._items, {}))


def _plain(cell: Any) -> str:
    """The text a markup-parsed cell displays as."""
    if isinstance(cell, Text):
        return cell.plain
    return Text.from_markup(str(cell)).plain


def _source(table: DataTable[Any], row: int) -> str:
    return _plain(table.get_row_at(row)[4])


async def test_same_named_rows_show_their_own_source_slots() -> None:
    items = (
        _item("Invented Twin", seed=1, source_label="P-ROM", source_slot=57),
        _item("Invented Twin", seed=2, source_label="P-ROM", source_slot=58),
    )
    app = Host(items)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LoadMapScreen)
        table = screen.query_one("#source-table", DataTable)
        labels = [str(column.label) for column in table.columns.values()]
        assert labels == ["#", "name", "target", "state", "source"]
        first_four = [_plain(cell) for cell in table.get_row_at(0)[:4]]
        assert first_four == ["1", "Invented Twin", "—", "unassigned"]
        before = (_source(table, 0), _source(table, 1))
        assert before == ("P-ROM 057", "P-ROM 058")
        assert before[0] != before[1]

        # Cursor movement changes nothing about the source cells.
        await pilot.press("down")
        await pilot.pause()
        await pilot.press("up")
        await pilot.pause()
        assert (_source(table, 0), _source(table, 1)) == before

        # Assigning the first row to target 003 leaves its source alone,
        # and the other row's source is untouched too.
        await pilot.press("0", "0", "3", "enter")
        await pilot.pause()
        assert _plain(table.get_row_at(0)[2]) == "003"
        assert (_source(table, 0), _source(table, 1)) == before

        # Reassigning (space: lowest free slot) does not move it either.
        await pilot.press("space")
        await pilot.pause()
        assert _plain(table.get_row_at(0)[2]) == "000"
        assert (_source(table, 0), _source(table, 1)) == before


async def test_bare_library_labels_gain_the_region_local_slot() -> None:
    items = (
        _item("Invented One", seed=1, source_label="P-ROM", source_slot=57),
        _item(
            "Invented Two",
            seed=2,
            source_label="FORM 1 / P-RAM",
            source_slot=12,
        ),
        _item("Invented Three", seed=3, source_label="P-CARD", source_slot=3),
    )
    app = Host(items)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LoadMapScreen)
        table = screen.query_one("#source-table", DataTable)
        assert [_source(table, row) for row in range(3)] == [
            "P-ROM 057",
            "FORM 1 / P-RAM 012",
            "P-CARD 003",
        ]


async def test_a_file_label_already_carrying_its_slot_is_not_duplicated() -> (
    None
):
    items = (
        _item(
            "Invented Four",
            seed=4,
            source_label="P-ROM 057",
            source_slot=57,
        ),
        _item(
            "Invented Five",
            seed=5,
            source_label="P-CARD 003",
            source_slot=3,
        ),
    )
    app = Host(items)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LoadMapScreen)
        table = screen.query_one("#source-table", DataTable)
        sources = [_source(table, row) for row in range(2)]
        assert sources == ["P-ROM 057", "P-CARD 003"]
        assert sources[0].count("057") == 1
        assert sources[1].count("003") == 1


async def test_unknown_provenance_is_safe() -> None:
    items = (
        _item("Invented Six", seed=6, source_label="P-ROM", source_slot=None),
        _item("Invented Seven", seed=7, source_label="", source_slot=57),
        _item("Invented Eight", seed=8, source_label="", source_slot=None),
    )
    app = Host(items)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LoadMapScreen)
        table = screen.query_one("#source-table", DataTable)
        # Label only when the slot is unknown; the bare number, with no
        # invented region, when only the slot is known; a neutral marker
        # when neither is.
        assert [_source(table, row) for row in range(3)] == [
            "P-ROM",
            "057",
            "—",
        ]


async def test_source_markup_is_escaped() -> None:
    item = _item(
        "Invented Nine",
        seed=9,
        source_label="[P-ROM]",
        source_slot=57,
    )
    escaped = _source_display(item)
    assert "\\[" in escaped
    assert Text.from_markup(escaped).plain == "[P-ROM] 057"

    app = Host((item,))
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, LoadMapScreen)
        table = screen.query_one("#source-table", DataTable)
        assert _source(table, 0) == "[P-ROM] 057"
