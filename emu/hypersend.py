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
#
# You should have received a copy of the GNU General Public License along
# with this program. If not, see <http://www.gnu.org/licenses/>.

"""Plan and perform hyperpreset writes to the unit's stored RAM hyperpresets.

Sending a hyperpreset body back is one ``Hyperpreset Data`` frame, and it
**replaces** whatever is stored at the addressed index -- the destructive
hyperpreset operation, fenced here in the same fail-closed shape as
:mod:`emu.presetsend`:

* **plan the whole selection first**, so a non-hyperpreset row, an
  unwritable region, a duplicate target or an overrun refuses before a
  single request is sent;
* **read every target before writing any**, and keep the words as the
  undo inverse a later layer can use;
* **take a persisted safety copy of exactly those slots** into the backup
  tree, addressed by their ``H-RAM`` region and local number; a copy that
  cannot be written refuses the send;
* **write, then read back**, and report only the writes that agreed on
  all 237 words.

One difference from the preset send is deliberate and is the point of this
module: the sweep **stops at the first uncertain write**. A send that
errors, a read-back that errors, times out or disagrees leaves that slot
in an unknown state -- old body, new body, or neither is not known -- so
the slot is reported as ``uncertain``, the remaining targets are named
as ``unattempted``, and nothing further is sent. Continuing past an
uncertain write, as the preset sweep does for a plain disagreement,
would spend the unit's silence on slots whose predecessor may not have
landed. Only a write whose read-back agrees on every word counts as
sent.

Only :data:`emu.banks`' writable hyperpreset region, ``H-RAM``, is a
target. ``H-CARD`` is marked not writable and is refused here as well as
by the bridge and the demo, so no card hyperpreset is ever written by
this path. This module talks to a narrow device protocol; it holds no
UI, no port and no database, and it performs no undo, no selection and
no preview. Nothing here has been run against hardware: the Hyperpreset
Data frame is transcribed in :mod:`emu.messages` and the write/read-back
fence is exercised only synthetically (see TODO).
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from emu import backup, banks, records
from emu import messages as m
from emu.bridge import PRESET_GAP

__all__ = [
    "SAFETY_DIRNAME",
    "TARGET_REGION_ID",
    "HyperDevice",
    "HyperSendError",
    "HyperSendFailure",
    "HyperSendOutcome",
    "HyperSendTarget",
    "HypersendDevice",
    "HypersendError",
    "SendFailure",
    "SendOutcome",
    "SendTarget",
    "execute",
    "new_safety_dir",
    "plan",
    "region_of",
]

#: The one hyperpreset region this service will ever write.
TARGET_REGION_ID = "H-RAM"

#: The directory under the backup tree automatic safety copies go into.
SAFETY_DIRNAME = "safety"


class HyperDevice(Protocol):
    """The two operations a hyperpreset send needs, and nothing else.

    A narrow protocol on purpose: a test fake and
    :class:`emorphed.demo.DemoDevice` should not have to implement
    ``select`` or the midimap writes just to prove a hyperpreset write.
    Both the real bridge and the demo satisfy it.
    """

    device_id: int

    def read_hyperpreset(
        self, index: int, *, timeout: float | None = None
    ) -> list[int]: ...

    def send_hyperpreset(
        self, index: int, words: Any, *, timeout: float | None = None
    ) -> None: ...


#: Alias under the module's own spelling, for callers that reach for it.
HypersendDevice = HyperDevice


class HyperSendError(ValueError):
    """A selection that cannot be sent, or a safety copy that failed.

    Raised before the first write, so a caller may report it as "nothing
    sent" without wondering how far a sweep got.
    """


HypersendError = HyperSendError


@dataclass(frozen=True)
class SendTarget:
    """One body and the stored hyperpreset it will replace."""

    #: Kind-specific SysEx index, which is the target of the data frame.
    #: For ``H-RAM`` the index and the region-local display number are
    #: the same number only because the region starts at zero; the index
    #: is what goes on the wire, never a program change.
    index: int
    body: bytes
    name: str
    source_label: str
    #: The name the fence showed for the target, when one did. ``None``
    #: means no confirmed name; ``""`` is a real expectation of an
    #: empty/blank name. A target whose name has changed since that read
    #: refuses the whole send before any write.
    replaces: str | None = None
    #: The body the fence showed, when one did. The safety read must
    #: still match it, so a same-named but different hyperpreset also
    #: refuses.
    replaces_body: bytes | None = None

    @property
    def number(self) -> int:
        """The target's region-local number within ``H-RAM``."""
        return self.index - banks.region(TARGET_REGION_ID).first


