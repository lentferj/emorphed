# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""The load mapping screen and the arm-then-fire fence.

The first modal maps library preset rows onto P-RAM slots; the second names
what the chosen mapping will overwrite and requires arm-then-fire, the same
rule the midimap store follows. Neither screen sends anything: the mapping
is data, the fence is consent, and the application's worker is the only
caller of :func:`emu.presetsend.execute`.

The destination is always P-RAM, and a slot number is the **display**
number 0-127 -- what the browser and the front panel show, never a program
change. A row assigned to a slot that holds a real program reads
``overwrite`` in bold red; the fence also lists every such slot by name.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import DataTable, Static

from emorphed.text import literal
from emu import banks, loadplan
from emu.loadplan import Destination, LoadPlan, SourceItem

__all__ = [
    "LoadFenceScreen",
    "LoadMapScreen",
    "MappingChoice",
    "holds_real_program",
]

#: The only destination this build writes.
REGION = banks.region("P-RAM")

holds_real_program = loadplan.holds_real_program


@dataclass(frozen=True)
class MappingChoice:
    """What the mapping accepted: source-index/slot pairs, in source order."""

    pairs: tuple[tuple[int, int], ...]


def _trailing_number(label: str) -> int | None:
    """The integer in ``label``'s trailing digit run, if there is one."""
    start = len(label)
    while start > 0 and "0" <= label[start - 1] <= "9":
        start -= 1
    if start == len(label):
        return None
    return int(label[start:])


def _source_display(item: SourceItem) -> str:
    """One row's source provenance, markup-escaped for its cell.

    The region-local number is appended to a bare label (the library's
    ``P-ROM`` becomes ``P-ROM 057``), but not when the label already ends
    in that number (the file send's ``P-ROM 057`` stays as it is). With no
    slot the label stands alone; with no label the bare number is shown
    without inventing a region for it; with neither, an em dash.
    """
    label = item.source_label.strip()
    slot = item.source_slot
    if slot is None:
        text = label or "—"
    elif not label:
        text = f"{slot:03d}"
    elif _trailing_number(label) == slot:
        text = label
    else:
        text = f"{label} {slot:03d}"
    return literal(text)


