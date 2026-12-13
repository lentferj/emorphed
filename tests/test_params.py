# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""Parameter chart boundaries from the Morpheus Operation Manual, p.250."""

from __future__ import annotations

import pytest

from emu import banks, params, records


@pytest.mark.parametrize(
    ("kind", "first", "last"),
    [
        (banks.Kind.MIDIMAP, 2048, 2407),
        (banks.Kind.PRESET, 8192, 8469),
        (banks.Kind.HYPERPRESET, 8704, 8940),
    ],
)
def test_range(kind: str, first: int, last: int) -> None:
    block = params.range_for(kind)
    assert block.kind == kind
    assert block.count == records.WORD_COUNT[kind]
    assert params.param_for(kind, 0) == first
    assert params.param_for(kind, block.count - 1) == last
    assert params.kind_of(first) == kind
    assert params.kind_of(last) == kind
    assert params.kind_of(last + 1) is None
    for offset in (False, True, -1, block.count):
        with pytest.raises(ValueError, match=kind):
            params.param_for(kind, offset)


def test_unknown_kind() -> None:
    with pytest.raises(LookupError):
        params.range_for("unknown")


@pytest.mark.parametrize("value", [True, False, None, "8192", 8192.0])
def test_invalid_parameter(value: object) -> None:
    assert params.kind_of(value) is None  # type: ignore[arg-type]


def test_compare_mode_is_a_master_parameter() -> None:
    compare_mode = 326  # Master parameters, manual p.250.
    assert compare_mode == params.COMPARE_MODE
    assert params.kind_of(compare_mode) is None