#: The prefixed spelling, for callers that prefer it.
HyperSendTarget = SendTarget


@dataclass(frozen=True)
class SendFailure:
    """One hyperpreset that was attempted and did not read back agreeing.

    ``uncertain`` is ``True`` for every failure this service reports: a
    send or read-back that could not be confirmed leaves the slot's
    contents unknown, which is a different fact from "not sent".
    """

    index: int
    reason: str
    uncertain: bool = True


HyperSendFailure = SendFailure


@dataclass(frozen=True)
class SendOutcome:
    """What a send did, including what it never attempted."""

    sent: tuple[int, ...]
    #: The words each sent target held before the write, for undo.
    #: Only agreeing writes appear here; an uncertain slot's previous
    #: words are in the safety copy, not reported as an undo inverse
    #: for a write that may not have happened.
    previous: tuple[tuple[int, tuple[int, ...]], ...]
    failures: tuple[SendFailure, ...]
    backup_dir: str
    cancelled: bool
    attempted: int
    unattempted: tuple[int, ...]
    #: Slots a write was attempted on but whose outcome is unknown.
    #: At most one: the sweep stops at the first uncertain write, so
    #: ``sent``, ``uncertain`` and ``unattempted`` partition the
    #: planned targets.
    uncertain: tuple[int, ...] = ()


HyperSendOutcome = SendOutcome


def _attr(row: Any, name: str, default: Any = None) -> Any:
    """One attribute (or mapping key) off a row of any of the known shapes."""
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def region_of(label: str) -> str:
    """The region a stored provenance label names, or ``""`` when none.

    A capture stores the region id bare (``H-RAM``). An imported ``.sqs``
    container stores ``FORM 1 / H-RAM`` and an unbanked one
    ``unassigned / H-RAM``, and a file-load row stores ``H-RAM 003``, so
    the region is the id that occurs first in the label in every
    spelling this build writes. Anything else stays empty and is treated
    as unknown.
    """
    text = str(label or "")
    found = ""
    found_at = len(text) + 1
    for region_id in banks.region_ids():
        at = text.find(region_id)
        if at != -1 and at < found_at:
            found, found_at = region_id, at
    return found


def _display_name(row: Any) -> str:
    return str(_attr(row, "name", "") or "a row")


def _body_name(body: bytes) -> str:
    try:
        words = m.from_words(body)
        return m.decode_name(words[: m.NAME_CHARS]).rstrip()
    except m.ProtocolError:
        return ""


def _row_name(row: Any, body: bytes) -> str:
    name = str(_attr(row, "name", "") or "")
    return name or _body_name(body)


def _validate_body(raw: Any, display: str) -> bytes:
    try:
        return records.validate_body(bytes(raw), banks.Kind.HYPERPRESET)
    except (TypeError, ValueError) as exc:
        raise HyperSendError(f"{display!r}: {exc}") from exc


def _row_body(row: Any) -> bytes:
    """One hyperpreset body, validated; a bad body or kind refuses."""
    kind = str(_attr(row, "kind", "") or "")
    if kind and kind != banks.Kind.HYPERPRESET:
        raise HyperSendError(
            f"{kind} cannot be sent: only hyperpreset bodies have a "
            f"write message here"
        )
    raw = _attr(row, "body", None)
    if raw is None:
        raw = _attr(row, "record", None)
    if raw is None:
        words = _attr(row, "words", None)
        if words is None:
            raise HyperSendError(
                f"{_display_name(row)!r}: a hyperpreset row carries no "
                f"body; refusing to guess what to send"
            )
        try:
            raw = m.to_words(list(words))
        except (TypeError, ValueError) as exc:
            raise HyperSendError(f"{_display_name(row)!r}: {exc}") from exc
    return _validate_body(raw, _display_name(row))


