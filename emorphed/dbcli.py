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

"""The ``db-*`` commands: a local library, and the two fenced preset sends.

Import, listing, annotations, duplicate reports and capture all store the
Morpheus's own bodies in the shared :mod:`vinsynlib.syxdb` store. Capture
reads the instrument. Two commands write to it, and only through
:mod:`emu.presetsend` -- ``db-send`` (library rows to RAM presets) and
``db-file-send`` (the presets in one file to RAM presets), each requiring
``--yes`` and safety-copying every target first. Nothing here selects a
sound or restores hardware.

Two rules shape the file access:

* a report or dry run works on an SQLite **backup snapshot**, so the user's
  library is never migrated, opened for writing, or left in WAL mode by a
  listing;
* a live import or capture opens the real target only after every input has
  been parsed and the target checked, and commits each file (or the whole
  sweep) as one transaction.

Exit status: 0 completed, 1 an operational or partial failure, 2 a usage
mistake refused before any MIDI or library write.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sqlite3
import sys
import tempfile
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from emorphed.syxdblib import SlotNote
from emu import banks, importer, presetsend, records
from emu import capture as cap
from emu import favorites as favmod
from emu import messages as m
from emu import syxdb as libdb
from emu.device import Device
from vinsynlib import render, syxdb

__all__ = [
    "FileSendPlan",
    "UsageError",
    "plan_file_send",
    "preflight",
    "register",
    "run",
]

#: Context lines before an import's issue list is bounded. The remaining
#: count is always printed, so a bounded report cannot read as a whole one.
ISSUE_LIMIT = 20


class UsageError(ValueError):
    """A command line that cannot work, refused before any write."""

    def __init__(self, message: str, status: int = 2) -> None:
        super().__init__(message)
        self.status = status


# --- paths and stores --------------------------------------------------------


def _target_path(path: str | None) -> str:
    return path or libdb.default_path()


def _capture_target(args: argparse.Namespace) -> str:
    """The library to use for a capture: memory, for an implicit demo target.

    A demo sweep invents its data, so an unnamed ``--db`` must not resolve
    to the user's real, persistent library -- the same rule
    :func:`_capture_notes` already applies to the favourites snapshot. An
    explicit ``--db`` is still honoured, even in demo.
    """
    if getattr(args, "demo", False) and args.db is None:
        return ":memory:"
    return _target_path(args.db)


def _readonly_uri(path: str) -> str:
    quoted = urllib.parse.quote(os.path.abspath(path), safe="/")
    return f"file:{quoted}?mode=ro"


@contextlib.contextmanager
def _backup(path: str) -> Iterator[str]:
    """A committed-state copy of ``path`` in a scratch directory.

    ``Connection.backup`` reads through WAL, which copying a single file
    does not. The source is opened read-only and both handles are closed
    before the caller opens the copy with the shared store.
    """
    with tempfile.TemporaryDirectory(prefix="emorphed-library-") as folder:
        scratch = os.path.join(folder, "snapshot.db")
        source = sqlite3.connect(_readonly_uri(path), uri=True)
        destination = sqlite3.connect(scratch)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        yield scratch


@contextlib.contextmanager
def snapshot_store(path: str | None = None) -> Iterator[syxdb.SyxLibrary]:
    """A store safe to read, or to simulate writes in, without real data."""
    resolved = _target_path(path)
    if resolved == ":memory:" or not os.path.exists(resolved):
        store = syxdb.SyxLibrary(":memory:", codec=libdb.CODEC)
        try:
            yield store
        finally:
            store.close()
        return
    with _backup(resolved) as scratch:
        store = syxdb.SyxLibrary(scratch, codec=libdb.CODEC)
        try:
            yield store
        finally:
            store.close()


@contextlib.contextmanager
def mutable_store(
    path: str | None = None, *, create: bool = True
) -> Iterator[syxdb.SyxLibrary]:
    """The real library, opened only where the command intends to write."""
    resolved = _target_path(path)
    if not create and resolved != ":memory:" and not os.path.exists(resolved):
        raise FileNotFoundError(
            f"no library at {resolved}; import or capture first"
        )
    store = libdb.store(resolved)
    try:
        yield store
    finally:
        store.close()


def _check_target(store: syxdb.SyxLibrary) -> None:
    """Refuse a library holding rows this build cannot read.

    This is a compatibility check, not an ownership proof: the shared
    schema has no application column, so an empty shared-schema file cannot
    be assigned an owner. A foreign row that happens to have a known kind
    and an invalid body is still refused rather than mixed in silently.
    """
    for row in store.list_records(inactive=True):
        if row.kind not in libdb.CODEC.kinds:
            raise ValueError(
                f"library holds row {row.id} of unknown kind {row.kind!r}; "
                f"refusing to mix it with emorphed records"
            )
        try:
            records.validate_body(row.record, row.kind)
        except m.ProtocolError as exc:
            raise ValueError(
                f"library row {row.id} is not a valid {row.kind} body: {exc}"
            ) from exc


# --- shared reporting --------------------------------------------------------


def _table(rows: Sequence[Sequence[str]], headers: Sequence[str]) -> str:
    return render.table(headers, rows, empty="(nothing)")


def _report_issues(source: importer.ImportSource, *, limit: int = 20) -> None:
    """Name what a source could not use, bounded but never vague."""
    issues = list(source.issues)
    for issue in issues[:limit]:
        print(
            f"  {issue.location}: {issue.category}: {issue.detail}",
            file=sys.stderr,
        )
    if len(issues) > limit:
        print(
            f"  ...and {len(issues) - limit} more issue(s)",
            file=sys.stderr,
        )
    extra = []
    if source.foreign_frames:
        extra.append(f"{source.foreign_frames} foreign frame(s)")
    if source.other_messages:
        extra.append(f"{source.other_messages} other message(s)")
    if source.native_bodies:
        extra.append(f"{source.native_bodies} native SQS bod(ies)")
    if source.mixed_bodies:
        extra.append(f"{source.mixed_bodies} mixed SQS bod(ies)")
    if source.dropped:
        extra.append(f"{source.dropped} dropped SQS byte(s)")
    if extra:
        print(f"  also: {', '.join(extra)}", file=sys.stderr)


def _label(record: importer.ImportedRecord, fmt: str) -> str:
    if record.segment_ordinal is not None:
        return f"FORM {record.segment_ordinal} / {record.slot.region.id}"
    if fmt == "sqs":
        return f"unassigned / {record.slot.region.id}"
    return record.slot.region.id


def _kind_filter(
    source: importer.ImportSource, kind: str | None
) -> list[importer.ImportedRecord]:
    return [
        record
        for record in source.records
        if kind is None or record.slot.kind == kind
    ]


# --- duplicate walk ----------------------------------------------------------


@dataclass
class WalkResult:
    inserted: int = 0
    skipped: int = 0


def _warn_match(row: object, reason: str) -> None:
    print(f"  duplicate: {reason}", file=sys.stderr)


def _walk_import(
    store: syxdb.SyxLibrary,
    rows: Sequence[tuple[importer.ImportedRecord, str]],
    policy: syxdb.DuplicatePolicy,
    *,
    source_kind: str,
    source_path: str,
) -> WalkResult:
    """The one policy walk shared by live and dry-run imports."""
    result = WalkResult()
    for record, label in rows:
        matches = (
            []
            if policy is syxdb.DuplicatePolicy.BYPASS
            else store.find_matches(record.body, kind=record.slot.kind)
        )
        decision = syxdb.apply_policy(matches, policy)
        if isinstance(decision, syxdb.Skip):
            result.skipped += 1
            print(
                f"  skipped {record.slot.display}: {decision.reason}",
                file=sys.stderr,
            )
            continue
        if isinstance(decision, syxdb.Ask):
            # The family's CLI convention: a per-hit question has no TTY to
            # ask on, so it is announced and the incoming row is kept.
            print(
                f"  {record.slot.display}: duplicates an existing row; kept",
                file=sys.stderr,
            )
        store.insert_record(
            record.body,
            kind=record.slot.kind,
            source_kind=source_kind,
            source_path=source_path,
            source_slot=record.slot.number,
            source_label=label,
        )
        result.inserted += 1
    return result


def _walk_capture(
    store: syxdb.SyxLibrary,
    outcome: cap.CaptureOutcome,
    notes: dict[tuple[str, int], SlotNote],
    policy: syxdb.DuplicatePolicy,
) -> WalkResult:
    """Store a finished sweep under the same policy engine as an import."""
    result = WalkResult()
    for captured in outcome.records:
        note = notes.get(
            (captured.slot.region.id, captured.slot.number), SlotNote()
        )
        matches = (
            []
            if policy is syxdb.DuplicatePolicy.BYPASS
            else store.find_matches(captured.body, kind=captured.slot.kind)
        )
        decision = syxdb.apply_policy(matches, policy)
        if isinstance(decision, syxdb.Skip):
            result.skipped += 1
            print(
                f"  skipped {captured.slot.display}: {decision.reason}",
                file=sys.stderr,
            )
            continue
        if isinstance(decision, syxdb.Ask):
            print(
                f"  {captured.slot.display}: duplicates an existing row; kept",
                file=sys.stderr,
            )
        store.insert_record(
            captured.body,
            kind=captured.slot.kind,
            source_kind="device",
            source_path="",
            source_slot=captured.slot.number,
            source_label=captured.slot.region.id,
            favourite=note.favourite,
            rating=note.rating,
            tags=note.tags,
            note=note.note,
        )
        result.inserted += 1
    return result


# --- annotations snapshot ----------------------------------------------------


def _slot_notes(path: str | None) -> dict[tuple[str, int], SlotNote]:
    """Slot annotations read from a snapshot, or none when there is no file.

    A missing favourites database means "nothing to copy" and must not be
    created. A broken one is an error: silently capturing with no notes
    would look like the favourite had been cleared.
    """
    resolved = path or favmod.default_path()
    if not os.path.exists(resolved):
        return {}
    notes: dict[tuple[str, int], SlotNote] = {}
    with _backup(resolved) as scratch:
        store = favmod.Favorites(scratch)
        try:
            for entry in store.all():
                notes[(entry.bank_id, entry.number)] = SlotNote(
                    favourite=True,
                    rating=entry.rating,
                    tags=entry.tags,
                    note=entry.note,
                )
            for entry in store.dormant():
                notes.setdefault(
                    (entry.bank_id, entry.number),
                    SlotNote(
                        favourite=False,
                        rating=entry.rating,
                        tags=entry.tags,
                        note=entry.note,
                    ),
                )
        finally:
            store.close()
    return notes


def _capture_notes(
    args: argparse.Namespace,
) -> dict[tuple[str, int], SlotNote]:
    """The annotation snapshot a capture copies, demo-safe by default."""
    if args.demo and getattr(args, "favorites", None) is None:
        # A demo sweep must not copy the user's real slot annotations.
        return {}
    return _slot_notes(getattr(args, "favorites", None))


# --- command implementations -------------------------------------------------


def _cmd_import(args: argparse.Namespace) -> int:
    sources: list[
        tuple[importer.ImportSource, list[importer.ImportedRecord]]
    ] = []
    for path in args.file:
        source = importer.read_import(path)
        usable = _kind_filter(source, args.kind)
        sources.append((source, usable))
        print(
            f"{source.path}: {len(source.records)} native record(s), "
            f"{len(usable)} after --kind"
        )
        _report_issues(source)
    if not any(usable for _, usable in sources):
        print("no usable records to import", file=sys.stderr)
        return 1
    if args.dry_run:
        with snapshot_store(args.db) as store:
            try:
                _check_target(store)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            return _import_sources(store, sources, args, dry_run=True)
    # Probe before opening for writing, whether the target was named or is
    # the conventional path: `mutable_store` would otherwise create, migrate
    # or leave the real library in WAL mode before the check could refuse it.
    if os.path.exists(_target_path(args.db)):
        with snapshot_store(args.db) as probe:
            try:
                _check_target(probe)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
    with mutable_store(args.db) as store:
        try:
            _check_target(store)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return _import_sources(store, sources, args, dry_run=False)


def _import_sources(
    store: syxdb.SyxLibrary,
    sources: Sequence[
        tuple[importer.ImportSource, list[importer.ImportedRecord]]
    ],
    args: argparse.Namespace,
    *,
    dry_run: bool,
) -> int:
    policy = syxdb.policy_of(args)
    total = WalkResult()
    committed = 0
    partial = False
    for source, usable in sources:
        # A source with rejected frames is a partial result even when its
        # valid records import cleanly: the exit code is the only signal a
        # script has that something in this file was not stored.
        if source.issues:
            partial = True
        if not usable:
            print(f"{source.path}: nothing of the requested kind")
            continue
        rows = [(record, _label(record, source.format)) for record in usable]
        try:
            with store.transaction():
                result = _walk_import(
                    store,
                    rows,
                    policy,
                    source_kind=source.format,
                    source_path=source.path,
                )
        except (sqlite3.Error, ValueError, KeyError) as exc:
            print(
                f"{source.path}: rolled back: {exc}",
                file=sys.stderr,
            )
            partial = True
            continue
        total.inserted += result.inserted
        total.skipped += result.skipped
        if not dry_run:
            committed += 1
        verb = "would insert" if dry_run else "inserted"
        print(
            f"{source.path}: {verb} {result.inserted}, "
            f"skipped {result.skipped}"
        )
    verb = "would insert" if dry_run else "inserted"
    print(
        f"{verb} {total.inserted} record(s), skipped {total.skipped}"
        + (f" from {committed} file(s)" if committed else "")
    )
    return 1 if partial else 0


def _cmd_list(args: argparse.Namespace) -> int:
    selection = syxdb.selection_of(args)
    with snapshot_store(args.db) as store:
        rows = store.list_records(
            kind=args.kind,
            search=selection.search or None,
            favourites=selection.favs,
            rating_equal=selection.rating_equal,
            rating_at_least=selection.rating_at_least,
            order=args.order,
            inactive=args.inactive,
        )
        names = store.display_names(rows)
        table = [
            [
                str(row.id),
                row.kind,
                names.get(row.id, row.name),
                "*" * row.rating,
                "f" if row.favourite else "",
                row.source_label,
                "" if row.source_slot is None else str(row.source_slot),
            ]
            for row in rows
        ]
        if not rows:
            print(f"no records in {_target_path(args.db)}")
        print(
            _table(
                table,
                ["id", "kind", "name", "rating", "fav", "source", "slot"],
            )
        )
    return 0


def _one_id(store: syxdb.SyxLibrary, record_id: int) -> syxdb.SyxRecord:
    try:
        return store.get(record_id)
    except KeyError as exc:
        raise UsageError(f"no library record with id {record_id}", 1) from exc


def _cmd_fav(args: argparse.Namespace) -> int:
    with mutable_store(args.db, create=False) as store:
        _one_id(store, args.id)
        state = store.toggle_favourite(args.id)
        print(f"record {args.id} favourite: {'yes' if state else 'no'}")
    return 0


def _cmd_rate(args: argparse.Namespace) -> int:
    with mutable_store(args.db, create=False) as store:
        _one_id(store, args.id)
        store.set_rating(args.id, args.stars)
        print(f"record {args.id} rated {args.stars}")
    return 0


def _cmd_tag(args: argparse.Namespace) -> int:
    with mutable_store(args.db, create=False) as store:
        _one_id(store, args.id)
        store.set_tags(args.id, args.tags)
        print(f"record {args.id} tags replaced")
    return 0


def _cmd_note(args: argparse.Namespace) -> int:
    with mutable_store(args.db, create=False) as store:
        _one_id(store, args.id)
        store.set_note(args.id, args.text)
        print(f"record {args.id} note replaced")
    return 0


def _cmd_dedupe(args: argparse.Namespace) -> int:
    if args.discard:
        return _dedupe_discard(args)
    with snapshot_store(args.db) as store:
        groups = store.duplicate_groups(kind=args.kind)
        if not groups:
            print("no duplicate groups")
            return 0
        for group in groups:
            try:
                pairs = group.with_tiers(libdb.CODEC)
            except ValueError as exc:
                print(
                    f"group {group.best.id}: cannot tier: {exc}",
                    file=sys.stderr,
                )
                continue
            print(
                f"group {group.best.id} ({group.kind}): "
                f"keep {group.best.id} {group.best.name!r}"
            )
            for row, tier in pairs[1:]:
                print(f"  discard {row.id} {row.name!r}: {tier}")
    return 0


def _dedupe_discard(args: argparse.Namespace) -> int:
    with mutable_store(args.db, create=False) as store:
        groups = store.duplicate_groups(kind=args.kind)
        cleaned = 0
        deleted = 0
        failed = False
        for group in groups:
            try:
                group.with_tiers(libdb.CODEC)
            except ValueError as exc:
                print(
                    f"group {group.best.id}: refused, {exc}",
                    file=sys.stderr,
                )
                failed = True
                continue
            removed = 0
            for row in group.others:
                try:
                    with store.transaction():
                        store.discard(row.id, merge_into=group.best.id)
                except (sqlite3.Error, ValueError, KeyError) as exc:
                    print(
                        f"group {group.best.id}: {row.id} failed: {exc}",
                        file=sys.stderr,
                    )
                    failed = True
                    continue
                removed += 1
            if removed:
                cleaned += 1
                deleted += removed
                print(
                    f"group {group.best.id}: kept {group.best.id}, "
                    f"deleted {removed}"
                )
        print(
            f"cleaned {cleaned} of {len(groups)} group(s), "
            f"deleted {deleted} row(s)"
        )
    return 1 if failed else 0


def _send_rows(args: argparse.Namespace) -> list[Any]:
    """The library rows this command line selects, from a snapshot."""
    selection = syxdb.selection_of(args)
    kind = getattr(args, "kind", None) or banks.Kind.PRESET
    with snapshot_store(args.db) as store:
        rows = store.list_records(
            kind=kind,
            search=selection.search or None,
            favourites=selection.favs,
            rating_equal=selection.rating_equal,
            rating_at_least=selection.rating_at_least,
            order=getattr(args, "order", "id"),
        )
    wanted = getattr(args, "source_label", None)
    if wanted:
        rows = [
            r for r in rows if presetsend.region_of(r.source_label) == wanted
        ]
    return rows


def _report_send_outcome(outcome: presetsend.SendOutcome, planned: int) -> int:
    for failure in outcome.failures:
        print(
            f"  preset {failure.index:03d}: {failure.reason}",
            file=sys.stderr,
        )
    for index in outcome.unattempted:
        print(f"  preset {index:03d}: not attempted", file=sys.stderr)
    if outcome.cancelled:
        print(
            f"cancelled after {outcome.attempted}/{planned} request(s)",
            file=sys.stderr,
        )
    print(
        f"sent {len(outcome.sent)}, failed {len(outcome.failures)}, "
        f"unattempted {len(outcome.unattempted)}"
        + (f"; safety copies in {outcome.backup_dir}" if outcome.sent else "")
    )
    partial = bool(
        outcome.failures or outcome.unattempted or outcome.cancelled
    )
    return 1 if partial else 0


def _cmd_send(args: argparse.Namespace, device: Device | None) -> int:
    """Write selected preset bodies to the unit's stored RAM presets.

    The plan is built from a read-only snapshot before anything is sent,
    so a row that cannot be written refuses the whole selection. A live
    send takes one safety copy per target first (``emu.presetsend``), and
    only a read-back that agrees is reported as sent.
    """
    rows = _send_rows(args)
    if not rows:
        print("no records match; nothing sent", file=sys.stderr)
        return 1
    try:
        targets = presetsend.plan(rows)
    except presetsend.PresetSendError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        for target in targets:
            print(f"would write preset {target.index:03d} ({target.name!r})")
        print(f"would write {len(targets)} preset(s); nothing sent")
        return 0
    if device is None:
        print("error: db-send needs a device (or --demo)", file=sys.stderr)
        return 1
    try:
        outcome = presetsend.execute(device, targets)
    except presetsend.PresetSendError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return _report_send_outcome(outcome, len(targets))


@dataclass(frozen=True)
class _FileRow:
    """One file record in the shape :func:`presetsend.plan` reads.

    A library row and a file record carry the same facts under different
    names (``slot``/``source_slot``, a bare region id against a capture's
    provenance label); this adapter is that one translation, so the send
    planner is the only thing deciding a target.
    """

    kind: str
    record: bytes
    slot: int | None
    source_label: str
    name: str


def _file_rows(
    source: importer.ImportSource, *, slot: int | None
) -> tuple[list[_FileRow], int]:
    """The file's preset rows, and how many records were not presets."""
    rows: list[_FileRow] = []
    skipped = 0
    for record in source.records:
        if record.slot.kind != banks.Kind.PRESET:
            skipped += 1
            continue
        name = libdb.CODEC.name(record.body, record.slot.kind).rstrip()
        if slot is None:
            # Each record keeps the slot the file gave it, and its own
            # region: a ROM record is then refused by the planner rather
            # than silently retargeted.
            rows.append(
                _FileRow(
                    kind=record.slot.kind,
                    record=record.body,
                    slot=record.slot.number,
                    source_label=record.slot.region.id,
                    name=name,
                )
            )
        else:
            # An explicit --slot says "put the file here", so provenance is
            # deliberately overridden; the planner still refuses an overrun
            # or two rows aimed at one slot.
            rows.append(
                _FileRow(
                    kind=record.slot.kind,
                    record=record.body,
                    # ``len(rows)`` counts presets only, so a skipped
                    # hyperpreset does not leave a hole in the placement.
                    slot=slot + len(rows),
                    source_label=banks.region("P-RAM").id,
                    name=name,
                )
            )
    return rows, skipped


