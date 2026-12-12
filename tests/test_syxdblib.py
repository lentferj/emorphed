# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The staged capture adapter: no reads until the worker has answered."""

from __future__ import annotations

import library_fixtures as fx
import pytest

from emorphed.syxdblib import SlotNote, StagedCaptureSource, failure_pairs
from emu import banks
from vinsynlib.ui.library import CaptureItem, CaptureSource


def _item(kind: str = banks.Kind.PRESET, slot: int = 0) -> CaptureItem:
    return CaptureItem(
        slot=slot,
        name="Invented",
        record=fx.body_for(kind, "Invented"),
        kind=kind,
        favourite=True,
        rating=4,
        tags="tag",
        note="note",
        source_label="P-RAM",
    )


class TestTheStagedSource:
    def test_it_is_the_shared_protocol(self) -> None:
        assert isinstance(StagedCaptureSource("P-RAM"), CaptureSource)

    def test_items_before_staging_is_an_error(self) -> None:
        source = StagedCaptureSource("P-RAM")
        with pytest.raises(ValueError, match="has not been read"):
            source.items()

    def test_staged_items_come_back_in_order(self) -> None:
        source = StagedCaptureSource("M-RAM")
        first, second = _item(slot=0), _item(slot=1)
        source.stage([first, second])
        assert source.items() == [first, second]
        assert source.label() == "M-RAM"

    def test_the_caller_cannot_mutate_the_stage(self) -> None:
        source = StagedCaptureSource("P-RAM")
        source.stage([_item()])
        got = source.items()
        got.clear()
        assert len(source.items()) == 1

    def test_an_empty_stage_is_a_real_answer(self) -> None:
        source = StagedCaptureSource("P-RAM")
        source.stage([])
        assert source.items() == []

    def test_failures_keep_their_slot_and_sentence(self) -> None:
        source = StagedCaptureSource("P-CARD")
        source.stage([_item()], [(300, "no card fitted")])
        assert source.failures == ((300, "no card fitted"),)
        assert source.failures_callable() == [(300, "no card fitted")]

    def test_clear_forgets_the_last_sweep(self) -> None:
        source = StagedCaptureSource("P-RAM")
        source.stage([_item()], [(0, "failed")])
        source.clear()
        with pytest.raises(ValueError):
            source.items()
        assert source.failures == ()

    def test_slot_notes_are_plain_values(self) -> None:
        note = SlotNote(favourite=True, rating=5, tags="a,b", note="n")
        assert note.favourite and note.rating == 5  # noqa: PLR2004


class _Outcome:
    def __init__(self, failures: list[object]) -> None:
        self.failures = failures


class _Failure:
    def __init__(self, slot: banks.Slot, reason: str) -> None:
        self.slot = slot
        self.reason = reason


def test_failure_pairs_flatten_the_outcome() -> None:
    slot = banks.slot("P-RAM", 3)
    outcome = _Outcome([_Failure(slot, "checksum")])
    assert failure_pairs(outcome) == [(3, "checksum")]