def _optional_replaces_body(row: Any) -> bytes | None:
    raw = _attr(row, "replaces_body", None)
    if raw is None:
        return None
    return _validate_body(raw, _display_name(row))


def _optional_replaces(row: Any) -> str | None:
    raw = _attr(row, "replaces", None)
    return None if raw is None else str(raw)


def _slot_object(row: Any) -> Any:
    slot = _attr(row, "slot", None)
    if slot is None:
        return None
    if hasattr(slot, "region") and hasattr(slot, "index"):
        return slot
    return None


def _slot_object_index(slot: Any, label_region: str) -> tuple[int, str]:
    """The SysEx index (and region) a ``banks.Slot`` row targets."""
    region = slot.region
    slot_region = str(getattr(region, "id", "") or "")
    slot_kind = str(getattr(region, "kind", "") or "")
    if slot_kind and slot_kind != banks.Kind.HYPERPRESET:
        raise HyperSendError(
            f"{slot_region or 'a slot'} is a {slot_kind} region, not a "
            f"hyperpreset region, and is not writable here; only H-RAM "
            f"hyperpresets can be replaced"
        )
    if label_region and slot_region and label_region != slot_region:
        raise HyperSendError(
            f"a row's label names {label_region} but its slot is in "
            f"{slot_region}; refusing to guess its hyperpreset target"
        )
    raw_index = slot.index
    if isinstance(raw_index, bool) or not isinstance(raw_index, int):
        raise HyperSendError(
            f"a slot with index {raw_index!r} is not a hyperpreset "
            f"target; refusing to guess"
        )
    return raw_index, slot_region or label_region


def _explicit_number(row: Any) -> int | None:
    """The region-local slot a row carries, if it carries a usable one."""
    raw = _attr(row, "slot", None)
    if raw is None:
        raw = _attr(row, "source_slot", None)
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise HyperSendError(
            f"{_display_name(row)!r} has an unusable slot {raw!r}; "
            f"refusing to guess its hyperpreset target"
        )
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError as exc:
            raise HyperSendError(
                f"{_display_name(row)!r} has an unusable slot "
                f"{raw!r}; refusing to guess its hyperpreset target"
            ) from exc
    raise HyperSendError(
        f"{_display_name(row)!r} has an unusable slot {raw!r}; "
        f"refusing to guess its hyperpreset target"
    )


def _checked_region(region_id: str) -> banks.Region:
    """A named region, refused unless it is writable ``H-RAM``."""
    region = banks.region(region_id)
    if region.kind != banks.Kind.HYPERPRESET:
        raise HyperSendError(
            f"{region_id} is a {region.kind} region, not a "
            f"hyperpreset region, and is not writable here; only "
            f"H-RAM hyperpresets can be replaced"
        )
    if not region.writable or region_id != TARGET_REGION_ID:
        raise HyperSendError(
            f"{region_id} is not writable; only H-RAM "
            f"hyperpresets can be replaced"
        )
    return region


def _place(
    explicit: int | None,
    *,
    used: dict[int, str],
    sequential: int,
    display: str,
) -> int:
    """An explicit index, or the next free one; bounds are ``H-RAM``."""
    ram = banks.region(TARGET_REGION_ID)
    if explicit is not None:
        index = explicit
        if index in used:
            raise HyperSendError(
                f"two rows target hyperpreset {index:03d}: "
                f"{used[index]!r} and {display!r}; refusing to guess "
                f"which one goes there"
            )
    else:
        index = sequential
        while index in used:
            index += 1
    if not ram.first <= index <= ram.last:
        raise HyperSendError(
            f"{ram.label} holds {ram.count}; refusing to write "
            f"hyperpreset {index}"
        )
    return index