def _cmd_file_send(args: argparse.Namespace, device: Device | None) -> int:
    """Write the presets in one file straight to the unit's RAM presets.

    The second half of ``db-import``: the shape of ``tg500ed``'s ``send``.
    The file is read and the whole selection planned -- every
    body checked for width, every target resolved, every refusal named --
    before a port is opened, and the live write goes through the same
    :func:`emu.presetsend.execute` the library send and its undo use, so
    each target is read, safety-copied and read back.
    """
    try:
        targets = _plan_file_send(args)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}; nothing sent", file=sys.stderr)
        return 1
    for target in targets:
        print(
            f"  preset {target.index:03d} <- {target.name!r} "
            f"({target.source_label})"
        )
    if args.dry_run:
        print(f"would write {len(targets)} preset(s); nothing sent")
        return 0
    if device is None:
        print(
            "error: db-file-send needs a device (or --demo)", file=sys.stderr
        )
        return 1
    try:
        outcome = presetsend.execute(device, targets)
    except presetsend.PresetSendError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return _report_send_outcome(outcome, len(targets))


@dataclass(frozen=True)
class FileSendPlan:
    """One file's preset rows resolved to their RAM targets.

    ``source`` is the reader's report (path, container, every record and
    issue); ``skipped`` counts the records of another kind, which this build
    has no write message for. Nothing here has touched the unit.
    """

    source: importer.ImportSource
    targets: tuple[presetsend.SendTarget, ...]
    skipped: int


