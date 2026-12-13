#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# This file is at tools/bench_preview.py.
#
# It writes the PRESET EDIT BUFFER, not a stored slot: it loads one library
# record's words into the live parameters (8192-8469, manual p.229/p.250),
# reads them back, and puts the words it found back. Nothing is stored.
# Human-attended only: it REQUIRES --yes, and no agent runs it.

"""Prove a library preset preview in the live edit buffer, then put it back.

This is a bench tool, not part of emorphed. It opens the Morpheus the way
``morphcli`` does, snapshots the preset edit buffer, loads one record read
from a file the user supplies, reads every word back, optionally auditions
it, then restores the snapshot and reads that back too.

What it proves is one thing only: that the unit took the words the library
would send, and that the words it held before are once again in place. The
unit's own Parameter Request read-back is the **only** evidence accepted --
Parameter Data carries no acknowledgement (manual p.234). A load or a
restore whose read-back disagrees fails the run, and the exit code is the
verdict.

It **stores nothing**: no Preset Data, no midimap, no backup file. The
buffer it edits is the live preset parameter block (8192-8469, manual
p.250; Preset Data's base is p.229) -- the buffer a front-panel edit also
lands in, not a stored slot. The restore puts back the words the unit
reported when the bench started, so the edit buffer is left as it was
found (subject, as always, to the read-back agreeing).

It is human-attended: ``--yes`` is required before a port is opened, and
no agent runs it. The file's records are read and planned before anything
is opened, so a bad file or an out-of-range ``--index`` costs a message
rather than a write.

The wall-clock durations of the load and the restore are printed because
this bench is also the measurement for TODO item 12, question B5: what one
parameter round trip costs on the wire.

Usage::

    python3 tools/bench_preview.py --yes some-bank.syx
    python3 tools/bench_preview.py --yes --index 3 --play some-bank.syx
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emu import bridge as emu_bridge
from emu import config as emu_config
from emu import importer as emu_importer
from emu import params as emu_params
from emu import preview as emu_preview
from vinsynlib import cli as vcli
from vinsynlib.config import MAX_MIDI_CHANNEL

#: The only region this bench sources a record from: the presets a unit can
#: hold in RAM. ROM and card records are read-only here by scope, not by a
#: write check -- the edit buffer is the target either way.
PREVIEW_REGION = "P-RAM"

DEFAULT_INDEX = 0

#: Compare Mode's "On" value. The manual gives the master parameter the
#: range 0-1 (p.250), and the library preview reads it as ``== 1``.
COMPARE_ON = 1

#: How many mismatched offsets to print before summarising the rest.
OFFSET_LIMIT = 16


def _offsets(mismatches: tuple[int, ...]) -> str:
    """Name the mismatched offsets, with a count for the tail. Pure."""
    shown = ", ".join(str(offset) for offset in mismatches[:OFFSET_LIMIT])
    if len(mismatches) > OFFSET_LIMIT:
        shown += f" (+{len(mismatches) - OFFSET_LIMIT} more)"
    return shown


def _agreement(result: emu_preview.LoadResult) -> int:
    """How many attempted words read back equal. Pure."""
    return result.written - len(result.mismatches)


def _agreed(result: emu_preview.LoadResult, total: int) -> bool:
    """Every planned word was attempted and every attempt agreed. Pure."""
    return (
        not result.cancelled
        and result.written == total
        and not result.mismatches
    )


def _rate(seconds: float, count: int) -> str:
    """Wall time and the per-parameter cost it implies. Pure arithmetic."""
    if not count:
        return f"{seconds:.3f}s, no parameters attempted"
    return f"{seconds:.3f}s, {seconds / count * 1000:.1f} ms/parameter"


def _choose_record(
    source: emu_importer.ImportSource, index: int
) -> emu_importer.ImportedRecord:
    """Pick the nth P-RAM record, or refuse before any port is opened."""
    presets = [
        record
        for record in source.records
        if record.slot.region.id == PREVIEW_REGION
    ]
    if not presets:
        raise SystemExit(
            f"error: {source.path} holds no {PREVIEW_REGION} preset record; "
            f"this bench previews presets only"
        )
    if not 0 <= index < len(presets):
        raise SystemExit(
            f"error: --index must be 0-{len(presets) - 1}; "
            f"{source.path} holds {len(presets)} {PREVIEW_REGION} record(s)"
        )
    return presets[index]


def _read_compare(device: emu_bridge.MorpheusBridge) -> int | None:
    """Read Compare Mode, an advisory master parameter, not a record word.

    A read the bridge refuses changes no evidence, so it is reported and
    the run continues; the load and the restore are what the bench proves.
    """
    try:
        return device.read_parameter(emu_params.COMPARE_MODE)
    except Exception as exc:
        print(f"(2) Compare Mode: not readable ({exc}); continuing")
        return None


def _report(
    step: str,
    verb: str,
    result: emu_preview.LoadResult,
    total: int,
    seconds: float,
) -> bool:
    """Print one read-back's agreement count and whether it agreed."""
    print(
        f"({step}) {verb}: {_agreement(result)}/{result.written} words "
        f"agree; {_rate(seconds, result.written)}"
    )
    if result.mismatches:
        print(f"    mismatched offsets: {_offsets(result.mismatches)}")
    return _agreed(result, total)


