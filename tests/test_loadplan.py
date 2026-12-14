# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The pure load planner: write, identical, refused, and the names."""

from __future__ import annotations

import library_fixtures as fx
import pytest

from emu import banks, messages
from emu.loadplan import (
    Destination,
    SourceItem,
    holds_real_program,
    plan_map,
)

KIND = banks.Kind.PRESET


def _item(name: str, *, seed: int = 0) -> SourceItem:
    return SourceItem(
        body=fx.body_for(KIND, name, seed=seed),
        name=name,
        source_label="P-RAM",
        source_slot=seed,
    )


def _body(item: SourceItem) -> bytes:
    return item.body


def _item_from_provenance(
    name: str,
    source_label: str,
    source_slot: int,
    *,
    seed: int = 0,
) -> SourceItem:
    return SourceItem(
        body=fx.body_for(KIND, name, seed=seed),
        name=name,
        source_label=source_label,
        source_slot=source_slot,
    )


def test_a_mapping_plans_one_write_per_pair() -> None:
    items = (_item("Alpha"), _item("Beta", seed=1))
    plan = plan_map(items, [(0, 3), (1, 7)])
    assert [step.state for step in plan.steps] == ["write", "write"]
    assert [step.slot for step in plan.steps] == [3, 7]
    assert [step.body for step in plan.steps] == [
        _body(items[0]),
        _body(items[1]),
    ]
    assert plan.clean and len(plan.writing) == 2  # noqa: PLR2004


def test_an_identical_body_is_not_written() -> None:
    item = _item("Alpha")
    plan = plan_map(
        (item,),
        [(0, 4)],
        Destination(names={4: "Alpha"}, bodies={4: item.body}),
    )
    (step,) = plan.steps
    assert step.state == "identical" and not plan.writing
    assert "identical" in step.reason


def test_a_name_only_plan_is_a_write_not_identical() -> None:
    item = _item("Alpha")
    plan = plan_map((item,), [(0, 4)], Destination(names={4: "Alpha"}))
    (step,) = plan.steps
    assert step.state == "write"
    assert step.current_name == "Alpha"
    assert step.current_body is None


def test_two_rows_for_one_slot_refuse_the_second_and_name_the_first() -> None:
    items = (_item("Alpha"), _item("Beta", seed=1))
    plan = plan_map(items, [(0, 5), (1, 5)])
    assert plan.steps[0].state == "write"
    assert plan.steps[1].state == "refused"
    assert "row 1" in plan.steps[1].reason
    assert [step.slot for step in plan.writing] == [5]


def test_an_out_of_range_slot_is_refused() -> None:
    plan = plan_map((_item("Alpha"),), [(0, 128)])
    (step,) = plan.steps
    assert step.state == "refused" and "128" in step.reason


def test_a_body_that_is_not_a_preset_is_refused() -> None:
    short = SourceItem(body=b"\x00\x01", name="Short")
    plan = plan_map((short,), [(0, 0)])
    (step,) = plan.steps
    assert step.state == "refused"


def test_a_source_index_outside_the_selection_is_an_error() -> None:
    with pytest.raises(ValueError, match="outside the selection"):
        plan_map((_item("Alpha"),), [(1, 0)])


def test_the_current_name_comes_from_the_body_when_it_was_read() -> None:
    item = _item("Alpha")
    body = fx.body_for(KIND, "Current", seed=9)
    plan = plan_map(
        (item,), [(0, 2)], Destination(names={2: "Stale"}, bodies={2: body})
    )
    (step,) = plan.steps
    assert step.current_name == "Current"
    assert step.current_body == body


@pytest.mark.parametrize(
    ("name", "real"),
    [
        ("", False),
        ("   ", False),
        ("INIT", False),
        ("INIT PATCH", False),
        ("unknown", True),
        ("Mph:Morpheus", True),
    ],
)
def test_holds_real_program(name: str, real: bool) -> None:
    assert holds_real_program(name) is real


def test_body_names_use_the_record_name_field() -> None:
    # The helper is private, but the public plan exposes its result.
    item = _item("Alpha")
    plan = plan_map(
        (item,), [(0, 0)], Destination(names={0: ""}, bodies={0: item.body})
    )
    (step,) = plan.steps
    assert step.current_name == "Alpha"


def test_the_record_name_is_the_first_twelve_words() -> None:
    item = _item("Alpha")
    assert (
        messages.decode_name(
            messages.from_words(item.body)[: messages.NAME_CHARS]
        ).rstrip()
        == "Alpha"
    )


def test_rom_and_card_provenance_never_becomes_the_destination() -> None:
    items = (
        _item_from_provenance("Alphabet", "P-RAM 000", 0, seed=0),
        _item_from_provenance("Beta", "P-ROM 128", 128, seed=1),
        _item_from_provenance("Gamma", "P-CARD 256", 256, seed=2),
    )
    plan = plan_map(items, [(0, 5), (1, 6), (2, 7)])
    assert [step.state for step in plan.steps] == [
        "write",
        "write",
        "write",
    ]
    assert [step.slot for step in plan.steps] == [5, 6, 7]
    assert [step.item.source_label for step in plan.steps] == [
        "P-RAM 000",
        "P-ROM 128",
        "P-CARD 256",
    ]
    assert all(step.slot != step.item.source_slot for step in plan.steps)
    assert plan.clean


def test_two_regions_aimed_at_one_slot_refuse_the_second() -> None:
    items = (
        _item_from_provenance("Beta", "P-ROM 128", 128, seed=1),
        _item_from_provenance("Gamma", "P-CARD 256", 256, seed=2),
    )
    plan = plan_map(items, [(0, 9), (1, 9)])
    assert [step.state for step in plan.steps] == ["write", "refused"]
    assert [step.slot for step in plan.steps] == [9, 9]
    assert "slot 009" in plan.steps[1].reason


def test_a_wrong_width_body_is_refused_and_not_clean() -> None:
    item = SourceItem(
        body=fx.body_for(KIND, "Alphabet", seed=0)[:-2],
        name="Alphabet",
        source_label="P-ROM 128",
        source_slot=128,
    )
    plan = plan_map((item,), [(0, 3)])
    (step,) = plan.steps
    assert step.state == "refused"
    assert not plan.clean


def test_an_identical_destination_wins_over_rom_provenance() -> None:
    body = fx.body_for(KIND, "Beta", seed=1)
    item = SourceItem(
        body=body,
        name="Beta",
        source_label="P-ROM 128",
        source_slot=128,
    )
    plan = plan_map(
        (item,),
        [(0, 7)],
        Destination(names={7: "Beta"}, bodies={7: body}),
    )
    (step,) = plan.steps
    assert [step.slot for step in plan.steps] == [7]
    assert step.state == "identical"
    assert plan.writing == ()