def plan_file_send(path: str, slot: int | None = None) -> FileSendPlan:
    """Read one file and plan every preset it holds, before any port.

    This is the shared half of ``db-file-send`` and the interactive
    ``s`` send, so the two cannot drift on provenance, skipping or target
    placement. Raises the readers' or planner's ``ValueError`` unchanged
    when the file cannot be sent; the caller says "nothing sent".
    """
    source = importer.read_import(path)
    rows, skipped = _file_rows(source, slot=slot)
    if not rows:
        raise ValueError(
            "the file holds no preset records; only presets have a write "
            "message in this build"
        )
    return FileSendPlan(source, presetsend.plan(rows), skipped)


def _plan_file_send(
    args: argparse.Namespace,
) -> tuple[presetsend.SendTarget, ...]:
    """Read the file and plan the whole selection, before any port.

    Raises ``ValueError`` (the file readers' and the planner's own type)
    with a sentence naming what is wrong; the caller adds "nothing sent".
    The summary line is printed once the whole plan exists, so a file whose
    only records are another kind says how many it held.
    """
    plan = plan_file_send(args.file, args.slot)
    skipped = plan.skipped
    print(
        f"{plan.source.path}: {plan.source.format}, "
        f"{len(plan.source.records)} record(s), "
        f"{len(plan.targets)} preset(s)"
        + (f", {skipped} non-preset record(s) skipped" if skipped else "")
    )
    return plan.targets


