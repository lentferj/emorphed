# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Map library presets onto P-RAM slots before anything is written.

Pure: no MIDI, no files, no UI. A :class:`SourceItem` is one library row;
a mapping is ``(source_index, slot)`` pairs; a :class:`Destination` is the
current P-RAM names and (when read) bodies. The result is a
:class:`LoadPlan` whose steps are ``write``, ``identical`` or ``refused``.

The destination slot is the **display number** 0-127, the number the
browser and the front panel show within P-RAM -- not a program change and
not a SysEx bank offset. ``presetsend.SendTarget.index`` is that same
number for this region, so the planner and the writer meet on one field.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from emu import banks, messages, records

__all__ = [
    "Destination",
    "LoadPlan",
    "SourceItem",
    "Step",
    "holds_real_program",
    "plan_map",
]

#: The destination is the writable RAM preset region, display numbers 0-127.
_REGION = banks.region("P-RAM")
_SLOTS = range(_REGION.count)


@dataclass(frozen=True)
class SourceItem:
    """One library preset offered for a P-RAM slot."""

    body: bytes
    name: str
    source_label: str = ""
    source_slot: int | None = None


@dataclass(frozen=True)
class Destination:
    """What P-RAM holds now: names always, bodies when they were read.

    The name pass is one Preset List Request, fast and silent. The body
    pass reads only the mapped slots, so a mapping can name and compare
    exactly the targets it will touch without walking the whole bank.
    """

    names: Mapping[int, str]
    bodies: Mapping[int, bytes] | None = None

    def name_of(self, slot: int) -> str:
        if self.bodies is not None and slot in self.bodies:
            return _body_name(self.bodies[slot])
        return str(self.names.get(slot, "unknown"))


@dataclass(frozen=True)
class Step:
    """One source row and the P-RAM slot it would replace."""

    source_index: int
    item: SourceItem
    slot: int
    current_name: str
    body: bytes
    state: str  # "write" | "identical" | "refused"
    reason: str = ""
    #: The target's body when it was read, for the writer's change check.
    current_body: bytes | None = None


@dataclass(frozen=True)
class LoadPlan:
    """A whole mapping planned against one destination snapshot."""

    steps: tuple[Step, ...]

    @property
    def writing(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.state == "write")

    @property
    def identical(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.state == "identical")

    @property
    def refused(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.state == "refused")

    @property
    def clean(self) -> bool:
        return not self.refused


def holds_real_program(name: str) -> bool:
    """Whether a slot's name looks like a real program worth warning about.

    Display-only, like the sibling's helper: an empty or ``INIT ...`` name
    is treated as an empty slot, ``unknown`` (no name was read) and every
    other name as a real program. The fence still lists every slot it will
    write, whatever this says.
    """
    stripped = name.strip()
    if not stripped:
        return False
    upper = stripped.upper()
    return not (upper == "INIT" or upper.startswith("INIT "))


def _body_name(body: bytes) -> str:
    try:
        words = messages.from_words(body)
        return messages.decode_name(words[: messages.NAME_CHARS]).rstrip()
    except messages.ProtocolError:
        return "unknown"


def _refused(
    source_index: int,
    item: SourceItem,
    slot: int,
    current_name: str,
    reason: str,
) -> Step:
    return Step(
        source_index=source_index,
        item=item,
        slot=slot,
        current_name=current_name,
        body=bytes(item.body),
        state="refused",
        reason=reason,
    )


def plan_map(
    items: Sequence[SourceItem],
    mapping: Sequence[tuple[int, int]],
    destination: Destination | None = None,
) -> LoadPlan:
    """Plan ``(source_index, slot)`` pairs, in mapping order.

    A source index outside the selection is an error, not a refusal: there
    is no record to refuse. A slot outside 0-127, a body that is not a
    whole preset, or a second row aimed at the same slot is a per-step
    refusal with a reason. ``destination`` supplies the current names and,
    when the target bodies have been read, the identical check.
    """
    selection = tuple(items)
    pairs = tuple(mapping)
    for source_index, _slot in pairs:
        if not 0 <= source_index < len(selection):
            raise ValueError(
                f"row index {source_index} is outside the selection "
                f"of {len(selection)} row(s)"
            )
    destination = destination or Destination(names={})
    taken: dict[int, int] = {}
    steps: list[Step] = []
    for source_index, slot in pairs:
        item = selection[source_index]
        current_name = destination.name_of(slot) if slot in _SLOTS else ""
        if not 0 <= slot < _REGION.count:
            steps.append(
                _refused(
                    source_index,
                    item,
                    slot,
                    current_name,
                    f"P-RAM holds {_REGION.count} slots; {slot} is not one",
                )
            )
            continue
        if slot in taken:
            steps.append(
                _refused(
                    source_index,
                    item,
                    slot,
                    current_name,
                    f"slot {slot:03d} is already taken by row "
                    f"{taken[slot] + 1}",
                )
            )
            continue
        try:
            body = records.validate_body(item.body, banks.Kind.PRESET)
        except messages.ProtocolError as exc:
            steps.append(
                _refused(source_index, item, slot, current_name, str(exc))
            )
            continue
        taken[slot] = source_index
        current_body = (
            destination.bodies.get(slot)
            if destination.bodies is not None
            else None
        )
        if current_body == body:
            steps.append(
                Step(
                    source_index=source_index,
                    item=item,
                    slot=slot,
                    current_name=current_name,
                    body=body,
                    state="identical",
                    reason=(
                        f"slot {slot:03d} already holds an identical "
                        "preset; nothing to write"
                    ),
                    current_body=current_body,
                )
            )
            continue
        steps.append(
            Step(
                source_index=source_index,
                item=item,
                slot=slot,
                current_name=current_name,
                body=body,
                state="write",
                current_body=current_body,
            )
        )
    return LoadPlan(tuple(steps))
