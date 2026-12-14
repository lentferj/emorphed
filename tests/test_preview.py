# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Synthetic preset edit-buffer exchanges; no stored slots or ports."""

import threading
from collections.abc import Sequence

import pytest

from emu import banks, messages, preview
from emu.bridge import PARAM_GAP

KIND = banks.Kind.PRESET
BASE = 8192
COUNT = 278
ORIGINAL = tuple(range(COUNT))
TARGET = tuple(range(COUNT, COUNT * 2))
BODY = messages.to_words(TARGET)


class Buffer:
    def __init__(self) -> None:
        self.words = list(ORIGINAL)
        self.writes: list[int] = []
        self.reads: list[int] = []
        self.drop: int | None = None
        self.silent: int | None = None
        self.stop_after: int | None = None
        self.cancel = threading.Event()

    def write_parameter(self, param: int, value: int) -> None:
        offset = param - BASE
        self.writes.append(offset)
        if offset != self.drop:
            self.words[offset] = value
        if len(self.writes) == self.stop_after:
            self.cancel.set()

    def read_parameters(
        self,
        param_numbers: Sequence[int],
        *,
        cancel: threading.Event | None = None,
    ) -> list[int | None]:
        values: list[int | None] = [None] * len(param_numbers)
        for i, number in enumerate(param_numbers):
            if cancel is not None and cancel.is_set():
                break
            offset = number - BASE
            self.reads.append(offset)
            if offset != self.silent:
                values[i] = self.words[offset]
        return values


def test_plan() -> None:
    result = preview.plan(BODY, KIND)
    assert result.kind == KIND
    assert result.base == BASE
    assert result.count == COUNT
    assert result.params == tuple(range(BASE, BASE + COUNT))
    assert result.words == TARGET


@pytest.mark.parametrize("kind", [banks.Kind.HYPERPRESET, banks.Kind.MIDIMAP])
def test_presets_only(kind: str) -> None:
    device = Buffer()
    with pytest.raises(preview.PreviewError, match="preview covers presets"):
        preview.plan(BODY, kind)
    with pytest.raises(preview.PreviewError, match="preview covers presets"):
        preview.snapshot(device, kind)
    with pytest.raises(preview.PreviewError, match="preview covers presets"):
        preview.restore(device, preview.Snapshot(kind, ORIGINAL))
    assert not device.reads and not device.writes


@pytest.mark.parametrize("body", [BODY[:-1], b"\x80" + BODY[1:]])
def test_bad_body(body: bytes) -> None:
    with pytest.raises(preview.PreviewError):
        preview.plan(body, KIND)


def test_snapshot_requires_every_word() -> None:
    device = Buffer()
    device.silent = 17
    with pytest.raises(
        preview.PreviewError,
        match="did not answer at offset 17; nothing was written",
    ):
        preview.snapshot(device, KIND)
    assert not device.writes


def test_silent_unit_is_found_by_one_read() -> None:
    device = Buffer()
    device.silent = 0
    with pytest.raises(preview.PreviewError, match="offset 0"):
        preview.snapshot(device, KIND)
    assert device.reads == [0]


def test_silence_mid_sweep_stops_at_its_batch() -> None:
    device = Buffer()
    device.silent = 17
    with pytest.raises(preview.PreviewError, match="offset 17"):
        preview.snapshot(device, KIND)
    # One probe word, then batches of eight: 1-8, 9-16, 17-24 -- and no more.
    assert device.reads == list(range(25))


def test_silent_readback_reports_every_unreached_offset() -> None:
    device = Buffer()
    device.silent = 40
    result = preview.load(
        device, preview.plan(BODY, KIND), sleep=lambda _: None
    )
    # The sound words are read back from offset 12; the silent batch is
    # 37-44 and everything after it is unreached. The name is not written
    # at all when the sound did not read back, so 266 words were attempted.
    assert result.written == COUNT - preview.NAME_WORDS
    assert result.mismatches == (40, *range(45, COUNT))
    assert max(device.reads) < 40 + preview.READ_BATCH


def test_cancelled_snapshot() -> None:
    device = Buffer()
    device.cancel.set()
    with pytest.raises(preview.PreviewError, match="cancelled at offset 0"):
        preview.snapshot(device, KIND, cancel=device.cancel)
    assert not device.reads and not device.writes


def test_load_pacing_and_restore() -> None:
    device = Buffer()
    before = preview.snapshot(device, KIND)
    assert before == preview.Snapshot(KIND, ORIGINAL)
    gaps: list[float] = []
    calls: list[tuple[str, int, int]] = []

    def progress(phase: str, done: int, total: int) -> None:
        calls.append((phase, done, total))

    result = preview.load(
        device, preview.plan(BODY, KIND), sleep=gaps.append, progress=progress
    )
    assert result == preview.LoadResult((), False, COUNT)
    # Sound words first, the twelve name words last.
    assert device.writes == [
        *range(preview.NAME_WORDS, COUNT),
        *range(preview.NAME_WORDS),
    ]
    assert tuple(device.words) == TARGET
    body = COUNT - preview.NAME_WORDS
    assert gaps == [PARAM_GAP] * (body // preview.WRITE_BURST)
    assert calls[0] == ("writing", 0, body)
    assert ("writing name", 0, preview.NAME_WORDS) in calls
    assert calls[-1] == (
        "checking name",
        preview.NAME_WORDS,
        preview.NAME_WORDS,
    )
    assert preview.restore(device, before, sleep=gaps.append) == result
    assert tuple(device.words) == ORIGINAL
    body_reads = [
        *range(preview.NAME_WORDS, COUNT),
        *range(preview.NAME_WORDS),
    ]
    assert device.reads == [*range(COUNT), *body_reads, *body_reads]


def test_dropped_write_and_silent_read() -> None:
    device = Buffer()
    device.drop = 51
    result = preview.load(
        device, preview.plan(BODY, KIND), sleep=lambda _: None
    )
    # A sound word disagreed, so the name was never written.
    assert result == preview.LoadResult(
        (51,), False, COUNT - preview.NAME_WORDS
    )
    device.drop = 98
    device.silent = 42
    restored = preview.restore(
        device, preview.Snapshot(KIND, ORIGINAL), sleep=lambda _: None
    )
    # The sound read-back starts at offset 12; its silent batch is 37-44,
    # so 43 and 44 agree and 45 onwards were never reached. The dropped
    # write at 98 is among those unreached offsets, never an agreement.
    assert restored == preview.LoadResult(
        (42, *range(45, COUNT)), False, COUNT - preview.NAME_WORDS
    )


def test_cancel_still_reads_back_written_prefix() -> None:
    device = Buffer()
    limit = 9
    device.stop_after = limit
    result = preview.load(
        device,
        preview.plan(BODY, KIND),
        cancel=device.cancel,
        sleep=lambda _: None,
    )
    # The sound words are written first; a cancel after nine of them leaves
    # the name untouched and reads back exactly what was sent.
    assert result == preview.LoadResult((), True, limit)
    assert device.reads == device.writes == list(range(12, 12 + limit))
    expected = list(ORIGINAL)
    expected[12 : 12 + limit] = TARGET[12 : 12 + limit]
    assert tuple(device.words) == tuple(expected)