def _cmd_capture(  # noqa: C901, PLR0911 -- one exit per honest outcome
    args: argparse.Namespace, device: Device | None
) -> int:
    if device is None:
        print("error: capture needs a device (or --demo)", file=sys.stderr)
        return 1
    selected = cap.selection(args.region, args.slot or ())
    notes = _capture_notes(args)
    label = ", ".join(sorted({slot.region.id for slot in selected}))

    def progress(
        slot: banks.Slot, done: int, total: int, **_counts: int
    ) -> None:
        # The failure and unattempted counts are not part of the bar; the
        # list at the end of the sweep names each one instead.
        print(
            render.progress(slot.kind, done, total),
            end="",
            file=sys.stderr,
            flush=True,
        )

    try:
        outcome = cap.capture(device, selected, progress=progress)
    except KeyboardInterrupt:
        print("\ninterrupted; nothing was stored", file=sys.stderr)
        return 130
    print("", file=sys.stderr)
    for failure in outcome.failures:
        print(
            f"  {failure.slot.display}: {failure.reason}",
            file=sys.stderr,
        )
    if outcome.cancelled:
        print(
            f"cancelled after {outcome.attempted}/{outcome.planned} "
            f"request(s); nothing stored",
            file=sys.stderr,
        )
        return 1
    if outcome.unattempted:
        print(
            f"{len(outcome.unattempted)} slot(s) unattempted",
            file=sys.stderr,
        )
    if not outcome.records:
        print(f"nothing captured from {label}", file=sys.stderr)
        return 1
    policy = syxdb.policy_of(args)
    with mutable_store(_capture_target(args)) as store:
        try:
            _check_target(store)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        try:
            with store.transaction():
                result = _walk_capture(store, outcome, notes, policy)
        except (sqlite3.Error, ValueError, KeyError) as exc:
            print(f"capture rolled back: {exc}", file=sys.stderr)
            return 1
    print(f"captured {result.inserted}, skipped {result.skipped} from {label}")
    partial = bool(outcome.failures or outcome.unattempted)
    if partial:
        print(
            f"partial: {len(outcome.failures)} failed, "
            f"{len(outcome.unattempted)} unattempted",
            file=sys.stderr,
        )
    return 1 if partial else 0


