# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is part of emorphed.
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.

"""Library previews share one disk-backed inverse per live edit buffer."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, TypeAlias, cast

from emu import backup, messages, params, presetsend, preview

if TYPE_CHECKING:
    from vinsynlib.ui.library import PreviewResult


class _Device(preview.PreviewDevice, Protocol):
    device_id: int

    def read_parameter(self, param: int) -> int | None: ...

    def audition(self) -> None: ...


class _Gate(Protocol):
    def refuse(self) -> str | None: ...


#: ``EmuLibraryPreviewer.preview`` shadows the module name inside the class,
#: so annotations there name the plan through this alias.
_Plan = preview.PreviewPlan

#: ``progress(phase, done, total)`` as :mod:`emu.preview` calls it.
Progress: TypeAlias = Callable[[str, int, int], None]


def _offsets(values: tuple[int, ...]) -> str:
    limit = 8
    shown = ", ".join(map(str, values[:limit]))
    if len(values) > limit:
        shown += f" +{len(values) - limit} more"
    return f"read-back mismatch at offsets {shown}"


class PreviewSession:
    """Keep the pre-library words, not the last preview's words."""

    def __init__(self, directory: str | None = None) -> None:
        self.directory = directory
        self._snapshots: dict[str, preview.Snapshot] = {}
        self._compare: bool | None = None

    def dirty(self, kind: str) -> bool:
        return kind in self._snapshots

    def kinds(self) -> tuple[str, ...]:
        return tuple(self._snapshots)

    def snapshot_for(
        self,
        device: _Device,
        kind: str,
        *,
        cancel: threading.Event | None = None,
        progress: Progress | None = None,
    ) -> preview.Snapshot:
        if kind in self._snapshots:
            return self._snapshots[kind]
        original = preview.snapshot(
            device, kind, cancel=cancel, progress=progress
        )
        try:
            if self.directory is None:
                self.directory = presetsend.new_safety_dir(
                    "pre-library-preview-"
                )
            # A parameter base labels this evidence, not a stored slot.
            record = backup.save_preset(
                original.words,
                device_id=device.device_id,
                slot=params.PRESET.base,
                directory=self.directory,
                source="emorphed (library preview edit buffer)",
            )
            if record.error:
                raise OSError(record.error)
        except Exception as exc:
            raise preview.PreviewError(
                f"safety copy failed; nothing was written: {exc}"
            ) from exc
        self._snapshots[kind] = original
        return original

    def compare_on(self, device: _Device) -> bool:
        if self._compare is None:
            try:
                self._compare = device.read_parameter(params.COMPARE_MODE) == 1
            except (messages.ProtocolError, OSError):  # Includes TimeoutError.
                self._compare = False
        return self._compare

    def restore_all(
        self,
        device: preview.PreviewDevice,
        *,
        cancel: threading.Event | None = None,
    ) -> list[str]:
        errors = []
        for kind in self.kinds():
            try:
                result = preview.restore(
                    device, self._snapshots[kind], cancel=cancel
                )
            except Exception as exc:
                errors.append(f"{kind} restore failed: {exc}")
                continue
            issues = []
            if result.cancelled:
                issues.append("cancelled")
            if result.mismatches:
                issues.append(_offsets(result.mismatches))
            if issues:
                errors.append(f"{kind} restore: {'; '.join(issues)}")
            else:
                del self._snapshots[kind]
        return errors


def _audition(device: _Device, play: bool, compare: bool) -> tuple[bool, str]:
    details = []
    played = False
    if play:
        try:
            device.audition()
            played = True
        except Exception as exc:
            details.append(f"loaded and verified; audition failed: {exc}")
    if compare:
        details.append(
            "Compare Mode On: the unit does not report its menu; SysEx edits "
            "are heard only while the Preset menu is enabled (manual p.26)."
        )
    return played, " ".join(details)


#: Shown in the preview popup before the snapshot is read. The Morpheus has
#: no documented command that reports which menu its display is showing
#: (manual p.227's command summary has requests for data and names only), so
#: Compare Mode is the one readable state that makes the Preset menu matter.
COMPARE_NOTICE = (
    "Compare Mode On: the unit does not report which menu is showing. "
    "SysEx edits are heard only while the Preset menu is enabled "
    "(manual p.26)."
)


class EmuLibraryPreviewer:
    def __init__(
        self,
        device_getter: Callable[[], object | None],
        gate: object,
        session: PreviewSession,
        cancel: threading.Event | None = None,
    ) -> None:
        self._device_getter = device_getter
        self._gate = cast(_Gate, gate)
        self._session = session
        #: Set by the application at quit: stops the snapshot and the load
        #: between parameters. The restore never takes it -- cancelling that
        #: would leave the buffer as the preview made it.
        self._cancel = cancel

    def preview(  # noqa: PLR0913
        self,
        record: bytes,
        kind: str,
        *,
        play: bool = False,
        progress: Progress | None = None,
        notice: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> PreviewResult:
        # The shared result lives in a module that imports Textual.
        from vinsynlib.ui import library  # noqa: PLC0415

        refusal = self._gate.refuse()
        if refusal is not None:
            return library.PreviewResult(library.PREVIEW_REFUSED, refusal)
        cancel = self._cancel if cancel is None else cancel
        try:
            device = cast(_Device | None, self._device_getter())
            if device is None:
                raise preview.PreviewError("no device")
            plan = preview.plan(record, kind)
            # Read Compare before the long snapshot, so the popup can say the
            # caveat while the user can still put the unit in the Preset menu.
            compare = self._session.compare_on(device)
            if compare and notice is not None:
                notice(COMPARE_NOTICE)
            self._session.snapshot_for(
                device, kind, cancel=cancel, progress=progress
            )
        except preview.PreviewError as exc:
            return library.PreviewResult(library.PREVIEW_REFUSED, str(exc))
        except Exception as exc:
            return library.PreviewResult(
                library.PREVIEW_REFUSED, f"{exc}; nothing was written"
            )
        return self._load(
            device,
            plan,
            play=play,
            compare=compare,
            progress=progress,
            cancel=cancel,
        )

    def _load(  # noqa: PLR0913
        self,
        device: _Device,
        plan: _Plan,
        *,
        play: bool,
        compare: bool,
        progress: Progress | None = None,
        cancel: threading.Event | None = None,
    ) -> PreviewResult:
        """Load a planned preset, then turn the read-back into a verdict."""
        from vinsynlib.ui import library  # noqa: PLC0415

        try:
            result = preview.load(
                device, plan, cancel=cancel, progress=progress
            )
        except Exception as exc:
            return library.PreviewResult(library.PREVIEW_FAILED, str(exc))
        if result.cancelled:
            return library.PreviewResult(
                library.PREVIEW_FAILED,
                f"cancelled after {result.written} of {plan.count} words; "
                "the buffer is partly loaded and is restored when the "
                "library closes",
            )
        if result.mismatches:
            return library.PreviewResult(
                library.PREVIEW_MISMATCH, _offsets(result.mismatches)
            )
        played, detail = _audition(device, play, compare)
        return library.PreviewResult(library.PREVIEW_VERIFIED, detail, played)
