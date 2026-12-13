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
import time
from collections.abc import Callable, Sequence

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
        sleep: Callable[[float], None] = time.sleep,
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
    assert result.written == COUNT
    assert result.mismatches == tuple(range(40, COUNT))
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
    calls: list[tuple[int, int, int]] = []

    def progress(done: int, total: int) -> None:
        calls.append((done, total, len(gaps)))

    result = preview.load(
        device, preview.plan(BODY, KIND), sleep=gaps.append, progress=progress
    )
    assert result == preview.LoadResult((), False, COUNT)
    assert device.writes == list(range(COUNT))
    assert tuple(device.words) == TARGET
    assert gaps == [PARAM_GAP] * (COUNT - 1)
    assert calls == [(i, COUNT, i) for i in range(COUNT)]
    assert preview.restore(device, before, sleep=gaps.append) == result
    assert tuple(device.words) == ORIGINAL
    assert device.reads == list(range(COUNT)) * 3


def test_dropped_write_and_silent_read() -> None:
    device = Buffer()
    device.drop = 51
    result = preview.load(
        device, preview.plan(BODY, KIND), sleep=lambda _: None
    )
    assert result == preview.LoadResult((51,), False, COUNT)
    device.drop = 98
    device.silent = 42
    restored = preview.restore(
        device, preview.Snapshot(KIND, ORIGINAL), sleep=lambda _: None
    )
    # The read-back stops at the batch holding the silent word (41-48);
    # the dropped write at 98 is among the offsets it never reached, and
    # unreached offsets are mismatches, never agreement.
    assert restored == preview.LoadResult(
        (42, *range(49, COUNT)), False, COUNT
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
    assert result == preview.LoadResult((), True, limit)
    assert device.reads == device.writes == list(range(limit))
    assert tuple(device.words) == TARGET[:limit] + ORIGINAL[limit:]
