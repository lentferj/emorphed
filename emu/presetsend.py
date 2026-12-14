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

"""Plan and perform preset writes to the unit's stored RAM presets.

A library row holds a preset body with its header stripped. Sending that
body back is one ``Preset Data`` frame, and it **replaces** whatever is
stored at the addressed index -- the one destructive preset operation this
build offers. Everything here exists to make that safe in the family's
order:

* **plan the whole selection first**, so an unwritable row, a duplicate
  target or an overrun refuses before a single request is sent;
* **read every target before writing any**, and keep the words as the
  undo inverse;
* **take a safety copy of exactly those slots** into the persistent
  backup tree; a copy that cannot be written refuses the send;
* **write, then read back**, and report only the writes that agreed.

Only :data:`emu.banks`' writable preset region is a target. ROM is fixed
in the instrument and the card region is marked not writable, so both are
refused rather than written and hoped for. This module talks to a
:class:`emu.device.Device`; it holds no UI, no port and no database.
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from emu import backup, banks, records
from emu import messages as m
from emu.bridge import PRESET_GAP

__all__ = [
    "PresetDevice",
    "PresetSendError",
    "SendFailure",
    "SendOutcome",
    "SendTarget",
    "execute",
    "new_safety_dir",
    "plan",
    "region_of",
]


class PresetDevice(Protocol):
    """The two operations a send needs, and nothing else.

    A narrow protocol on purpose: a test fake and :class:`emu.demo.DemoDevice`
    should not have to implement ``select`` or the midimap writes just to
    prove a preset write. Both the real bridge and the demo satisfy it.
    """

    device_id: int

    def read_preset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]: ...

    def send_preset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None: ...


#: The directory under the backup tree automatic safety copies go into.
#: A file there survives a reboot, unlike one in the system temporary
#: directory -- the same reason the sibling projects moved theirs.
SAFETY_DIRNAME = "safety"


class PresetSendError(ValueError):
    """A selection that cannot be sent, or a safety copy that failed.

    Raised before the first write, so a caller may report it as "nothing
    sent" without wondering how far a sweep got.
    """


@dataclass(frozen=True)
class SendTarget:
    """One body and the stored preset it will replace."""

    #: Kind-specific SysEx index, which is the target of the data frame.
    index: int
    body: bytes
    name: str
    source_label: str
    #: The name the fence showed for the target, when one did. ``None``
    #: means no confirmed name (the library and file sends); ``""`` is a
    #: real expectation of an empty/blank name. A target whose name has
    #: changed since that read refuses the whole send before any write.
    replaces: str | None = None
    #: The body the fence showed, when one did. The safety read must still
    #: match it, so a same-named but different program also refuses.
    replaces_body: bytes | None = None


@dataclass(frozen=True)
class SendFailure:
    """One preset that was attempted and did not read back agreeing."""

    index: int
    reason: str


@dataclass(frozen=True)
class SendOutcome:
    """What a send did, including what it never attempted."""

    sent: tuple[int, ...]
    #: The words each target held before the write, for undo. Index and
    #: words only: a body is enough to re-send, and the words are what the
    #: unit actually answered.
    previous: tuple[tuple[int, tuple[int, ...]], ...]
    failures: tuple[SendFailure, ...]
    backup_dir: str
    cancelled: bool
    attempted: int
    unattempted: tuple[int, ...]


def _preset_regions() -> list[banks.Region]:
    return banks.regions(banks.Kind.PRESET)


def _writable_preset_ids() -> tuple[str, ...]:
    return tuple(r.id for r in _preset_regions() if r.writable)


def region_of(label: str) -> str:
    """The region a stored provenance label names, or ``""`` when none.

    A capture stores the region id bare. An imported ``.sqs`` container
    stores ``FORM 1 / P-RAM`` and an unbanked one ``unassigned / P-RAM``,
    so the last `` / `` segment is the region in every spelling this
    build writes. Anything else stays empty and is treated as unknown.
    """
    text = str(label or "")
    if text in banks.region_ids():
        return text
    if " / " in text:
        tail = text.rsplit(" / ", 1)[-1]
        if tail in banks.region_ids():
            return tail
    return ""


def _row_body(row: Any) -> bytes:
    """One preset body, validated; a non-preset or a bad body refuses."""
    kind = str(getattr(row, "kind", "") or "")
    if kind != banks.Kind.PRESET:
        raise PresetSendError(
            f"{kind or 'a record'} cannot be sent: only preset bodies "
            f"have a write message in this build"
        )
    try:
        return records.validate_body(bytes(getattr(row, "record", b"")), kind)
    except m.ProtocolError as exc:
        raise PresetSendError(
            f"{getattr(row, 'name', 'a row')!r}: {exc}"
        ) from exc


def _row_index(
    row: Any,
    *,
    writable: tuple[str, ...],
    used: dict[int, str],
    sequential: int,
) -> int:
    """The RAM index one row targets, refusing anything unwritable."""
    ram = banks.region("P-RAM")
    label = str(getattr(row, "source_label", "") or "")
    region_id = region_of(label)
    raw_slot = getattr(row, "slot", None)
    if raw_slot is None:
        # A library row from the database carries its provenance as
        # ``source_slot``; a row built for the screen carries ``slot``.
        # Reading both keeps the CLI and the browser planning the same
        # target instead of the CLI silently allocating from slot 0.
        raw_slot = getattr(row, "source_slot", None)
    slot = (
        int(raw_slot)
        if isinstance(raw_slot, int) and not isinstance(raw_slot, bool)
        else None
    )
    if label and not region_id:
        raise PresetSendError(
            f"{getattr(row, 'name', 'a row')!r} came from {label}, "
            f"which is not a preset region; its target is unknown"
        )
    if region_id and region_id not in writable:
        raise PresetSendError(
            f"{region_id} is not writable; only "
            f"{', '.join(writable)} presets can be replaced"
        )
    if region_id in writable and slot is not None:
        index = banks.region(region_id).first + slot
    elif slot is not None:
        index = ram.first + slot
    else:
        index = sequential
    if slot is not None and index in used:
        # Two rows claiming one stored preset is ambiguous; moving one to a
        # neighbouring slot could overwrite an unrelated preset.
        name = str(getattr(row, "name", "") or "a row")
        raise PresetSendError(
            f"two rows target preset {index:03d}: {used[index]!r} and "
            f"{name!r}; refusing to guess which one goes there"
        )
    while index in used:
        index += 1
    if not ram.first <= index <= ram.last:
        raise PresetSendError(
            f"{ram.label} holds {ram.count}; refusing to write preset {index}"
        )
    return index


def plan(rows: Sequence[Any]) -> tuple[SendTarget, ...]:
    """Freeze exactly which preset each row would replace.

    Every row must be a preset body; a row whose provenance is a read-only
    region (ROM, or the card, which this build marks not writable) is
    refused, and so is a second row aimed at the same index. A row with no
    usable slot gets the next free RAM index in selection order, which is
    what a library row imported without provenance needs; nothing is
    guessed past the last RAM slot.
    """
    if not rows:
        raise PresetSendError("choose at least one preset; nothing to send")
    writable = _writable_preset_ids()
    targets: list[SendTarget] = []
    used: dict[int, str] = {}
    sequential = banks.region("P-RAM").first
    for row in rows:
        body = _row_body(row)
        index = _row_index(
            row, writable=writable, used=used, sequential=sequential
        )
        used[index] = str(getattr(row, "name", "") or "a row")
        sequential = index + 1
        targets.append(
            SendTarget(
                index=index,
                body=body,
                name=str(getattr(row, "name", "") or ""),
                source_label=str(getattr(row, "source_label", "") or ""),
            )
        )
    return tuple(targets)


def new_safety_dir(prefix: str = "pre-library-send-") -> str:
    """Create a fresh directory for one send's safety copies."""
    root = os.path.join(backup.default_dir(), SAFETY_DIRNAME)
    os.makedirs(root, exist_ok=True)
    return tempfile.mkdtemp(prefix=prefix, dir=root)


