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

## Sending to the unit

`db-send`, and `i` in the library, write preset bodies from the library back
to the unit's **RAM presets**. This is the one preset write the build offers,
and it is fenced the way the midimap store is:

- **The plan is whole-selection.** Every row must be a preset body; a row
  whose provenance is ROM or the card is refused, two rows aimed at one slot
  are refused, and an overrun past the last RAM slot is refused -- all before
  anything is read.
- **Targets are the rows' own slots.** A row with provenance `P-RAM` slot N
  goes to preset N (an `.sqs` label such as `FORM 1 / P-RAM` is read the
  same way). A row with no usable slot gets the next free RAM slot in
  selection order; nothing is guessed past slot 127.
- **Every target is read and safety-copied before the first write**, into
  `backups/safety/pre-library-send-<random>/`; a failed read or a failed
  copy refuses the send with nothing written.
- **Every write is read back.** Only a read-back that agrees with what was
  sent is reported as written and leaves an undo record (`z`/`Z` in the app).
  A disagreement is a failure and is not logged; a bare timeout stops the
  sweep and names the unattempted slots.
- `--dry-run` prints the plan and opens nothing; `--yes` confirms a live
  send. In the app the write gate must be armed (`w`).
- **Only `P-RAM` is a target.** `P-ROM` is fixed in the instrument and
  `P-CARD` is marked not writable by `emu/banks.py`; whether a real unit
  accepts a card preset write is unmeasured (TODO item 10).
- **Observed on hardware 2026-12-13:** one body was sent to RAM 0, read back
  equal, the safety copy restored, and the restored words read back equal,
  leaving RAM 0 the factory default it started as.

The send writes the rows the library holds, one body at a time; there is no
whole-bank restore and no preset export.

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
morphcli db-send [--kind KIND] [--source-label REGION] [--db PATH] [selection] [--dry-run | --yes]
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
if `--scan` is on the command line. `db-capture` and a live `db-send` are the
ones that connect; `db-send --dry-run` prints the plan and opens nothing.

Exit status: `0` completed, `1` an operational/partial failure, `2` a usage
mistake refused before MIDI or a library write.

## TUI

`L` opens the library on the region selected in the left pane. `I` imports
through a keyboard file picker, `c` captures, `D` reports/cleans duplicates,
`E` erases a row. Search, ratings, tags, notes and favourites are the shared
screen's. `i` sends the visible rows to the unit's RAM presets behind the
gate, a confirmation, a safety copy and a read-back (above); `l` (preview),
`a` (auto-preview) and `p` (auto-play) are refused plainly: this build has no
previewer or audition path, and arming a toggle that does nothing would be a
lie.

The capture modal owns the keyboard while it is open: `esc`/`q` ask to stop
after the request in flight, and no key reaches the preset browser
underneath. The send modal does the same for its writes. Every database
operation runs on the main thread; the worker talks only to the device.

## Backing up the library

Quit emorphed (or any other writer) first, or use SQLite's online backup API.
Copying only the main `.db` file of a live WAL database can lose the newest
committed rows. This is a backup of the **computer's** library, not of the
instrument and not an export of original input files.

## What is deliberately not here

Audition/preview, `.mid` decoding, Proteus conversion, MidiQuest-native body
decoding, bank building, dependency relocation and preset export. Original
input files are untouched; keep them. A whole-bank restore is not offered:
the send writes one body per row, and only to RAM.