def _row_index(
    row: Any,
    *,
    used: dict[int, str],
    sequential: int,
) -> int:
    """The ``H-RAM`` index one row targets, refusing anything unwritable."""
    ram = banks.region(TARGET_REGION_ID)
    label = str(_attr(row, "source_label", "") or "")
    region_id = region_of(label)
    explicit: int | None = None
    number: int | None = None
    slot = _slot_object(row)
    if slot is not None:
        explicit, region_id = _slot_object_index(slot, region_id)
    elif isinstance(row, SendTarget):
        explicit = row.index
    else:
        number = _explicit_number(row)
    if label and not region_id:
        raise HyperSendError(
            f"{_display_name(row)!r} came from {label}, which is not "
            f"a known region; its hyperpreset target is unknown"
        )
    if region_id:
        region = _checked_region(region_id)
        if explicit is None and number is not None:
            explicit = region.first + number
    if explicit is None and number is not None:
        explicit = ram.first + number
    return _place(
        explicit,
        used=used,
        sequential=sequential,
        display=_display_name(row),
    )


def _source_label(row: Any) -> str:
    label = str(_attr(row, "source_label", "") or "")
    if label:
        return label
    slot = _slot_object(row)
    if slot is not None:
        region_id = str(getattr(slot.region, "id", "") or "")
        number = getattr(slot, "number", None)
        if region_id and isinstance(number, int):
            return f"{region_id} {number:03d}"
        return region_id
    return ""


def plan(rows: Sequence[Any]) -> tuple[SendTarget, ...]:
    """Freeze exactly which hyperpreset each row would replace.

    Every row must be a hyperpreset body (237 words, seven-bit clean);
    a row whose provenance is ``H-CARD`` -- or any preset or midimap
    region -- is refused, and so is a second row aimed at the same
    index and any index outside ``H-RAM``. A ``banks.Slot`` row targets
    its own slot. A row with no usable slot gets the next free ``H-RAM``
    index in selection order; nothing is guessed past the last RAM slot.
    """
    if not rows:
        raise HyperSendError(
            "choose at least one hyperpreset; nothing to send"
        )
    targets: list[SendTarget] = []
    used: dict[int, str] = {}
    sequential = banks.region(TARGET_REGION_ID).first
    for row in rows:
        body = _row_body(row)
        name = _row_name(row, body)
        index = _row_index(row, used=used, sequential=sequential)
        used[index] = name or "a row"
        sequential = index + 1
        targets.append(
            SendTarget(
                index=index,
                body=body,
                name=name,
                source_label=_source_label(row),
                replaces=_optional_replaces(row),
                replaces_body=_optional_replaces_body(row),
            )
        )
    return tuple(targets)


def new_safety_dir(prefix: str = "pre-hyper-send-") -> str:
    """Create a fresh directory for one send's safety copies."""
    root = os.path.join(backup.default_dir(), SAFETY_DIRNAME)
    os.makedirs(root, exist_ok=True)
    return tempfile.mkdtemp(prefix=prefix, dir=root)


def _validated_targets(
    targets: Sequence[Any],
) -> tuple[SendTarget, ...]:
    """Re-validate a planned selection before a single byte moves.

    :func:`plan` is the planner, but a caller can hand :func:`execute`
    targets it built itself. The same fences therefore run again here:
    every index in writable ``H-RAM``, no duplicates, every body (and
    fence body, when present) a whole hyperpreset body. A refusal here
    is a :class:`HyperSendError` before any read or write.
    """
    if not targets:
        raise HyperSendError(
            "choose at least one hyperpreset; nothing to send"
        )
    ram = banks.region(TARGET_REGION_ID)
    seen: dict[int, str] = {}
    checked: list[SendTarget] = []
    for target in targets:
        raw_index = _attr(target, "index", None)
        display = _display_name(target)
        if isinstance(raw_index, bool) or not isinstance(raw_index, int):
            raise HyperSendError(
                f"{display!r}: hyperpreset index {raw_index!r} is "
                f"unusable; only H-RAM (0-127) can be sent"
            )
        index: int = raw_index
        try:
            region = banks.region_for(banks.Kind.HYPERPRESET, index)
        except LookupError as exc:
            raise HyperSendError(
                f"hyperpreset {index} is outside H-RAM "
                f"(0-{ram.last}) and H-CARD; only H-RAM can be sent"
            ) from exc
        if region.id != TARGET_REGION_ID or not region.writable:
            raise HyperSendError(
                f"hyperpreset {index} is in {region.id}, which is not "
                f"writable; only H-RAM hyperpresets can be replaced"
            )
        if index in seen:
            raise HyperSendError(
                f"two rows target hyperpreset {index:03d}: "
                f"{seen[index]!r} and {display!r}; refusing to guess "
                f"which one goes there"
            )
        seen[index] = display
        raw_body = _attr(target, "body", None)
        if raw_body is None:
            raw_body = _attr(target, "record", None)
        if raw_body is None:
            raise HyperSendError(
                f"{display!r}: a hyperpreset target carries no body"
            )
        checked.append(
            SendTarget(
                index=index,
                body=_validate_body(raw_body, display),
                name=str(_attr(target, "name", "") or ""),
                source_label=str(_attr(target, "source_label", "") or ""),
                replaces=_optional_replaces(target),
                replaces_body=_optional_replaces_body(target),
            )
        )
    return tuple(checked)