def _read_previous(
    device: PresetDevice,
    targets: Sequence[SendTarget],
    *,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
) -> list[tuple[int, tuple[int, ...]]] | None:
    """Read every target before any write; a failure sends nothing.

    ``None`` means the user cancelled during the reads: nothing has been
    sent, and the caller reports every target as unattempted. Each read
    that answers reports ``phase="reading"`` as ``done`` grows, so a slow
    128-slot sweep does not look stalled before its first write.
    """
    previous: list[tuple[int, tuple[int, ...]]] = []
    total = len(targets)
    for target in targets:
        if cancel is not None and cancel.is_set():
            return None
        try:
            words = list(device.read_preset(target.index))
        except (m.ProtocolError, TimeoutError, OSError) as exc:
            raise PresetSendError(
                f"safety read of preset {target.index:03d} failed; nothing "
                f"sent: {exc}"
            ) from exc
        if len(words) != m.PRESET_WORDS:
            raise PresetSendError(
                f"preset {target.index:03d} read back {len(words)} words, "
                f"not {m.PRESET_WORDS}; nothing sent"
            )
        if target.replaces is not None:
            actual = m.decode_name(words[: m.NAME_CHARS]).rstrip()
            if actual != target.replaces:
                raise PresetSendError(
                    f"preset {target.index:03d} changed on the unit since "
                    f"it was shown: {target.replaces!r} -> {actual!r}; "
                    "nothing sent"
                )
        if target.replaces_body is not None:
            expected = m.from_words(target.replaces_body)
            if tuple(words) != tuple(expected):
                raise PresetSendError(
                    f"preset {target.index:03d} holds a different body on "
                    "the unit than the fence showed; nothing sent"
                )
        previous.append((target.index, tuple(words)))
        if progress is not None:
            progress(
                target.index,
                len(previous),
                total,
                failures=0,
                phase="reading",
            )
    return previous