# --- registration ------------------------------------------------------------


def register(sub: Any) -> None:
    """Add the eight ``db-*`` commands to the CLI's subparsers."""
    sp = sub.add_parser("db-import", help="import .syx, .sqs or .mid records")
    add_import_flags(sp, files=True)
    sp.set_defaults(handler=_cmd_import)

    sp = sub.add_parser("db-list", help="list library records")
    syxdb.add_cli(sp, policy=False, dry_run=False)
    sp.add_argument("--kind", choices=list(banks.Kind.ALL), default=None)
    sp.add_argument(
        "--order",
        choices=sorted(("id", "name", "rating", "added")),
        default="id",
    )
    sp.add_argument("--inactive", action="store_true")
    sp.set_defaults(handler=_cmd_list)

    for name, handler, help_text in (
        ("db-fav", _cmd_fav, "toggle a record's favourite mark"),
        ("db-rate", _cmd_rate, "set a record's rating"),
        ("db-tag", _cmd_tag, "replace a record's tags"),
        ("db-note", _cmd_note, "replace a record's note"),
    ):
        sp = sub.add_parser(name, help=help_text)
        syxdb.add_cli(sp, selection=False, policy=False, dry_run=False)
        sp.add_argument("id", type=int)
        if name == "db-rate":
            sp.add_argument("stars", type=int)
        elif name == "db-tag":
            sp.add_argument("tags")
        elif name == "db-note":
            sp.add_argument("text")
        sp.set_defaults(handler=handler)

    sp = sub.add_parser("db-dedupe", help="report or clean duplicate groups")
    syxdb.add_cli(sp, selection=False, policy=False, dry_run=False)
    sp.add_argument("--kind", choices=list(banks.Kind.ALL), default=None)
    mode = sp.add_mutually_exclusive_group()
    mode.add_argument("--report", action="store_true", default=True)
    mode.add_argument("--discard", action="store_true")
    sp.set_defaults(handler=_cmd_dedupe)

    sp = sub.add_parser(
        "db-send", help="write preset bodies to the unit's RAM presets"
    )
    syxdb.add_cli(sp, selection=True, policy=False, dry_run=True)
    sp.add_argument(
        "--kind",
        choices=list(banks.Kind.ALL),
        default=banks.Kind.PRESET,
        help="which kind of record to take from the library "
        "(default: preset, the only kind this build can write)",
    )
    sp.add_argument(
        "--source-label",
        default=None,
        metavar="REGION",
        choices=banks.region_ids(),
        help="only rows stored with this provenance region (e.g. P-RAM)",
    )
    # ``default=SUPPRESS`` so the global ``--yes`` before the subcommand is
    # not overwritten by this parser's default; either spelling arms it.
    sp.add_argument(
        "--yes",
        action="store_true",
        default=argparse.SUPPRESS,
        help="confirm writing to the unit; a live send without it is refused",
    )
    sp.add_argument("--order", choices=sorted(("id", "name")), default="id")
    sp.set_defaults(handler=_cmd_send, needs_device=True)

    sp = sub.add_parser(
        "db-file-send",
        help="write the presets in a file to the unit's RAM presets",
    )
    # No ``--db``: this command reads a file, never the library, and a flag
    # accepted and ignored is the trap the shared builder exists to close.
    sp.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="print the plan and write nothing; opens no port",
    )
    sp.add_argument(
        "file",
        help="a .syx, .sqs or .mid holding preset records",
    )
    sp.add_argument(
        "--slot",
        type=int,
        default=None,
        metavar="N",
        help="place the file's presets in RAM from slot N onwards instead "
        "of keeping each record's own slot",
    )
    sp.add_argument(
        "--yes",
        action="store_true",
        default=argparse.SUPPRESS,
        help="confirm writing to the unit; a live send without it is refused",
    )
    sp.set_defaults(handler=_cmd_file_send, needs_device=True)

    sp = sub.add_parser(
        "db-capture", help="read stored records into the library"
    )
    add_import_flags(sp, dry_run=False, kind=False)
    sp.add_argument(
        "--region",
        action="append",
        required=True,
        choices=banks.region_ids(),
        help="a region to read; repeat for more than one",
    )
    sp.add_argument(
        "--slot",
        action="append",
        type=int,
        default=[],
        help="one local number; needs exactly one --region",
    )
    sp.set_defaults(handler=_cmd_capture, needs_device=True)


