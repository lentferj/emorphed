# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.
#
# emorphed is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.

"""A capture source whose device reads have already happened.

The shared library screen asks its capture source for items and expects the
answer immediately; it is a browser, not a device driver. emorphed reads
the unit in a worker and stages the frozen result here, so the screen's own
``c`` action can run on the main thread without opening a port or touching
a database.

The adapter is deliberately one-shot-ish: it refuses ``items()`` until the
worker has staged an outcome. An empty staged list is a real answer ("the
sweep found nothing"), which is different from "nobody has read yet".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vinsynlib.ui.library import CaptureItem

__all__ = ["SlotNote", "StagedCaptureSource"]


@dataclass(frozen=True)
class SlotNote:
    """One slot's annotations, copied at capture time.

    A copy, not a link: changing the favourites store afterwards does not
    change a captured row, and changing the library does not write back.
    """

    favourite: bool = False
    rating: int = 0
    tags: str = ""
    note: str = ""


class StagedCaptureSource:
    """The ``CaptureSource`` seam over an already-finished device sweep."""

    def __init__(self, label: str) -> None:
        self._label = label
        self._items: list[CaptureItem] | None = None
        self._failures: tuple[tuple[int, str], ...] = ()

    def label(self) -> str:
        """What the sweep read, for the insertion rows' provenance."""
        return self._label

    def stage(
        self,
        items: list[CaptureItem],
        failures: list[tuple[int, str]] | None = None,
    ) -> None:
        """Publish the worker's frozen result to the main thread."""
        self._items = list(items)
        self._failures = tuple(failures or ())

    def clear(self) -> None:
        """Forget the last sweep before a new one starts."""
        self._items = None
        self._failures = ()

    @property
    def failures(self) -> tuple[tuple[int, str], ...]:
        """Why slots are missing, in the shared ``(slot, sentence)`` shape."""
        return self._failures

    def items(self) -> list[CaptureItem]:
        """The staged items, never a device read."""
        if self._items is None:
            raise ValueError(
                "capture has not been read yet; stage the worker's result "
                "before asking"
            )
        return list(self._items)

    # ``vinsynlib`` reads failures duck-typed, so a callable spelling is
    # equally valid; exposed as a method for an adapter that prefers it.
    def failures_callable(self) -> list[tuple[int, str]]:
        return list(self._failures)


def failure_pairs(outcome: Any) -> list[tuple[int, str]]:
    """Flatten one capture outcome's failures into the screen's shape."""
    return [
        (failure.slot.index, str(failure.reason))
        for failure in getattr(outcome, "failures", ())
    ]