def _write_safety_copies(
    device: PresetDevice,
    previous: Sequence[tuple[int, tuple[int, ...]]],
    directory: str,
    *,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
) -> bool:
    """Save one preset backup per target; a failure sends nothing.

    ``False`` means the user cancelled during the copies. Nothing has
    been sent; the copies already written stay, as harmless evidence.
    Each saved copy reports ``phase="copying"``.
    """
    os.makedirs(directory, exist_ok=True)
    total = len(previous)
    for saved, (index, words) in enumerate(previous, start=1):
        if cancel is not None and cancel.is_set():
            return False
        try:
            record = backup.save_preset(
                list(words),
                device_id=device.device_id,
                slot=index,
                directory=directory,
                source="emorphed (library send safety)",
            )
        except Exception as exc:
            raise PresetSendError(
                f"safety backup of preset {index:03d} failed; nothing sent: "
                f"{exc}"
            ) from exc
        error = getattr(record, "error", "")
        if error:
            raise PresetSendError(
                f"safety backup of preset {index:03d} failed; nothing sent: "
                f"{error}"
            )
        if progress is not None:
            progress(index, saved, total, failures=0, phase="copying")
    return True


def _cancelled_outcome(
    targets: Sequence[SendTarget], directory: str | None
) -> SendOutcome:
    """A sweep stopped before its first write."""
    return SendOutcome(
        sent=(),
        previous=(),
        failures=(),
        backup_dir=directory or "",
        cancelled=True,
        attempted=0,
        unattempted=tuple(target.index for target in targets),
    )