def add_import_flags(
    sp: argparse.ArgumentParser,
    *,
    dry_run: bool = True,
    files: bool = False,
    kind: bool = True,
) -> None:
    """The flags import and capture share: policy, target, optional dry run."""
    syxdb.add_cli(sp, selection=False, dry_run=dry_run)
    if kind:
        sp.add_argument("--kind", choices=list(banks.Kind.ALL), default=None)
    if files:
        sp.add_argument("file", nargs="+")


def preflight(  # noqa: C901, PLR0912 -- one refusal per command
    args: argparse.Namespace,
) -> None:
    """Everything that can be refused before a port or library is opened."""
    command = args.command
    if command == "db-list":
        try:
            syxdb.selection_of(args)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
    elif command == "db-rate":
        if not 0 <= args.stars <= syxdb.MAX_RATING:
            raise UsageError(
                f"a rating is 0-{syxdb.MAX_RATING}, not {args.stars}"
            )
    elif command == "db-capture":
        try:
            cap.selection(args.region, args.slot or ())
        except (LookupError, ValueError) as exc:
            raise UsageError(str(exc)) from exc
        resolved = _capture_target(args)
        if resolved != ":memory:":
            if os.path.isdir(resolved):
                raise UsageError(
                    f"{resolved} is a directory, not a library file"
                )
            # An existing target is checked now, not after the device has
            # already answered: a broken file or an incompatible schema is
            # refused before any MIDI is opened, not after a slot is read.
            if os.path.exists(resolved):
                try:
                    with snapshot_store(resolved) as probe:
                        _check_target(probe)
                except (ValueError, sqlite3.Error, OSError) as exc:
                    raise UsageError(str(exc)) from exc
        try:
            _capture_notes(args)
        except (sqlite3.Error, RuntimeError, OSError) as exc:
            raise UsageError(str(exc)) from exc
    elif command == "db-send":
        try:
            syxdb.selection_of(args)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        if not getattr(args, "dry_run", False) and not getattr(
            args, "yes", False
        ):
            raise UsageError(
                "db-send replaces stored presets; pass --yes (or --dry-run "
                "to see the plan)"
            )
    elif command == "db-file-send":
        if not getattr(args, "dry_run", False) and not getattr(
            args, "yes", False
        ):
            raise UsageError(
                "db-file-send replaces stored presets; pass --yes (or "
                "--dry-run to see the plan)"
            )
        if args.slot is not None and not 0 <= args.slot < 128:  # noqa: PLR2004
            raise UsageError(f"--slot is 0-127 (RAM presets), not {args.slot}")
        if os.path.isdir(args.file):
            raise UsageError(f"{args.file} is a directory, not a file")
    elif command == "db-import":
        for path in args.file:
            if os.path.isdir(path):
                raise UsageError(f"{path} is a directory, not a file")


def run(args: argparse.Namespace, device: Device | None = None) -> int:
    """Dispatch one parsed ``db-*`` command."""
    handler: Callable[..., int | None] = args.handler
    if getattr(args, "needs_device", False):
        return int(handler(args, device) or 0)
    return int(handler(args) or 0)
