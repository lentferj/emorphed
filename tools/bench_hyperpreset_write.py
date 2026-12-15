#!/usr/bin/env python3
# ruff: noqa: PLR2004
# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is at tools/bench_hyperpreset_write.py.
#
# It replaces one stored H-RAM hyperpreset, reads all 237 words back, then
# puts the original back and reads all 237 words back again. Human-attended
# only: it REQUIRES --yes and refuses to run without a TTY, because it
# erases what is at the slot and cannot be undone remotely. NEVER WRITES by
# default, and never runs under --demo: it needs the real unit.
#
# It never writes into the repository and never keeps a real hyperpreset's
# name anywhere but the terminal.

"""Prove an H-RAM hyperpreset write on a real Morpheus, and put it back.

This is a bench tool, not part of emorphed. It opens the Morpheus the way
``morphcli`` does, reads hyperpreset ``--index`` (0-127, H-RAM only), backs
it up as one region-addressed ``H-RAM`` device-backup envelope the normal
restore flow accepts, replaces it with the body in ``--replacement``,
reads all 237 words back and checks agreement, then writes the original
back and reads it back again, so the slot is as it was.

It requires ``--yes`` and refuses to run without a TTY, because it changes
what the unit holds and cannot be undone remotely. It never runs under
``--demo``: it needs the real unit. H-CARD (128-255) is refused before a
byte is sent, and a replacement body that is not exactly 237 fourteen-bit
words is refused before anything is written.
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emu import backup as emu_backup
from emu import banks as emu_banks
from emu import bridge as emu_bridge
from emu import config as emu_config
from emu import messages as emu_messages
from vinsynlib import cli as vcli
from vinsynlib import render

#: Step labels printed in the results table.
STEP_READ = "1"
STEP_BACKUP = "2"
STEP_WRITE = "3"
STEP_RESTORE = "4"

HYPERPRESET_WORDS = emu_messages.HYPERPRESET_WORDS  # 237


@dataclass(frozen=True)
class Plan:
    """The pure part of one write: which slot and which replacement body.

    The body is validated here (width and fourteen-bit range), but nothing
    is sent: the device round trips happen in :func:`main`.
    """

    index: int
    replacement: list[int]

    @property
    def label(self) -> str:
        return f"H-RAM {self.index:03d}"


def slot_index(value: Any) -> tuple[int | None, str | None]:
    """Validate ``--index``: H-RAM slot 0-127, or a refusal.

    Pure -- no I/O, no device. H-CARD (128-255) is refused, as is anything
    outside 0-255, so a non-H-RAM slot never reaches the wire.
    """
    if isinstance(value, bool):
        return None, "index: not a number; refusing"
    try:
        index = int(value)
    except (TypeError, ValueError):
        return None, "index: not a number; refusing"
    if not 0 <= index <= 127:
        return None, (
            f"index: an H-RAM slot is 0-127; {value} is outside H-RAM "
            f"(H-CARD is 128-255 and is refused)"
        )
    return index, None


def plan(index: Any, replacement: Any) -> Plan:
    """Validate the slot and the replacement body; pure, no device."""
    index_value, why = slot_index(index)
    if index_value is None:
        raise ValueError(why or "index: refusing")
    words = list(replacement)
    if len(words) != HYPERPRESET_WORDS:
        raise ValueError(
            f"replacement body is {len(words)} words, not "
            f"{HYPERPRESET_WORDS}; refusing"
        )
    for word in words:
        if not isinstance(word, int) or isinstance(word, bool):
            raise ValueError(f"replacement word {word!r} is not an integer")
        if not -0x2000 <= word <= 0x3FFF:
            raise ValueError(
                f"replacement word {word} is outside the fourteen-bit "
                f"range -8192 to 16383; refusing"
            )
    return Plan(index=index_value, replacement=list(words))


def load_replacement(path: str) -> list[int]:
    """Read ``path`` as the replacement body: exactly 237 fourteen-bit words.

    Refuses an unreadable file, bytes that are not seven-bit clean, and a
    width that is not exactly HYPERPRESET_WORDS.
    """
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise SystemExit(
            f"error: cannot read replacement {path!r}: {exc}"
        ) from exc
    try:
        words = emu_messages.from_words(data)
    except emu_messages.ProtocolError as exc:
        raise SystemExit(f"error: malformed replacement body: {exc}") from exc
    if len(words) != HYPERPRESET_WORDS:
        raise SystemExit(
            f"error: replacement body is {len(words)} words, not "
            f"{HYPERPRESET_WORDS}; refusing"
        )
    return words


def _bench_backup_path(index: int) -> str:
    """A fresh, never-overwritten backup path under the backup tree."""
    root = os.path.join(emu_backup.default_dir(), "safety")
    os.makedirs(root, exist_ok=True)
    directory = tempfile.mkdtemp(prefix="pre-hyperpreset-bench-", dir=root)
    number = index - emu_banks.region("H-RAM").first
    return os.path.abspath(os.path.join(directory, f"H-RAM-{number:03d}.json"))


def _coerce_cell(value: Any) -> str:
    if value is None:
        return "?"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _coerce_agreed(value: Any) -> str:
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("yes", "true", "ok", "agreed", "match", "matches"):
            return "yes"
        if low in ("no", "false", "differs", "mismatch", "nope"):
            return "no"
        return value
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return ""
    return "yes" if bool(value) else "no"


def _row_from(item: Any) -> list[str]:
    if isinstance(item, (tuple, list)) and len(item) >= 5:
        step, parameter, written, read_back, agreed = item[:5]
    elif isinstance(item, dict):
        step = item.get("step", "")
        parameter = item.get("parameter", "")
        written = item.get("written", None)
        read_back = item.get("read_back", None)
        agreed = item.get("agreed", None)
    else:
        return [str(item), "", "", "", ""]
    return [
        _coerce_cell(step),
        _coerce_cell(parameter),
        _coerce_cell(written),
        _coerce_cell(read_back),
        _coerce_agreed(agreed),
    ]


def format_results(results: Sequence[Any]) -> str:
    """Compact results table. Pure, no I/O."""
    rows = [_row_from(item) for item in results]
    return render.table(
        ["step", "parameter", "value written", "read-back", "agreed?"], rows
    )


def count_agreeing_words(sent: Sequence[int], stored: Sequence[int]) -> int:
    """How many words agree, position by position. Pure."""
    return sum(1 for a, b in zip(sent, stored, strict=False) if a == b)


def exit_code(agreed_write: bool, agreed_restore: bool) -> int:
    """The bench's verdict: 0 when both read-backs agreed."""
    if not (agreed_write and agreed_restore):
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912, PLR0915
    parser = vcli.make_parser(
        "bench-hyperpreset-write",
        "Prove an H-RAM hyperpreset write on a real Morpheus, then put it "
        "back. Read-back verified: needs no operator. REQUIRES --yes and a "
        "TTY; never runs under --demo.",
        distribution="emorphed",
        version="0.1.0",
    )
    vcli.add_common_arguments(
        parser,
        port=True,
        scan=True,
        recv_port=True,
        channel=True,
        device_id=True,
        config=True,
        demo=True,
        yes=True,
    )
    parser.add_argument(
        "--index",
        required=True,
        metavar="N",
        help="H-RAM slot to test (0-127; H-CARD 128-255 is refused)",
    )
    parser.add_argument(
        "--replacement",
        required=True,
        metavar="PATH",
        help="file holding the 237-word replacement hyperpreset body",
    )

    args = parser.parse_args(argv)

    if not getattr(args, "yes", False):
        raise SystemExit(
            "error: --yes is required: this tool replaces a stored "
            "hyperpreset and cannot restore what it overwrote"
        )

    if not sys.stdin.isatty():
        raise SystemExit(
            "error: this tool erases what is at the slot and needs an "
            "interactive TTY"
        )

    vcli.validate_common(args)

    device_id = args.device_id if args.device_id is not None else 0
    if not 0 <= device_id <= 15:
        raise SystemExit("error: --device-id is 0-15 on a Morpheus")

    index, refusal = slot_index(args.index)
    if index is None:
        raise SystemExit(f"error: {refusal}")

    if getattr(args, "demo", False):
        raise SystemExit(
            "error: --demo opens no ports; this tool needs the real unit"
        )

    explicit_port = getattr(args, "port", None)
    explicit_recv_port = getattr(args, "recv_port", None)
    if explicit_recv_port and not explicit_port:
        raise SystemExit(
            "error: --recv-port needs --port: an input port on its own "
            "does not say where to write"
        )
    if explicit_port and getattr(args, "scan", False):
        raise SystemExit(
            "error: --scan cannot be combined with --port: --scan sweeps "
            "for a unit, --port names one exact connection"
        )

    replacement = load_replacement(args.replacement)

    print(
        "This tool replaces a stored H-RAM hyperpreset, reads all 237 words "
        "back, then restores the original and reads it back. The backup is "
        "of what the unit reports."
    )

    if explicit_port:
        # An explicit port is opened exactly as named, with no fallback to
        # the remembered port or a sweep: a wrong name is refused by
        # open(), never quietly rerouted to another unit.
        bridge = emu_bridge.MorpheusBridge.open(
            explicit_port,
            recv_port=explicit_recv_port,
            device_id=device_id,
            channel=0,
        )
    else:
        bridge = emu_bridge.MorpheusBridge.connect(
            config_path=(
                getattr(args, "config", None) or emu_config.DEFAULT_PATH
            ),
            scan=bool(getattr(args, "scan", False)),
            channel=0,
            device_id=device_id,
        )

    agreed_write = agreed_restore = False
    step_rows: list[tuple[str, str, Any, Any, str]] = []
    backup_path = ""
    words: list[int] | None = None
    read_back: list[int] | None = None
    read_back_again: list[int] | None = None
    replacement_attempted = False
    restore_attempted = False
    try:
        print(f"port         {bridge.description}")
        print(f"device ID    {bridge.device_id}")
        print(f"hyperpreset  {index} (H-RAM)")

        # (1) read the original 237 words. If the unit stays silent, nothing
        # has been written and nothing will be.
        try:
            words = bridge.read_hyperpreset(index)
        except KeyboardInterrupt:
            print("(1) read interrupted; nothing was written")
            raise
        except Exception as exc:
            print(f"(1) read FAILED: {exc}; nothing was written")
            return 1
        if words is None:
            print("(1) read returned no words; nothing was written")
            return 1
        if list(replacement) == list(words):
            print(
                f"(1) the replacement is identical to what H-RAM "
                f"{index:03d} already holds; a write would prove "
                "nothing; nothing was written"
            )
            return 1
        print(f"(1) read hyperpreset: {len(words)} words")
        name = emu_messages.decode_name(
            words[: emu_messages.NAME_CHARS]
        ).rstrip()
        print(f"    name: {name!r}")

        # (2) back the original up as a region-addressed H-RAM device
        # envelope. A failed backup refuses the run before any replacement
        # is attempted: without the rescued words there is nothing safe
        # to restore to.
        try:
            if len(words) != HYPERPRESET_WORDS:
                raise ValueError(
                    f"original is {len(words)} words, not {HYPERPRESET_WORDS}"
                )
            backup_path = _bench_backup_path(index)
            record = emu_backup.save_device(
                (
                    emu_backup.DeviceBackupItem(
                        region="H-RAM",
                        number=index - emu_banks.region("H-RAM").first,
                        kind=emu_banks.Kind.HYPERPRESET,
                        body=emu_messages.to_words(words),
                    ),
                ),
                device_id=bridge.device_id,
                path=backup_path,
                source="emorphed (hyperpreset write bench)",
            )
            backup_error = getattr(record, "error", "")
            if backup_error:
                raise ValueError(str(backup_error))
            # A persisted file must restore to exactly the original.
            if os.path.isfile(backup_path):
                restored = emu_backup.device_restore_plan(backup_path)
                number = index - emu_banks.region("H-RAM").first
                if (
                    len(restored) != 1
                    or restored[0].region != "H-RAM"
                    or restored[0].number != number
                    or restored[0].kind != emu_banks.Kind.HYPERPRESET
                    or restored[0].words != tuple(words)
                ):
                    raise ValueError(
                        "the persisted backup does not hold the "
                        f"original H-RAM {index:03d} record"
                    )
        except KeyboardInterrupt:
            print("(2) backup interrupted; nothing was written")
            raise
        except Exception as exc:
            print(f"(2) backup FAILED: {exc}; nothing was written")
            return 1
        print(f"(2) saved backup: {backup_path}")

        # (3) write the replacement, read all 237 words back; (4) restore
        # the original in cleanup. ``replacement_attempted`` is marked
        # BEFORE the send -- a send may transmit some or all of its words
        # and then raise -- so the finally below restores whenever (3) was
        # entered, whether it succeeded, raised an Exception, or was
        # interrupted (KeyboardInterrupt is not an Exception, so only a
        # finally reaches the restore on that path). The bridge stays open
        # until the restore and its read-back finish: the outer finally
        # closes it afterwards, on every path. An interrupt is re-raised
        # after cleanup, so no PASS verdict can mask it.
        try:
            try:
                replacement_attempted = True
                bridge.send_hyperpreset(index, replacement)
                read_back = bridge.read_hyperpreset(index)
            except KeyboardInterrupt:
                print(
                    "(3) interrupted during the replacement write or its "
                    f"read-back; restoring the original at H-RAM "
                    f"{index:03d}; the backup at {backup_path or '<none>'} "
                    "holds the original"
                )
                raise
            except Exception as exc:
                print(
                    f"(3) write FAILED: {exc}; the slot may still hold the "
                    f"replacement"
                )
            agreed_write = read_back is not None and read_back == replacement
            step_rows.append(
                (
                    STEP_WRITE,
                    f"H-RAM {index:03d}",
                    replacement,
                    read_back,
                    "yes" if agreed_write else "no",
                )
            )
        finally:
            if (
                replacement_attempted
                and not restore_attempted
                and words is not None
            ):
                restore_attempted = True
                try:
                    bridge.send_hyperpreset(index, words)
                    read_back_again = bridge.read_hyperpreset(index)
                except KeyboardInterrupt:
                    print(
                        "(4) restore interrupted; uncertainty: the slot "
                        "may not be back to the original; the backup at "
                        f"{backup_path or '<none>'} holds the original"
                    )
                    raise
                except Exception as exc:
                    print(
                        f"(4) restore FAILED: {exc}; uncertainty: the "
                        "slot may not be back to the original; the backup "
                        f"at {backup_path or '<none>'} holds the original"
                    )
                agreed_restore = (
                    read_back_again is not None and read_back_again == words
                )
                if agreed_restore:
                    print("(4) restore: the original read back and agreed")
                elif read_back_again is not None:
                    print(
                        "(4) restore FAILED: the original did not read "
                        "back agreeing; uncertainty: the slot may not be "
                        "back to the original; the backup at "
                        f"{backup_path or '<none>'} holds the original"
                    )
                step_rows.append(
                    (
                        STEP_RESTORE,
                        f"H-RAM {index:03d}",
                        words,
                        read_back_again,
                        "yes" if agreed_restore else "no",
                    )
                )

        print()
        print("(5) results")
        print(format_results(step_rows))
    finally:
        bridge.close()

    code = exit_code(agreed_write, agreed_restore)
    if code != 0:
        problems: list[str] = []
        if not agreed_write:
            problems.append(
                "the replacement did not read back ("
                f"{count_agreeing_words(replacement, read_back or [])}/"
                f"{HYPERPRESET_WORDS} words agree)"
            )
        if not agreed_restore:
            problems.append(
                "the original did not read back ("
                f"{count_agreeing_words(words or [], read_back_again or [])}/"
                f"{HYPERPRESET_WORDS} words agree)"
            )
        detail = "; ".join(problems)
        print(
            f"VERDICT: FAIL -- {detail}. The unit did not take a write, or "
            f"did not restore; the backup at {backup_path or '<none>'} holds "
            f"the original."
        )
        return 1
    print(
        "VERDICT: PASS -- written and restored, both read back and agreed; "
        f"backup: {backup_path or '<none>'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
