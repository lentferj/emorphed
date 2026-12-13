<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors -->

# The patch library

A computer-side library of Morpheus preset, hyperpreset and midimap
**records**, stored in SQLite through `vinsynlib.syxdb`. It is not a
hardware librarian: it never selects a sound and never restores a whole bank
to a unit. It writes the instrument in two fenced ways only: the send
replaces RAM presets (see "Sending to the unit"), and a preview loads one preset into the
live edit buffer and puts the buffer back when the library closes (see
"Previewing"). What it does store, it can browse, search, annotate,
deduplicate and erase.

"Read-only" elsewhere in this project means **no instrument writes** outside
those two. The library itself is a normal database: importing, capturing,
rating, tagging and cleaning duplicates all write to it.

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

`db-file-send FILE` is the same send without the library step: it reads a
`.syx`, `.sqs` or `.mid`, keeps the preset records (naming how many other
records it skipped), and plans each one at the slot the file gave it. A
record whose provenance is ROM or the card is refused; `--slot N` places
the file's presets in RAM from slot N instead, which is how a ROM-sourced
dump is copied onto a RAM slot. Every fence above applies unchanged --
whole-selection plan, safety copy per target, read-back, `--yes` (or
`--dry-run`).

## Previewing

`l` (preview) loads the preset row under the cursor into the unit's **live
preset edit buffer** and reads every word back. It is a preview, not a
send: nothing is stored, no stored slot changes and no Program Change is
sent.

- **Edit-buffer parameters, not a dump.** The load writes the preset's 278
  words to parameters **8192-8469** (manual p.250; Preset Data's base is
  8192, p.229) with Parameter Data, and reads them back with Parameter
  Requests (frame layouts p.234). Parameter Data carries no
  acknowledgement, so the unit's read-back is the only evidence accepted.
  A preview whose read-back agrees is **verified**; a differing word is a
  **mismatch**, named by offset.
- **Presets only in this iteration.** Hyperpreset preview (parameters
  8704-8940) and midimap preview (the 2048-2407 scratch map) are refused
  with a sentence. The midimap is a special case: it is not an audible
  object -- loading it reroutes channels -- so it is deferred with the
  hyperpreset rather than previewed.
- **The cost.** One preview is **278 parameter writes**, which get no
  reply, **plus 278 reads**, each a round trip. The pacing constant between
  writes is a guess pending the bench; the interface does not present it as
  a measurement. A unit that does not answer is found by one timeout: the
  reads start with a single parameter and stop at the first silent batch.
- **Snapshot and restore.** Before the first preview of a session, the
  whole edit buffer is read and its words are written into
  `backups/safety/pre-library-preview-*`. A failed snapshot or a failed
  safety copy refuses the preview (**nothing was written**). The session
  restores the snapshot when the library closes, and that restore is itself
  read back. The restore is a write, so a locked gate refuses it and the
  status says the buffer was **not** restored. A busy exchange or a failed
  read-back defers it as well: the session keeps the original words,
  reopening the library reuses them, and the next close retries. Quitting
  restores as well, even with the library open: it is the same gated write,
  read back. If it cannot run -- the gate is locked, the unit is busy, or
  the read-back disagrees -- the application prints one line to stderr after
  the screen closes, saying the buffer was **not** restored and naming the
  safety copy that holds the original words.
- **The gate.** `w` must be armed. The application checks the gate and the
  preview adapter checks it again; a locked gate refuses before a byte is
  sent. `p` (auto-play) toggles whether a **verified** load is auditioned.
  The audition plays notes `(60, 64, 67, 72)` at velocity 96, a 0.15 s hold
  and a 0.02 s gap, with an explicit note-off per note and CC 123 (All
  Notes Off) in a `finally`. The verdict's `played` flag says whether it
  happened; a failed audition is a note on a verified load, not a failure.
- **`a` (auto-preview) stays refused.** It would send MIDI on cursor
  movement, which the cursor-silence contract forbids. See TODO item 11.
- **Compare Mode.** Master parameter **326** (manual p.250) is read once;
  when it is On, a verified verdict carries the warning that SysEx edits
  may not be heard outside the Preset menu. The read is advisory: a refused
  read is treated as "off".
- **Unverified on hardware.** The preview is transcribed from the manual and
  exercised by synthetic tests. The bench tool `tools/bench_preview.py`
  (human-run; refuses without `--yes`) takes a snapshot, loads one record,
  reads it back, optionally auditions it, restores the snapshot and prints
  timing. **No agent runs it**, and until it does, nothing here is a
  hardware result (TODO item 12).

## Files that can be imported

- raw native SysEx streams, including concatenated dumps and repeated
  slot numbers -- every occurrence is kept until the duplicate policy runs;
- MidiQuest/SoundQuest `.sqs` containers whose bodies carry extractable
  native frames, through `vinsynlib.sysex`;
- Standard MIDI Files (`.mid`, `.midi`), through `emu/smf.py`. An SMF is
  walked event by event -- never scanned for `F0` ... `F7` -- because a
  SysEx event carries a variable-length size, may be continued by a
  following `F7` event and may sit inside an `F7` escape event. Its SysEx
  is then read by the same splitter a raw stream gets. Notes, meta events
  and running status are stepped over; a truncated track or an unterminated
  SysEx is reported and the frames before it are kept.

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
morphcli db-file-send FILE [--slot N] [--dry-run | --yes]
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
if `--scan` is on the command line. `db-capture` and a live `db-send` or
`db-file-send` are the ones that connect; a `--dry-run` prints the plan and
opens nothing.

Exit status: `0` completed, `1` an operational/partial failure, `2` a usage
mistake refused before MIDI or a library write.

## TUI

`L` opens the library on the region selected in the left pane. `I` imports
through a keyboard file picker, `c` captures, `D` reports/cleans duplicates,
`E` erases a row. Search, ratings, tags, notes and favourites are the shared
screen's. `i` sends the visible rows to the unit's RAM presets behind the
gate, a confirmation, a safety copy and a read-back (above); `l` previews
the preset row under the cursor in the edit buffer (above), and `p` toggles
auto-play so a verified load is auditioned. `a` (auto-preview) stays refused
because it would send MIDI on cursor movement, against the cursor-silence
contract (TODO item 11).

Every import and every capture closes with a **report modal**, not a status
line: the run's counts, then every skipped program by kind, slot, name and
reason ("100% duplicate (sound and FX identical)", "discarded at prompt").
`esc`/`q` closes it. A run that skipped nothing still reports -- the counts
and no list -- so the pop-up is a surface you can rely on rather than one
that appears only when something happened. The report comes from the shared
walk's own ledger through the `report_import_run` hook (vinsynlib 0.6.1), so
the policy engine and the insert chain are not duplicated.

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

Proteus conversion, MidiQuest-native body decoding, bank building,
dependency relocation and preset export. Original input files are
untouched; keep them. A whole-bank restore is not offered: the send writes
one body per row, and only to RAM.
