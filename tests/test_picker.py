# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The keyboard file chooser: returns paths and never swallows a filter."""

from __future__ import annotations

import os
from typing import Any

import pytest
from rich.text import Text
from textual.app import App
from textual.widgets import DataTable

from emorphed.picker import FilePickerScreen


class Host(App[None]):
    """Pushes the picker once and remembers what it returned."""

    def __init__(self, start: str) -> None:
        super().__init__()
        self.start = start
        self.result: Any = "not answered"

    def on_mount(self) -> None:
        self.push_screen(FilePickerScreen(self.start), self._done)

    def _done(self, value: str | None) -> None:
        self.result = value
        self.exit()


@pytest.fixture
def tree(tmp_path: Any) -> Any:
    root = tmp_path / "sounds"
    (root / "nested").mkdir(parents=True)
    (root / "alpha.syx").write_bytes(b"\xf0\xf7")
    (root / "beta.sqs").write_bytes(b"LIST")
    (root / "notes.txt").write_text("not sysex")
    (root / "nested" / "deep.sysex").write_bytes(b"\xf0\xf7")
    return root


class TestThePicker:
    async def test_a_file_is_chosen_and_returned_absolute(
        self, tree: Any
    ) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            # Row 0 is the parent; then the directory, then the .syx file.
            await pilot.press("down", "down", "enter")
        assert app.result == os.path.abspath(tree / "alpha.syx")

    async def test_a_directory_is_descended_into(self, tree: Any) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            # Down past the parent row to "nested/", then enter.
            await pilot.press("down", "enter")
            await pilot.pause()
            # ...and inside it, past the parent row to the file.
            await pilot.press("down", "enter")
        assert app.result == os.path.abspath(tree / "nested" / "deep.sysex")

    async def test_typing_filters_and_q_is_text_not_cancel(
        self, tree: Any
    ) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("b", "e", "t", "a")
            screen = app.screen
            assert isinstance(screen, FilePickerScreen)
            assert screen._filter == "beta"
            # `q` extends the filter rather than cancelling.
            await pilot.press("q")
            assert app.is_running
            assert screen._filter == "betaq"
            await pilot.press("backspace")
            table = screen.query_one("#picker-rows", DataTable)
            # The parent row is always there; then the one matching file.
            assert table.row_count == 2  # noqa: PLR2004
            await pilot.press("down", "enter")
        assert app.result == os.path.abspath(tree / "beta.sqs")

    async def test_q_with_no_filter_cancels(self, tree: Any) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("q")
        assert app.result is None

    async def test_escape_cancels_even_with_a_filter(self, tree: Any) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("a", "l")
            await pilot.press("escape")
        assert app.result is None

    async def test_backspace_erases_a_filter_then_goes_up(
        self, tree: Any
    ) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("a", "l")
            await pilot.press("backspace", "backspace")
            screen = app.screen
            assert isinstance(screen, FilePickerScreen)
            assert screen._filter == ""
            # A third backspace leaves the starting directory.
            await pilot.press("backspace")
            assert screen._cwd == os.path.dirname(str(tree))
            await pilot.press("escape")
        assert app.result is None

    async def test_home_returns_to_the_start(self, tree: Any) -> None:
        app = Host(str(tree))
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("down", "enter")
            screen = app.screen
            assert isinstance(screen, FilePickerScreen)
            assert screen._cwd == str(tree / "nested")
            await pilot.press("home")
            assert screen._cwd == str(tree)
            await pilot.press("escape")
        assert app.result is None

    async def test_an_unreadable_directory_stays_visible(
        self, tmp_path: Any
    ) -> None:
        missing = tmp_path / "absent"
        app = Host(str(missing))
        async with app.run_test() as pilot:
            await pilot.pause()
            # It fell back to the working directory rather than crashing.
            screen = app.screen
            assert isinstance(screen, FilePickerScreen)
            assert screen._cwd == os.getcwd()
            await pilot.press("escape")
        assert app.result is None

    async def test_a_bracketed_name_is_text_not_markup(
        self, tmp_path: Any
    ) -> None:
        """``[old]`` is part of a filename, not a style tag to swallow.

        The table's cells are markup-parsed, so an unescaped name would
        render as ``dump .syx``.
        """
        root = tmp_path / "brackets"
        root.mkdir()
        (root / "dump [old].syx").write_bytes(b"\xf0\xf7")
        app = Host(str(root))
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, FilePickerScreen)
            table = screen.query_one("#picker-rows", DataTable)
            cells = [
                str(table.get_row_at(row)[0]) for row in range(table.row_count)
            ]
            assert any("[old]" in cell for cell in cells)
            # Rendering the cell as the table will must keep the brackets.
            rendered = [
                Text.from_markup(cell).plain
                for cell in cells
                if "[old]" in cell
            ]
            assert rendered == ["dump [old].syx"]
            await pilot.press("escape")
        assert app.result is None