def _parser() -> argparse.ArgumentParser:
    parser = vcli.make_parser(
        "bench-preview",
        "Load one library preset into the live edit buffer, prove it by "
        "read-back, then restore the edit buffer. Stores nothing. REQUIRES "
        "--yes; human-attended.",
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
        demo=False,
        yes=True,
    )
    parser.add_argument(
        "file",
        metavar="FILE",
        help="a .syx/.sqs holding preset records; one P-RAM record is "
        "loaded into the edit buffer",
    )
    parser.add_argument(
        "--index",
        type=int,
        default=DEFAULT_INDEX,
        metavar="N",
        help="which P-RAM record in FILE to load, counting from 0 "
        "(default %(default)s)",
    )
    parser.add_argument(
        "--play",
        action="store_true",
        help="audition the preset after a verified load; it plays sound "
        "and stores nothing",
    )
    return parser


def _connect(args: argparse.Namespace) -> emu_bridge.MorpheusBridge:
    """Open the unit: an explicit ``--port`` wins, else the remembered one."""
    config_path = getattr(args, "config", None) or emu_config.DEFAULT_PATH
    channel = vcli.channel_of(
        args, default=emu_config.load_channel(config_path)
    )
    if channel is None or not 0 <= channel <= MAX_MIDI_CHANNEL:
        channel = 0
    # The wire device ID: given, else remembered, else 0 -- the same order
    # emorphed itself uses. A unit on another ID ignores every request.
    device_id = (
        args.device_id
        if args.device_id is not None
        else (emu_config.load_device_id(config_path) or 0)
    )
    port = getattr(args, "port", None)
    if port:
        # --port names the output port; --recv-port (or the remembered input)
        # is where replies come back. Ignoring the pair would write to
        # whichever unit remembered discovery found instead.
        return emu_bridge.MorpheusBridge.open(
            port,
            recv_port=(
                getattr(args, "recv_port", None)
                or emu_config.load_last_recv_port(config_path)
            ),
            device_id=device_id,
            channel=channel,
        )
    return emu_bridge.MorpheusBridge.connect(
        config_path=config_path,
        scan=bool(getattr(args, "scan", False)),
        channel=channel,
        device_id=device_id,
    )