class LoadMapScreen(ModalScreen[MappingChoice | None]):
    """Map source rows onto P-RAM slots; this screen sends nothing.

    Two independent panes: source rows (``#``, ``name``, ``target``,
    ``state``, ``source``) and destination slots (``#``, ``current
    name``). The ``source`` column is the row's own provenance -- its
    region and region-local slot, where known -- and never changes when
    the row is assigned, unassigned or moved over. ``tab`` moves focus;
    arrows move only the focused pane. The destination pane
    follows the source cursor to the row's slot so the slot about to be
    replaced stays in view.

    Keys: ``space`` assigns the highlighted source row to the lowest free
    slot; ``enter`` in the destination pane assigns it to the highlighted
    slot; typed digits then ``enter`` set its slot; ``u`` unassigns; ``A``
    assigns every unassigned row in source order; ``ctrl+s`` accepts when at
    least one row is assigned and the planner sees no refusal. An unassigned
    row is not written -- the mapping, not the visible list, is the
    selection.
    """

    DEFAULT_CSS = """
    LoadMapScreen { align: center middle; }
    LoadMapScreen > Vertical {
        width: 96; height: 80%; border: thick $accent;
        background: $surface; padding: 1 2;
    }
    LoadMapScreen #load-panes { height: 1fr; width: 100%; }
    LoadMapScreen #source-table {
        width: 62%; height: 1fr; border: solid #7a7a7a;
    }
    LoadMapScreen #slot-table {
        width: 38%; height: 1fr; border: solid #7a7a7a;
    }
    LoadMapScreen #source-table:focus { border: solid $accent; }
    LoadMapScreen #slot-table:focus { border: solid $accent; }
    LoadMapScreen .hint { color: $text-muted; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("q", "cancel", "Cancel"),
        Binding("tab", "switch_pane", "Switch pane"),
        Binding("shift+tab", "switch_pane", "Switch pane"),
        Binding("home", "cursor_home", "First row", priority=True),
        Binding("end", "cursor_end", "Last row", priority=True),
        Binding("space", "assign", "Assign"),
        Binding("u", "unassign", "Unassign"),
        Binding("A", "assign_all", "All"),
        Binding("ctrl+s", "accept", "Load"),
        # Enter is committed here even while a DataTable is focused; the
        # table's own row selection must not swallow it.
        Binding("enter", "commit_target", "Commit", priority=True),
    ] + [
        Binding(str(digit), f"type_digit('{digit}')", show=False)
        for digit in range(10)
    ]

    def __init__(
        self,
        items: Sequence[SourceItem],
        names: Mapping[int, str],
        *,
        initial: Sequence[tuple[int, int]] = (),
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._items = tuple(items)
        self._destination = Destination(names=dict(names))
        self._assignment: dict[int, int] = {}
        for index, slot in initial:
            if not 0 <= index < len(self._items):
                raise ValueError(
                    f"row index {index} is outside the selection of "
                    f"{len(self._items)} row(s)"
                )
            self._assignment[index] = slot
        self._entry = ""
        self._message = ""
        self._forced = False

    # --- planner-facing API ----------------------------------------------

    def mapping(self) -> tuple[tuple[int, int], ...]:
        return tuple(
            (index, slot) for index, slot in sorted(self._assignment.items())
        )

    def plan(self) -> LoadPlan:
        return loadplan.plan_map(
            self._items, self.mapping(), self._destination
        )

    # --- layout -----------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Load into P-RAM", id="load-title")
            with Horizontal(id="load-panes"):
                yield DataTable(
                    id="source-table", cursor_type="row", zebra_stripes=True
                )
                yield DataTable(
                    id="slot-table", cursor_type="row", zebra_stripes=True
                )
            yield Static("", id="load-status")
            yield Static(
                "[dim]tab pane · space next free · enter (destination) "
                "this slot · type a slot, then enter · u unassign · "
                "A all · ctrl+s load · esc/q cancel[/dim]",
                classes="hint",
                id="load-legend",
            )

    def on_mount(self) -> None:
        source = self.query_one("#source-table", DataTable)
        slots = self.query_one("#slot-table", DataTable)
        source.border_title = "source rows"
        slots.border_title = "destination: P-RAM"
        for label, key in (
            ("#", "num"),
            ("name", "name"),
            ("target", "target"),
            ("state", "state"),
            ("source", "source"),
        ):
            source.add_column(label, key=key)
        for label, key in (("#", "num"), ("current name", "current")):
            slots.add_column(label, key=key)
        self._fill_source()
        self._fill_slots()
        self._render_status()
        source.focus()

    def _source_state(self, index: int, plan: LoadPlan) -> tuple[str, Any]:
        """The target and state cell for one source row."""
        if index not in self._assignment:
            return "—", "unassigned"
        step = next(
            (entry for entry in plan.steps if entry.source_index == index),
            None,
        )
        if step is None:
            return str(self._assignment[index]), "unassigned"
        target = f"{step.slot:03d}"
        if step.state == "refused":
            return target, Text("refused", style="red")
        if step.state == "identical":
            return target, Text("identical", style="dim")
        if holds_real_program(step.current_name):
            return target, Text("overwrite", style="bold red")
        return target, "write"

    def _fill_source(self) -> None:
        table = self.query_one("#source-table", DataTable)
        plan = self.plan()
        for index, item in enumerate(self._items):
            target, state = self._source_state(index, plan)
            table.add_row(
                str(index + 1),
                literal(item.name),
                target,
                state,
                _source_display(item),
                key=str(index),
            )

    def _slot_styles(self, plan: LoadPlan) -> dict[int, str]:
        styles: dict[int, str] = {}
        for step in plan.steps:
            if step.state != "write" or not 0 <= step.slot < REGION.count:
                continue
            styles[step.slot] = (
                "bold red" if holds_real_program(step.current_name) else "bold"
            )
        return styles

    def _fill_slots(self) -> None:
        table = self.query_one("#slot-table", DataTable)
        plan = self.plan()
        styles = self._slot_styles(plan)
        for slot in range(REGION.count):
            style = styles.get(slot, "")
            number: Any = f"{slot:03d}"
            if style:
                number = Text(f"{slot:03d}", style=style)
            table.add_row(
                number,
                literal(self._destination.name_of(slot)),
                key=str(slot),
            )

    def _refresh(self) -> None:
        """Patch only the cells a mapping change can touch."""
        plan = self.plan()
        source = self.query_one("#source-table", DataTable)
        for index in range(len(self._items)):
            target, state = self._source_state(index, plan)
            source.update_cell(str(index), "target", target)
            source.update_cell(str(index), "state", state)
        slots = self.query_one("#slot-table", DataTable)
        styles = self._slot_styles(plan)
        for slot in range(REGION.count):
            style = styles.get(slot, "")
            number: Any = f"{slot:03d}"
            if style:
                number = Text(f"{slot:03d}", style=style)
            slots.update_cell(str(slot), "num", number)
        self._render_status(plan)

    # --- keys -------------------------------------------------------------

    _BOUND_KEYS = frozenset({"q", "u", "A"})

    def on_key(self, event: Key) -> None:
        key = event.key
        if len(key) == 1 and key not in self._BOUND_KEYS and not key.isdigit():
            # Stop the application's own bindings (`w`, `s`, `c`, ...)
            # while this modal owns the keyboard; hold the character as a
            # pending target number, and let `enter` refuse it.
            event.stop()
            self._entry += key
            self._say(f"target {self._entry}")

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        self._entry = ""
        if event.data_table.id == "source-table":
            index = self._cursor_index()
            if index is not None:
                self._follow_source(index)
                if not self._forced:
                    self._message = ""
                self._render_status()

    def _cursor_index(self) -> int | None:
        table = self.query_one("#source-table", DataTable)
        row = table.cursor_row
        return row if 0 <= row < len(self._items) else None

    def _slot_cursor(self) -> int | None:
        table = self.query_one("#slot-table", DataTable)
        row = table.cursor_row
        return row if 0 <= row < REGION.count else None

    def _slot_focused(self) -> bool:
        return self.query_one("#slot-table", DataTable).has_focus

    def _follow_source(self, index: int) -> None:
        slot = self._assignment.get(index)
        if slot is None or not 0 <= slot < REGION.count:
            return
        table = self.query_one("#slot-table", DataTable)
        if table.row_count:
            table.move_cursor(row=slot)

    def _lowest_free(self, used: set[int]) -> int | None:
        for slot in range(REGION.count):
            if slot not in used:
                return slot
        return None

    def _assign(self, index: int, slot: int) -> None:
        self._assignment[index] = slot
        self._entry = ""
        self._refresh()
        self._follow_source(index)
        self._say(f"row {index + 1} -> slot {slot:03d}")

    def _assign_to_highlighted(self) -> None:
        index = self._cursor_index()
        if index is None:
            self._say("no source row selected", refused=True)
            return
        slot = self._slot_cursor()
        if slot is None:
            self._say("no destination slot selected", refused=True)
            return
        holders = sorted(
            other
            for other, held in self._assignment.items()
            if held == slot and other != index
        )
        if holders:
            holder = holders[0]
            self._say(
                f"slot {slot:03d} is assigned to row {holder + 1} "
                f"({literal(self._items[holder].name)}); unassign it first "
                "with u",
                refused=True,
            )
            return
        self._assign(index, slot)

    # --- actions ----------------------------------------------------------

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_switch_pane(self) -> None:
        if self._slot_focused():
            self.query_one("#source-table", DataTable).focus()
        else:
            self.query_one("#slot-table", DataTable).focus()

    def _focused_table(self) -> DataTable[Any]:
        if self._slot_focused():
            return self.query_one("#slot-table", DataTable)
        return self.query_one("#source-table", DataTable)

    def action_cursor_home(self) -> None:
        table = self._focused_table()
        if table.row_count:
            table.move_cursor(row=0)

    def action_cursor_end(self) -> None:
        table = self._focused_table()
        if table.row_count:
            table.move_cursor(row=table.row_count - 1)

    def action_type_digit(self, digit: str) -> None:
        self._entry += digit
        self._say(f"target {self._entry}")

    def action_assign(self) -> None:
        index = self._cursor_index()
        if index is None:
            self._say("no source row selected", refused=True)
            return
        used = {
            slot for other, slot in self._assignment.items() if other != index
        }
        slot = self._lowest_free(used)
        if slot is None:
            self._say(
                f"no free slot in 000-{REGION.count - 1:03d}", refused=True
            )
            return
        self._assign(index, slot)

    def action_unassign(self) -> None:
        index = self._cursor_index()
        if index is None:
            return
        self._entry = ""
        if index in self._assignment:
            del self._assignment[index]
            self._refresh()
            self._say(f"unassigned row {index + 1}")
        else:
            self._say(f"row {index + 1} is not assigned")

    def action_assign_all(self) -> None:
        self._entry = ""
        used = set(self._assignment.values())
        free = [slot for slot in range(REGION.count) if slot not in used]
        assigned = 0
        for index in range(len(self._items)):
            if index in self._assignment:
                continue
            if assigned >= len(free):
                break
            self._assignment[index] = free[assigned]
            assigned += 1
        if assigned == 0:
            self._say(
                f"no free slot in 000-{REGION.count - 1:03d}", refused=True
            )
            return
        self._refresh()
        remaining = len(self._items) - len(self._assignment)
        if remaining:
            self._say(
                f"assigned {assigned} row(s); no free slot for the "
                f"{remaining} remaining",
                refused=True,
            )
        else:
            self._say(f"assigned {assigned} row(s)")

    def action_commit_target(self) -> None:
        entry, self._entry = self._entry, ""
        if not entry:
            if self._slot_focused():
                self._assign_to_highlighted()
            return
        index = self._cursor_index()
        if index is None:
            self._say("no source row selected", refused=True)
            return
        try:
            slot = int(entry)
        except ValueError:
            self._say(f"{entry!r} is not a number", refused=True)
            return
        if not 0 <= slot < REGION.count:
            self._say(
                f"slot must be 000-{REGION.count - 1:03d}, not {slot}",
                refused=True,
            )
            return
        self._assign(index, slot)

    def action_accept(self) -> None:
        if self._entry:
            self._say(
                f"target {self._entry} is not committed; press enter first",
                refused=True,
            )
            return
        if not self._assignment:
            self._say(
                "assign at least one row; nothing selected", refused=True
            )
            return
        problems = self._accept_problems()
        if problems:
            self._say("; ".join(problems), refused=True)
            return
        self.dismiss(MappingChoice(pairs=self.mapping()))

    def _accept_problems(self) -> list[str]:
        problems: list[str] = []
        plan = self.plan()
        for step in plan.refused:
            problems.append(
                f"row {step.source_index + 1} cannot use slot "
                f"{step.slot:03d}: {step.reason}"
            )
        return problems

    # --- status -----------------------------------------------------------

    def _highlighted_note(self, plan: LoadPlan) -> str:
        if self._entry:
            return ""
        index = self._cursor_index()
        if index is None or index not in self._assignment:
            return ""
        step = next(
            (entry for entry in plan.steps if entry.source_index == index),
            None,
        )
        if step is None or step.state != "write":
            return ""
        if holds_real_program(step.current_name):
            return f"will overwrite slot {step.slot:03d} ({step.current_name})"
        return f"writes into empty slot {step.slot:03d}"

    def _render_status(self, plan: LoadPlan | None = None) -> None:
        if plan is None:
            plan = self.plan()
        if plan.refused and not self._forced:
            text = "; ".join(
                f"row {step.source_index + 1}: {step.reason}"
                for step in plan.refused
            )
        else:
            text = self._message
            if not self._forced:
                note = self._highlighted_note(plan)
                if note and note not in text:
                    text = f"{text}; {note}" if text else note
        self.query_one("#load-status", Static).update(literal(text))

    def _say(self, message: str, *, refused: bool = False) -> None:
        self._message = message
        self._forced = refused
        self._render_status()
        if refused:
            notify = getattr(self.app, "notify_status", None)
            if callable(notify):
                notify(message, refused=True)


class LoadFenceScreen(ModalScreen[bool]):
    """Name what the mapping overwrites, arm, then fire.

    Opening sends nothing, arming sends nothing, firing is a different key
    and only while armed; any other key disarms. The worker takes the
    per-target safety copies before its first write.
    """

    DEFAULT_CSS = """
    LoadFenceScreen { align: center middle; }
    LoadFenceScreen > Vertical {
        width: 76; height: 80%; border: thick $error;
        background: $surface; padding: 1 2;
    }
    LoadFenceScreen #fence-scroll { height: 1fr; }
    LoadFenceScreen #fence-hint { height: auto; }
    LoadFenceScreen #fence-status { height: auto; }
    """

    BINDINGS: ClassVar[list[Any]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("q", "cancel", "Cancel"),
        Binding("a", "arm", "Arm", show=False),
        Binding("w", "fire", "Load", show=False),
        # Reading a long overwrite list must not disarm the fence; the
        # fire key stays separate, and these keys never fire.
        Binding("up", "scroll_up", "Up", show=False),
        Binding("down", "scroll_down", "Down", show=False),
        Binding("pageup", "page_up", "Page up", show=False),
        Binding("pagedown", "page_down", "Page down", show=False),
        Binding("home", "scroll_home", "Home", show=False),
        Binding("end", "scroll_end", "End", show=False),
    ]

    def __init__(self, plan: LoadPlan, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not plan.writing:
            raise ValueError("plan has no writing steps: nothing to fire")
        self._plan = plan
        self._armed = False

    def compose(self) -> ComposeResult:
        with Vertical():
            with VerticalScroll(id="fence-scroll"):
                yield Static("\n".join(self._body_lines()), id="fence-body")
            # The keys stay visible below the scroll: the overwrite list can
            # be 128 lines long, and guidance inside it scrolls out of sight.
            yield Static(self._hint(), id="fence-hint")
            yield Static("", id="fence-status")

    def _body_lines(self) -> list[str]:
        plan = self._plan
        writing = plan.writing
        lines = ["Load into P-RAM", f"{len(writing)} slot(s) will be written"]
        lost = sum(
            1 for step in writing if holds_real_program(step.current_name)
        )
        count_line = (
            f"{lost} of {len(writing)} slot(s) hold a program that "
            "will be lost"
        )
        lines.append(
            f"[bold red]{count_line}[/bold red]"
            if lost
            else f"[dim]{count_line}[/dim]"
        )
        for step in writing:
            shown = step.current_name or "empty"
            line = f"slot {step.slot:03d}: {literal(shown)}"
            if holds_real_program(step.current_name):
                line = f"[red]{line}[/red]"
            lines.append(line)
        if plan.identical:
            lines.append(
                f"[dim]{len(plan.identical)} slot(s) already hold the "
                "identical preset and are skipped[/dim]"
            )
        if self._armed:
            slots = ", ".join(f"{step.slot:03d}" for step in writing)
            lines.append(
                f"Armed: pressing w writes exactly slots {slots}; each "
                "target is read and safety-copied first."
            )
        return lines

    def _hint(self) -> str:
        """The persistent key line; never scrolled away with the list."""
        count = len(self._plan.writing)
        if self._armed:
            return (
                f"[bold yellow]ARMED[/bold yellow] — [b]w[/b] writes "
                f"{count} slot(s); any other key disarms · esc/q cancel"
            )
        return (
            "press [b]a[/b] to arm, then [b]w[/b] to write · "
            "↑↓ scroll · esc/q cancel"
        )

    def _refresh(self) -> None:
        self.query_one("#fence-body", Static).update(
            "\n".join(self._body_lines())
        )
        self.query_one("#fence-hint", Static).update(self._hint())

    def on_key(self, event: Key) -> None:
        if event.key in (
            "escape",
            "q",
            "w",
            "up",
            "down",
            "pageup",
            "pagedown",
            "home",
            "end",
        ):
            return
        if event.key == "a" and not self._armed:
            return
        event.stop()
        if self._armed:
            self._disarm()

    def _scroll(self) -> VerticalScroll:
        return self.query_one("#fence-scroll", VerticalScroll)

    def action_scroll_up(self) -> None:
        self._scroll().scroll_up()

    def action_scroll_down(self) -> None:
        self._scroll().scroll_down()

    def action_page_up(self) -> None:
        self._scroll().scroll_page_up()

    def action_page_down(self) -> None:
        self._scroll().scroll_page_down()

    def action_scroll_home(self) -> None:
        self._scroll().scroll_home()

    def action_scroll_end(self) -> None:
        self._scroll().scroll_end()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_arm(self) -> None:
        self._armed = True
        self._refresh()
        self.query_one("#fence-status", Static).update("")

    def action_fire(self) -> None:
        if not self._armed:
            self._say("not armed — press a first")
            return
        self.dismiss(True)

    def _disarm(self) -> None:
        self._armed = False
        self._refresh()
        self.query_one("#fence-status", Static).update(
            "disarmed — press a to arm"
        )

    def _say(self, message: str) -> None:
        self.query_one("#fence-status", Static).update(literal(message))
        notify = getattr(self.app, "notify_status", None)
        if callable(notify):
            notify(message, refused=True)
