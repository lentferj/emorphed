<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors -->

# The patch library

A computer-side library of Morpheus preset, hyperpreset and midimap
**records**, stored in SQLite through `vinsynlib.syxdb`. It is not a
hardware librarian: it never sends a record back, never selects a sound and
never restores a unit. What it does store, it can browse, search, annotate,
deduplicate and erase.

"Read-only" elsewhere in this project means **no instrument writes**. The
library itself is a normal database: importing, capturing, rating, tagging
and cleaning duplicates all write to it.

## Where it lives

The default is `sysex-library.db` beside the *default* `favorites.db`, in
the per-platform data directory. `--favorites SOMEWHERE` moves the
favourites file, not the library.

- CLI: `--db PATH` **after** a `db-*` subcommand, because that is where the
  shared `add_cli` defines it.
- TUI: `--db PATH` is an application option, before no subcommand (the TUI
  has none).

A demo run with no explicit `--db` uses an in-memory library, so invented
captures cannot populate the real one. An explicit path is intentional even
in demo, and captured rows keep their device provenance. Likewise, a demo
capture with no explicit `--favorites` copies **no** slot annotations, so
invented demo rows cannot inherit the user's real ratings and tags.

## Kinds and record sizes

| Kind | Whole frame | Stored body | Words |
|---|---:|---:|---:|
| preset | 566 | 556 | 278 |
| hyperpreset | 484 | 474 | 237 |
| midimap | 730 | 720 | 360 |

The stored bytes are the body between the ten-byte numbered-frame header
and the checksum/`F7`. Device, address, product and version are not part of
the stored body. Only native Morpheus frames (`product 0C`, data-format
version `01`, exact width, seven-bit bytes, matching checksum) are stored.
Proteus `04` records, unknown versions and malformed frames are reported and
refused, not converted.

## What "duplicate" means

The shared store computes:

- **full digest**: every stored byte, name included;
- **sound digest**: the same bytes with only the twelve-word name field
  cleared.

The `full` duplicate tier therefore means "same sound and FX as far as this
codec masks"; a rename can still be a `full` duplicate while the full
digests differ. There is **no** FX-only and **no** remap tier in this
implementation: differences in FX fields or in hyperpreset/midimap
references count as different records. Hyperpreset and midimap identity is
the literal record, not the content of what it references.

## Capturing

Capture reads **stored** records only -- the same 0x01/0x45/0x47 dumps a
backup reads. It never reads the midimap scratch map, selects an object,
changes mode or sends a note. It is silent and needs no write gate.

CLI capture requires at least one explicit `--region`; there is no whole-RAM
default. `--slot N` refers to that region's local, zero-based number and
needs exactly one region. Repeat `--region` for more than one.

The TUI captures the region that was selected when the library opened (`L`),
not "the RAM region for the current kind view". Select ROM or card first if
that is what you want. A cancel is checked between requests; the request in
flight may wait for the normal read timeout.

From the manual's timing advice and MIDI's 31 250 baud, a 128-preset reply is
at least 566 × 128 / 3125 ≈ 23 s of bytes before gaps; a sweep is slow by
arithmetic, not by a measurement made here.

## Files that can be imported

- raw native SysEx streams, including concatenated dumps and repeated
  slot numbers -- every occurrence is kept until the duplicate policy runs;
- MidiQuest/SoundQuest `.sqs` containers whose bodies carry extractable
  native frames, through `vinsynlib.sysex`;
- **not** Standard MIDI Files. An SMF carries a variable-length event size
  after `F0` and may split a message across events; raw scanning would
  manufacture records. Export raw SysEx instead.

An unsupported or damaged frame is named in the report with its location.
Valid records in a partly damaged file may still be imported; the CLI
reports every issue, or a bounded list with the exact remaining count.

## Commands

```
morphcli db-import FILE... [--kind KIND] [--db PATH] [--dry-run] [policy]
morphcli db-list [--kind KIND] [--order {id,name,rating,added}] [--inactive] [--db PATH] [selection]
morphcli db-fav ID [--db PATH]
morphcli db-rate ID 0-5 [--db PATH]
morphcli db-tag ID TAGS [--db PATH]
morphcli db-note ID TEXT [--db PATH]
morphcli db-dedupe [--kind KIND] [--report | --discard] [--db PATH]
morphcli db-capture --region REGION [--region REGION ...] [--slot N ...] [--db PATH] [policy]
```

Policies are the family's: nothing means ask per duplicate (the CLI
announces the hit and keeps the incoming row), `--no-dupe-check` inserts
without looking, `--discard-full` skips a full duplicate,
`--discard-sound` skips a same-sound duplicate.

`db-list`, annotation commands and report-only `db-dedupe` work on a
read-only SQLite **backup snapshot**. A dry run runs the same policy walk on
that snapshot, including duplicates created earlier in the same run, and
never touches the real file. A missing listing target prints an empty result
and creates nothing.

`db-dedupe --discard` is destructive local work: it merges a duplicate's
annotations into the survivor and deletes the row. It is not the main
browser's undo log, and it never changes the surviving record bytes.

Offline `db-*` commands never create a bridge or enumerate MIDI ports, even
if `--scan` is on the command line. `db-capture` is the one that connects.

Exit status: `0` completed, `1` an operational/partial failure, `2` a usage
mistake refused before MIDI or a library write.

## TUI

`L` opens the library on the region selected in the left pane. `I` imports
through a keyboard file picker, `c` captures, `D` reports/cleans duplicates,
`E` erases a row. Search, ratings, tags, notes and favourites are the shared
screen's. `i` (send), `l` (preview), `a` (auto-preview) and `p` (auto-play)
are refused plainly: this library has no sender and no previewer, and arming
a toggle that does nothing would be a lie.

The capture modal owns the keyboard while it is open: `esc`/`q` ask to stop
after the request in flight, and no key reaches the preset browser
underneath. Every database operation runs on the main thread; the worker
talks only to the device.

## Backing up the library

Quit emorphed (or any other writer) first, or use SQLite's online backup API.
Copying only the main `.db` file of a live WAL database can lose the newest
committed rows. This is a backup of the **computer's** library, not of the
instrument and not an export of original input files.

## What is deliberately not here

Hardware send/restore, audition/preview, `.mid` decoding, Proteus conversion,
MidiQuest-native body decoding, bank building, dependency relocation and
export. Original input files are untouched; keep them.