def _run(
    device: emu_bridge.MorpheusBridge,
    record: emu_importer.ImportedRecord,
    load_plan: emu_preview.PreviewPlan,
    *,
    play: bool,
) -> tuple[bool, bool]:
    """Steps (1)-(6). Returns whether the load and the restore agreed."""
    kind = load_plan.kind
    if getattr(device, "swept", False):
        print(f"sweep: ports swept in {device.probe_seconds:.2f}s")
    print(
        f"(1) connected: port={device.description!r} "
        f"device ID={device.device_id} channel={device.channel + 1}"
    )
    print(
        f"    record: {record.slot.region.id} {record.slot.number} "
        f"({load_plan.count} words)"
    )

    # (2) Compare Mode, a master parameter, not a record word. A read
    # that the bridge refuses is advisory here: it changes no evidence.
    compare = _read_compare(device)
    if compare is not None:
        print(
            f"(2) Compare Mode: {compare!r} "
            f"(parameter {emu_params.COMPARE_MODE})"
        )
    if compare == COMPARE_ON:
        print(
            "    WARNING: Compare Mode is On: SysEx edits may not be heard "
            "outside the Preset menu"
        )

    # (3) snapshot the whole live buffer before the first write. A partial
    # snapshot is refused rather than written over: there would be no
    # inverse for the words it did not read.
    started = time.perf_counter()
    original = emu_preview.snapshot(device, kind)
    snapshot_seconds = time.perf_counter() - started
    print(
        f"(3) snapshot: {len(original.words)} words read in "
        f"{snapshot_seconds:.3f}s"
    )

    # (4)-(5) load, read back, and audition only a load the unit agreed to;
    # (6) always put the snapshot back -- after a failed load, a failed
    # audition, or an interrupt -- and read every word back again.
    agreed_load = False
    agreed_restore = False
    try:
        agreed_load = _load_and_play(device, load_plan, play=play)
    finally:
        agreed_restore = _restore(device, original)
    return agreed_load, agreed_restore


def _load_and_play(
    device: emu_bridge.MorpheusBridge,
    load_plan: emu_preview.PreviewPlan,
    *,
    play: bool,
) -> bool:
    """Steps (4)-(5): load, read back, audition a verified load."""
    started = time.perf_counter()
    try:
        loaded = emu_preview.load(device, load_plan)
    except Exception as exc:
        print(f"(4) load failed: {exc}")
        return False
    load_seconds = time.perf_counter() - started
    agreed = _report("4", "load", loaded, load_plan.count, load_seconds)
    if not play:
        print("(5) not played (--play not given)")
    elif not agreed:
        print("(5) not played: the load did not read back agreeing")
    else:
        try:
            device.audition()
        except Exception as exc:
            print(f"(5) audition failed: {exc}")
        else:
            print("(5) played the audition phrase")
    return agreed


def _restore(
    device: emu_bridge.MorpheusBridge, original: emu_preview.Snapshot
) -> bool:
    """Step (6): put the snapshot back and read every word back again."""
    started = time.perf_counter()
    try:
        restored = emu_preview.restore(device, original)
    except Exception as exc:
        print(f"(6) restore failed: {exc}")
        return False
    restore_seconds = time.perf_counter() - started
    return _report(
        "6", "restore", restored, len(original.words), restore_seconds
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    vcli.validate_common(args)

    if not getattr(args, "yes", False):
        raise SystemExit(
            "error: --yes is required: this tool writes the preset edit "
            "buffer (it restores it afterwards, but a restored buffer is "
            "still a buffer that was written)"
        )
    # --demo is not on this parser (demo=False): opening no port leaves
    # nothing to prove. The guard stays so a caller that adds the flag back
    # cannot quietly run against the demo device.
    if getattr(args, "demo", False):
        raise SystemExit(
            "error: --demo opens no ports; this tool needs the real unit"
        )

    # Read and plan the whole record before a port is opened.
    try:
        source = emu_importer.read_import(args.file)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: {exc}") from exc

    record = _choose_record(source, int(args.index))
    try:
        load_plan = emu_preview.plan(record.body, record.slot.kind)
    except emu_preview.PreviewError as exc:
        raise SystemExit(f"error: {exc}; nothing was written") from exc

    device = _connect(args)
    agreed_load = False
    agreed_restore = False
    try:
        agreed_load, agreed_restore = _run(
            device, record, load_plan, play=bool(args.play)
        )
    except emu_preview.PreviewError as exc:
        print(f"refused: {exc}")
    finally:
        device.close()

    # (7) the verdict, and the exit code is the verdict.
    if agreed_load and agreed_restore:
        print(
            "(7) verdict: PASS -- the load and the restore both read back "
            "agreeing; nothing was stored"
        )
        return 0
    print(
        "(7) verdict: FAIL -- the unit's read-back did not agree; the edit "
        "buffer may not hold what was sent, or may not have been restored"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