def _prepare(
    device: PresetDevice,
    targets: Sequence[SendTarget],
    directory: str | None,
    cancel: threading.Event | None,
    progress: Callable[..., None] | None = None,
) -> tuple[list[tuple[int, tuple[int, ...]]] | None, str, bool]:
    """Read and safety-copy every target: ``(previous, directory, cancelled)``.

    ``cancelled`` is ``True`` when the user stopped it. ``directory`` is
    the one actually used, so a cancel during the copies still names the
    safety copies that were written; it is empty only when nothing was
    created.
    """
    if cancel is not None and cancel.is_set():
        return None, "", True
    previous = _read_previous(
        device, targets, cancel=cancel, progress=progress
    )
    if previous is None:
        return None, "", True
    directory = directory or new_safety_dir()
    if not _write_safety_copies(
        device, previous, directory, cancel=cancel, progress=progress
    ):
        return None, directory, True
    return previous, directory, False


def _write_one(
    device: PresetDevice, target: SendTarget
) -> tuple[bool, SendFailure | None, bool]:
    """Send one target and read it back: ``(sent, failure, stop)``.

    ``stop`` is set for a bare timeout, the silence that can mean a unit
    that has stopped talking; the sweep ends rather than spending one
    timeout per remaining slot.
    """
    words = list(m.from_words(target.body))
    try:
        device.send_preset(target.index, words)
        read_back = list(device.read_preset(target.index))
    except TimeoutError as exc:
        return False, SendFailure(target.index, str(exc)), True
    except (m.ProtocolError, OSError) as exc:
        return False, SendFailure(target.index, str(exc)), False
    agreed = sum(
        1
        for sent_word, got in zip(words, read_back, strict=False)
        if sent_word == got
    )
    if len(read_back) == len(words) and agreed == len(words):
        return True, None, False
    return (
        False,
        SendFailure(
            target.index,
            f"read-back disagreed ({agreed}/{len(words)} words agree)",
        ),
        False,
    )


def execute(  # noqa: C901, PLR0913 -- one branch per phase and refusal
    device: PresetDevice,
    targets: Sequence[SendTarget],
    *,
    directory: str | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SendOutcome:
    """Back up, write and read back every target.

    Nothing is written until every target has been read and its safety
    copy saved; a refusal at that stage raises :class:`PresetSendError`
    and the unit is unchanged. Cancellation is checked during the safety
    reads and the copies as well as between writes, so a cancel never waits
    for a whole bank: stopping before the first write sends nothing and
    names every target unattempted. A write whose read-back disagrees is a
    failure and is not reported as sent -- the read-back is the only
    evidence this build accepts. A bare timeout stops the sweep, because
    it is the silence that could mean a unit that is no longer talking,
    and the remaining targets are named as unattempted. ``progress`` is
    called before each write as
    ``progress(index, attempted, planned, *, failures)``.
    """
    targets = tuple(targets)
    if not targets:
        raise PresetSendError("choose at least one preset; nothing to send")
    previous, directory, cancelled = _prepare(
        device, targets, directory, cancel, progress=progress
    )
    if cancelled or previous is None:
        return _cancelled_outcome(targets, directory or None)
    previous_by_index = dict(previous)

    sent: list[int] = []
    failures: list[SendFailure] = []
    unattempted: list[int] = []
    cancelled = False
    attempted = 0
    for position, target in enumerate(targets):
        if cancel is not None and cancel.is_set():
            cancelled = True
            unattempted.extend(item.index for item in targets[position:])
            break
        if attempted:
            sleep(PRESET_GAP)
        attempted += 1
        if progress is not None:
            progress(
                target.index,
                attempted,
                len(targets),
                failures=len(failures),
                phase="writing",
            )
        written, failure, stop = _write_one(device, target)
        if written:
            sent.append(target.index)
        elif failure is not None:
            failures.append(failure)
        if stop:
            unattempted.extend(item.index for item in targets[position + 1 :])
            break
        if cancel is not None and cancel.is_set():
            cancelled = True
            unattempted.extend(item.index for item in targets[position + 1 :])
            break
    return SendOutcome(
        sent=tuple(sent),
        previous=tuple((index, previous_by_index[index]) for index in sent),
        failures=tuple(failures),
        backup_dir=directory,
        cancelled=cancelled,
        attempted=attempted,
        unattempted=tuple(unattempted),
    )
