# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""File-send source grouping: regions, duplicates, and the whole bank."""

from __future__ import annotations

from pathlib import Path

import library_fixtures as fx
import pytest

from emu import banks
from emu.fileload import (
    REGION_ID,
    SourceGroup,
    groups,
    items_for,
    non_preset_count,
    preset_records,
    whole_bank_mapping,
)
from emu.importer import ImportSource, read_import


def _source(tmp_path: Path) -> tuple[ImportSource, tuple[bytes, ...]]:
    """One invented multi-region stream, and the preset bodies in it.

    Presets first, in P-RAM, P-ROM, P-CARD order of first appearance,
    with P-RAM index 0 repeated under a different body; then one
    hyperpreset, which is not a preset at all.
    """
    bodies = (
        fx.body_for(banks.Kind.PRESET, "Alphabet", seed=0),
        fx.body_for(banks.Kind.PRESET, "Beta", seed=1),
        fx.body_for(banks.Kind.PRESET, "Cobalt", seed=2),
        fx.body_for(banks.Kind.PRESET, "Beta", seed=3),
        fx.body_for(banks.Kind.PRESET, "Alphabet", seed=4),
    )
    frames = [
        fx.frame_for(banks.Kind.PRESET, 0, body=bodies[0]),
        fx.frame_for(banks.Kind.PRESET, 1, body=bodies[1]),
        fx.frame_for(banks.Kind.PRESET, 128, body=bodies[2]),
        fx.frame_for(banks.Kind.PRESET, 256, body=bodies[3]),
        fx.frame_for(banks.Kind.PRESET, 0, body=bodies[4]),
        fx.frame_for(banks.Kind.HYPERPRESET, 0, name="Cobalt"),
    ]
    path = tmp_path / "invented.syx"
    path.write_bytes(b"".join(frames))
    return read_import(str(path)), bodies


def test_the_destination_region_is_p_ram() -> None:
    assert REGION_ID == "P-RAM"
    assert banks.region(REGION_ID).count == 128  # noqa: PLR2004


def test_groups_follow_first_appearance_with_duplicates_kept(
    tmp_path: Path,
) -> None:
    source, _bodies = _source(tmp_path)
    found = groups(source)
    assert [group.region_id for group in found] == [
        "P-RAM",
        "P-ROM",
        "P-CARD",
    ]
    assert [group.count for group in found] == [3, 1, 1]
    assert found[0].numbers == (0, 1, 0)
    assert found[0].label == "Presets, RAM"
    assert found[0].choice_label() == "P-RAM — 3 preset(s)"
    assert found[1].label == "Presets, ROM"
    assert found[2].label == "Presets, card"
    assert all(isinstance(group, SourceGroup) for group in found)


def test_preset_records_keep_file_order_and_the_hyperpreset_is_counted(
    tmp_path: Path,
) -> None:
    source, bodies = _source(tmp_path)
    assert [record.body for record in preset_records(source)] == list(bodies)
    assert [record.slot.index for record in preset_records(source)] == [
        0,
        1,
        128,
        256,
        0,
    ]
    # Display numbers are region-local: wire index 128 in P-ROM is
    # number 0 there, and wire index 256 on the card is number 0 there.
    assert [record.slot.number for record in preset_records(source)] == [
        0,
        1,
        0,
        0,
        0,
    ]
    assert non_preset_count(source) == 1


def test_items_for_a_region_carry_its_bodies_names_and_provenance(
    tmp_path: Path,
) -> None:
    source, bodies = _source(tmp_path)
    rom = items_for(source, "P-ROM")
    assert len(rom) == 1
    # Wire index 128, region-local number 0: the label and slot are the
    # number, as everywhere else a source slot is shown.
    assert rom[0].source_label == "P-ROM 000"
    assert rom[0].source_slot == 0
    assert rom[0].name == "Cobalt"
    assert rom[0].body == bodies[2]
    assert rom[0].body == fx.body_for(banks.Kind.PRESET, "Cobalt", seed=2)


def test_a_repeated_slot_gives_two_items_in_file_order(
    tmp_path: Path,
) -> None:
    source, bodies = _source(tmp_path)
    ram = items_for(source, "P-RAM")
    assert [item.source_label for item in ram] == [
        "P-RAM 000",
        "P-RAM 001",
        "P-RAM 000",
    ]
    assert [item.source_slot for item in ram] == [0, 1, 0]
    assert [item.name for item in ram] == ["Alphabet", "Beta", "Alphabet"]
    assert [item.body for item in ram] == [bodies[0], bodies[1], bodies[4]]
    assert len(ram) == 3  # noqa: PLR2004


def test_a_missing_region_raises_naming_it_and_the_file(
    tmp_path: Path,
) -> None:
    source, _bodies = _source(tmp_path)
    with pytest.raises(ValueError, match="no H-RAM preset records") as exc:
        items_for(source, "H-RAM")
    assert "H-RAM" in str(exc.value)
    assert source.path in str(exc.value)


def test_whole_bank_mapping_pairs_items_onto_slots_in_order() -> None:
    assert whole_bank_mapping(3) == ((0, 0), (1, 1), (2, 2))
    assert whole_bank_mapping(0) == ()


def test_whole_bank_mapping_stops_at_the_ram_bank() -> None:
    mapping = whole_bank_mapping(200)
    assert len(mapping) == 128  # noqa: PLR2004
    assert mapping[0] == (0, 0)
    assert mapping[-1] == (127, 127)