def _read_previous(
    device: HyperDevice,
    targets: Sequence[SendTarget],
    *,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
) -> list[tuple[int, tuple[int, ...]]] | None:
    """Read every target before any write; a failure sends nothing.

    ``None`` means the user cancelled during the reads: nothing has been
    sent, and the caller reports every target as unattempted. Each read
    that answers reports ``phase="reading"`` as ``done`` grows, so a slow
    sweep does not look stalled before its first write.
    """
    previous: list[tuple[int, tuple[int, ...]]] = []
    total = len(targets)
    for target in targets:
        if cancel is not None and cancel.is_set():
            return None
        try:
            words = list(device.read_hyperpreset(target.index))
        except Exception as exc:
            raise HyperSendError(
                f"safety read of hyperpreset {target.index:03d} "
                f"failed; nothing sent: {exc}"
            ) from exc
        if len(words) != m.HYPERPRESET_WORDS:
            raise HyperSendError(
                f"hyperpreset {target.index:03d} read back "
                f"{len(words)} words, not {m.HYPERPRESET_WORDS}; "
                f"nothing sent"
            )
        if target.replaces is not None:
            actual = m.decode_name(words[: m.NAME_CHARS]).rstrip()
            if actual != target.replaces:
                raise HyperSendError(
                    f"hyperpreset {target.index:03d} changed on the "
                    f"unit since it was shown: {target.replaces!r} -> "
                    f"{actual!r}; nothing sent"
                )
        if target.replaces_body is not None:
            expected = m.from_words(target.replaces_body)
            if tuple(words) != tuple(expected):
                raise HyperSendError(
                    f"hyperpreset {target.index:03d} holds a "
                    f"different body on the unit than the fence "
                    f"showed; nothing sent"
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


def _safety_path(directory: str, index: int) -> str:
    """A fresh ``H-RAM``-named safety-copy path inside ``directory``."""
    ram = banks.region(TARGET_REGION_ID)
    number = index - ram.first
    stem = f"{TARGET_REGION_ID}-{number:03d}"
    path = os.path.join(directory, f"{stem}.json")
    counter = 1
    while os.path.exists(path):
        path = os.path.join(directory, f"{stem}-{counter}.json")
        counter += 1
    return path


def _write_safety_copies(
    device: HyperDevice,
    previous: Sequence[tuple[int, tuple[int, ...]]],
    directory: str,
    *,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
) -> bool:
    """Save one ``H-RAM`` device-backup copy per target; failure sends none.

    Each copy is one :func:`emu.backup.save_device` envelope holding the
    single region/slot-addressed record (``H-RAM:<number>``), so a later
    restore can address it by region and local number. ``False`` means
    the user cancelled during the copies. Nothing has been sent; the
    copies already written stay, as harmless evidence. Each saved copy
    reports ``phase="copying"``.
    """
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        raise HyperSendError(
            f"safety backup directory {directory!r} could not be "
            f"created; nothing sent: {exc}"
        ) from exc
    ram = banks.region(TARGET_REGION_ID)
    total = len(previous)
    for saved, (index, words) in enumerate(previous, start=1):
        if cancel is not None and cancel.is_set():
            return False
        try:
            record = backup.save_device(
                (
                    backup.DeviceBackupItem(
                        region=TARGET_REGION_ID,
                        number=index - ram.first,
                        kind=banks.Kind.HYPERPRESET,
                        body=m.to_words(words),
                    ),
                ),
                device_id=device.device_id,
                path=_safety_path(directory, index),
                source="emorphed (hyperpreset send safety)",
            )
        except Exception as exc:
            raise HyperSendError(
                f"safety backup of hyperpreset {index:03d} failed; "
                f"nothing sent: {exc}"
            ) from exc
        error = getattr(record, "error", "")
        if error:
            raise HyperSendError(
                f"safety backup of hyperpreset {index:03d} failed; "
                f"nothing sent: {error}"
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
        uncertain=(),
    )


def _prepare(
    device: HyperDevice,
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
    device: HyperDevice, target: SendTarget
) -> tuple[bool, SendFailure | None]:
    """Send one target and read it back: ``(sent, failure)``.

    Every one of the 237 words is compared; a failure of any kind -- the
    send raising, the read-back raising or timing out, a short reply, or
    a disagreement at any word -- is an uncertain failure. The caller
    stops the sweep there rather than spending further writes on a unit
    whose state for this slot is unknown.
    """
    words = list(m.from_words(target.body))
    try:
        device.send_hyperpreset(target.index, words)
        read_back = list(device.read_hyperpreset(target.index))
    except Exception as exc:
        reason = str(exc) or exc.__class__.__name__
        return False, SendFailure(target.index, reason, uncertain=True)
    agreed = sum(
        1
        for sent_word, got in zip(words, read_back, strict=False)
        if sent_word == got
    )
    if len(read_back) == len(words) and agreed == len(words):
        return True, None
    return (
        False,
        SendFailure(
            target.index,
            f"read-back disagreed ({agreed}/{len(words)} words agree)",
            uncertain=True,
        ),
    )


def execute(  # noqa: PLR0913 -- one knob per phase and refusal
    device: HyperDevice,
    targets: Sequence[SendTarget],
    *,
    directory: str | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[..., None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SendOutcome:
    """Back up, write and read back every target.

    The whole selection is re-validated first (``H-RAM`` only, no
    duplicates, whole 237-word bodies). Nothing is written until every
    target has been read and its safety copy saved; a refusal at that
    stage raises :class:`HyperSendError` and the unit is unchanged.
    Cancellation is checked during the safety reads and the copies as
    well as between writes, so a cancel never waits for a whole bank:
    stopping before the first write sends nothing and names every target
    unattempted.

    The sweep stops at the first uncertain write. That slot is reported
    in ``uncertain`` and in ``failures``, never as sent; every later
    target is named in ``unattempted`` and is not sent. ``previous``
    carries the pre-write words of the agreeing writes only.
    ``progress`` is called before each write as
    ``progress(index, attempted, planned, *, failures, phase="writing")``,
    and during the prepare sweep with ``phase="reading"`` / ``"copying"``.
    """
    checked = _validated_targets(targets)
    previous, directory, cancelled = _prepare(
        device, checked, directory, cancel, progress=progress
    )
    if cancelled or previous is None:
        return _cancelled_outcome(checked, directory or None)
    previous_by_index = dict(previous)

    sent: list[int] = []
    failures: list[SendFailure] = []
    uncertain: list[int] = []
    unattempted: list[int] = []
    cancelled = False
    attempted = 0
    for position, target in enumerate(checked):
        if cancel is not None and cancel.is_set():
            cancelled = True
            unattempted.extend(item.index for item in checked[position:])
            break
        if attempted:
            sleep(PRESET_GAP)
        attempted += 1
        if progress is not None:
            progress(
                target.index,
                attempted,
                len(checked),
                failures=len(failures),
                phase="writing",
            )
        written, failure = _write_one(device, target)
        if written:
            sent.append(target.index)
        elif failure is not None:
            failures.append(failure)
            uncertain.append(target.index)
            unattempted.extend(item.index for item in checked[position + 1 :])
            break
        if cancel is not None and cancel.is_set():
            cancelled = True
            unattempted.extend(item.index for item in checked[position + 1 :])
            break
    return SendOutcome(
        sent=tuple(sent),
        previous=tuple((index, previous_by_index[index]) for index in sent),
        failures=tuple(failures),
        backup_dir=directory,
        cancelled=cancelled,
        attempted=attempted,
        unattempted=tuple(unattempted),
        uncertain=tuple(uncertain),
    )
