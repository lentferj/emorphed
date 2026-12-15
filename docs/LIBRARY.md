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

The library itself never writes a hyperpreset: `i` refuses a hyperpreset
row and `db-send` plans preset bodies only (see "Hyperpresets: restore
only, never from the library"). The one hyperpreset write in this build
lives in the **main browser** -- `s` on a device backup envelope -- and is
synthetic and unverified until a bench runs it.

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

`db-send` writes preset bodies from the library back to the unit's **RAM
presets**, each row to the slot its provenance names. `db-file-send`
(below) does the same for one file, unchanged. `s` on the main browser
sends one file to RAM presets too, but a file whose presets are not all
P-RAM goes by source region through the load mapping (below). All are
fenced the way the midimap store is:

- **The plan is whole-selection.** Every row must be a preset body; a row
  whose provenance is ROM or the card is refused, two rows aimed at one slot
  are refused, and an overrun past the last RAM slot is refused -- all before
  anything is read.
- **`db-send` targets the rows' own slots.** A row with provenance `P-RAM`
  slot N goes to preset N (an `.sqs` label such as `FORM 1 / P-RAM` is read
  the same way). A row with no usable slot gets the next free RAM slot in
  selection order; nothing is guessed past slot 127.
- **Two rows for one slot are refused by `db-send`.** A library can hold
  many recordings of the same source slot -- imports from several files and
  captures all keep the slot each record came with. The CLI planner names
  the two rows and sends nothing. In the TUI use the load mapping (`i`,
  below), which assigns destinations explicitly.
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

The CLI `db-send` writes the rows the library holds, one body at a time;
there is no whole-bank restore and no preset export.

The browser's `s` also accepts emorphed's own `.json` backup envelopes
from the backup directory. A **preset** envelope is sent to the P-RAM slot
its header records, through the same per-target read, safety copy,
read-back and `z` undo as any other preset send; a slot outside P-RAM is
refused. A **midimap** envelope is stored to the M-RAM location its header
records: the gate is required, the confirmation names the map and what is
erased, the target is read and safety-copied first, and the store is read
back before it is reported; `z` undoes it. Card midimaps (16-31) are
refused, and a truncated or foreign JSON file is refused before anything
is sent. There is still no CLI `backup restore`.

`N` in the main browser initialises the P-RAM slot under the cursor from the
unit's own default preset, and `ctrl+n` initialises all 128 P-RAM presets.
The default is read from P-ROM 127 (manual p.139 `-defPreset-`, listed at
127 on p.162); its bytes are never embedded here. The gate is required, the
confirmation names the target and the overwrite, every target is read and
safety-copied first, each write is read back, and an agreed write leaves a
`PresetChange` for `z`. Other banks and kinds are refused: only `P-RAM` has
a preset write message in this build. The path is synthetic until a bench
runs it.

`db-file-send FILE` is the same send without the library step: it reads a
`.syx`, `.sqs` or `.mid`, keeps the preset records (naming how many other
records it skipped), and plans each one at the slot the file gave it. A
record whose provenance is ROM or the card is refused; `--slot N` places
the file's presets in RAM from slot N instead, which is how a ROM-sourced
dump is copied onto a RAM slot. Every fence above applies unchanged --
whole-selection plan, safety copy per target, read-back, `--yes` (or
`--dry-run`).

### Sending a file from another region

`s` in the main browser reads one file with the same lossless importer.
When every preset record comes from `P-RAM` and the own-slot plan is
valid, the existing path is used unchanged: a file picker, the whole
plan, a confirmation naming the count and the skipped non-preset
records, then the send progress modal, each record at its own slot
(the app has no `--slot` spelling).

Otherwise -- records from `P-ROM` and/or `P-CARD`, or a mixed file --
`s` opens a **source choice** first: one row per source region,
`"<REGION> — <count> preset(s)"`, in first-appearance order, chosen
from a modal list. The choice itself reads nothing from the unit and
writes nothing. Each source row then shows its provenance as
`"<REGION> <number:03d>"` (for example `P-ROM 000`, `P-CARD 000`) --
the display number within its own region, never a P-RAM destination
and never a program change.

After the choice, the chosen region's preset records are mapped onto
P-RAM with the same load mapping `i` uses (below): P-RAM names first
(one Preset List Request; a failed or shorter-than-128 list opens no
mapping), then the two-pane mapping screen, then only the mapped
target bodies are read, then the arm-then-fire fence (`a`, then `w`),
then `emu.presetsend.execute` -- per-target read, safety copy, write,
read-back, `PresetChange` for `z`. The mapping opens with the whole
source bank already proposed when the region has 128 records or
fewer: record *i* of the group is proposed for P-RAM slot *i*. The
user can unassign (`u`), reassign, or accept. A source region with
more than 128 records opens with nothing assigned and the user must
map a subset; `A` fills the free slots in order and leaves the rest
unassigned. Only assigned rows are written.

The gate is checked before the file picker, before the source choice,
before the target read and again at the fence. `P-ROM` and `P-CARD`
are still never destinations: a record copied from them lands in a
P-RAM slot the user assigned. `morphcli db-file-send` is unchanged --
own-slot placement, refusal of `P-ROM`/`P-CARD` provenance, and
`--slot N` placing the file's presets in P-RAM from N. This whole
path is transcribed and exercised synthetically; the only hardware
evidence for a preset write remains the one-slot send of 2026-12-13
(TODO item 14).

### Loading through the mapping (`i`)

`i` in the library does not write anything itself. It opens a **load
mapping** for the visible preset rows:

1. **Names first, one request.** The P-RAM names are read with one Preset
   List Request -- the instrument's whole list in one silent exchange --
   and the screen shows the 128 destination slots with their current names.
   If that list cannot be read (or is shorter than 128), the mapping does
   not open and nothing is loaded.
2. **Assign.** The source pane lists every visible row with its target and
   state; the destination pane lists P-RAM `000`-`127` with the current
   name. `space` gives the highlighted row the lowest free slot, `enter` in
   the destination pane gives it the highlighted slot, typing a number and
   `enter` sets it directly, `u` unassigns, `A` assigns every unassigned row
   in order, `tab` switches panes and `ctrl+s` accepts. The destination pane
   follows the source cursor to its slot. A row mapped onto a slot whose
   current name looks like a real program reads **overwrite** in bold red;
   an empty or `INIT ...` name reads **write**. The state is name-based
   here; the exact body is checked in step 3. The mapping opens for every
   visible row; only **assigned** rows are written. `A` fills the free
   slots in order and leaves any rows past 128 unassigned, and `ctrl+s`
   accepts once at least one row is assigned and no step is refused.
3. **Read the mapped targets.** On accept, only the assigned destination
   slots are read (silently, in a progress modal). A body identical to the
   source is marked `identical` and skipped; a slot whose current name
   changed since the name list shows the actual name. A failed, cancelled
   or incomplete target read refuses the whole load: nothing is written.
4. **The fence.** If any step remains to write, a second modal names every
   destination slot and the program it will replace, and counts the real
   programs that will be lost. `a` arms, `w` loads; opening or arming sends
   nothing, and any other key disarms. `esc`/`q` cancels.
5. **Write, read back, undo.** The writes go through the same
   :func:`emu.presetsend.execute` path as every other send: each target is
   read and safety-copied first, written, and read back; only agreement is
   reported and leaves a `PresetChange` for `z`/`Z`. The writer also checks
   that the target still holds the name and body the fence showed; a change
   since then refuses the whole send before any write.

The mapping's destination names come from the **name list**, not a 128-preset
dump; the exact bodies are read only for the slots the mapping actually
targets. That is the one place emorphed's protocol is cheaper than a whole-bank
snapshot: names are free, bodies are not.

### Hyperpresets: restore only, never from the library

The library **holds** hyperpreset records -- capture, import, rating,
duplicate detection -- and cannot write them:

- `i` refuses a hyperpreset (or midimap) row outright: `load covers
  presets only; a hyperpreset or midimap row has no P-RAM target`. There is
  no hyperpreset load mapping.
- `db-send` takes preset rows only (`--kind` defaults to `preset`), and a
  hyperpreset row in the selection is refused by the planner; `db-file-send`
  keeps the file's preset records and counts the non-preset records it
  skipped (hyperpresets among them).

The one hyperpreset write in this build is in the **main browser**, not the
library: `s` on a device backup envelope (`B`) restores its hyperpreset
records, and it is fenced like every other write:

- **Bank or slot.** The region chooser restores every record of the chosen
  region, or `i` narrows it to single slots. An `H-RAM` record goes back to
  its own slot; an `H-CARD` record is mapped to the **matching H-RAM slot
  by local number** (`H-CARD 005` → `H-RAM 005`), labelled `→ matching
  H-RAM slots` in the chooser. Selecting both sources together is refused,
  and so is a selection mixing hyperpresets with another stored type. The
  card itself is **never written**; there is no card write path.
- **Warnings and the gate.** The confirmation counts the slots, names the
  file, adds `Card hyperpresets will be restored into matching H-RAM
  slots` for a card source, and states the fence: every target is read and
  safety-copied first, each write is read back, and an agreed one can be
  undone with `z`. The write gate must be armed (`w`); a locked gate
  refuses **before a byte is read or sent**.
- **Read, copy, write, read back.** Every target is read and safety-copied
  before the first write into a fresh, unique per-run directory under
  `backups/safety/` (`pre-hyper-send-<unique>/`), as one per-slot
  `H-RAM-NNN.json` envelope. Each run gets its own directory, so earlier
  safety copies are not overwritten; a failed read or copy stops the run
  with nothing written. Every write is then read back on all 237 words, and
  the sweep stops at the first read-back that does not agree: only agreeing
  writes are reported restored, the rest are counted `not restored`, and
  only agreeing ones leave a `HyperpresetChange`.
  `z` puts one slot back through the same fence; a write that fails, times
  out or disagrees leaves the slot **uncertain**, says so, and keeps its
  undo record for another press.
- **References are not remapped.** The body goes back word for word: a
  record moved from the card keeps the references its body stores, and
  nothing repairs or rewrites them. That matches what "duplicate" means
  above -- a hyperpreset is its literal record, not the content of what it
  references.
- **Synthetic, unverified.** The Hyperpreset Data frame is transcribed,
  not measured, and the flow is exercised synthetically (`--demo` accepts
  the write in memory and opens no port). The one-slot proof tool
  `tools/bench_hyperpreset_write.py` is human-run -- it refuses without
  `--yes` and a TTY -- and has **no recorded run**, so nothing here is a
  hardware result. The open question is the `H-RAM hyperpreset write`
  entry in `TODO.md`.

The full walkthrough, with the exact status sentences, is the README's
"Restoring hyperpresets" subsection under Backups.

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
- **The name is written last.** A record's first twelve words are its name
  (the layout on p.229 starts with it). The load writes the sound words
  (offsets 12-277), reads them back, and -- only when every one agrees --
  writes the name and reads it back. The name on the unit's own display is
  therefore the completion marker a user watching the LCD sees; whether the
  Morpheus repaints that name on a Parameter Data write is unmeasured (TODO
  item 12, B4). A load whose sound read-back disagreed is not renamed.
- **Presets only in this iteration.** Hyperpreset preview (parameters
  8704-8940) and midimap preview (the 2048-2407 scratch map) are refused
  with a sentence. The midimap is a special case: it is not an audible
  object -- loading it reroutes channels -- so it is deferred with the
  hyperpreset rather than previewed.
- **The cost.** One preview is **278 parameter writes**, which get no
  reply, **plus 278 reads**, each a round trip. The reads carry **no
  artificial gap**: the next Parameter Request is sent only after the
  previous answer, so the reply is the pacing. The sound writes go in bursts
  of eight with the old gap between bursts, and the twelve name words are
  one final burst after the sound read-back; both the gap and the burst
  size are guesses pending the bench, and the interface does not present
  them as measurements. A unit that does not answer is found by one timeout: the
  reads start with a single parameter and stop at the first silent batch.
- **The exchange is modal.** `l` opens a progress dialog that owns the
  keyboard -- every key is stopped, so a second `l` or a cursor move cannot
  reach the screen underneath. It names the phase (snapshot, writing,
  reading back, writing the name, reading the name) and the word count;
  `esc`/`q` ask the worker to stop after the word in flight. A locked gate
  still refuses before the dialog opens.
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
- **Compare Mode, and the menu that cannot be read.** Master parameter
  **326** (manual p.250) is read once per session, before the snapshot. When
  it is On, the popup says that SysEx edits are heard only while the Preset
  menu is enabled (manual p.26). The unit reports **no** front-panel menu:
  the command summary (p.227) lists requests for data, configuration,
  names, effects and filters -- nothing that says which screen the display
  is showing. The interface says exactly that rather than claiming to know.
  The read is advisory: a refused read is treated as "off".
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
screen's. `i` opens the **load mapping** for the visible preset rows (above):
assign source rows to P-RAM slots, accept with `ctrl+s`, then arm and fire
the fence with `a`/`w`. The mapping reads the destination names first and
the mapped target bodies second; it writes nothing until the fence.
`l` previews the preset row under the cursor in the edit buffer behind a
progress modal (above), and `p` toggles auto-play so a verified load is
auditioned. The
main browser's `s` sends one file to the RAM presets -- own-slot for
an all-P-RAM file, otherwise by source region through the load
mapping (above) -- with the same confirmation, safety copy and
read-back. `a` (auto-preview) stays refused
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
one body per row, and only to RAM. The library sends no hyperpreset at all
(see above) -- hyperpresets go back only through the browser's
device-envelope restore, which writes H-RAM only, never the card, and is
synthetic until a bench runs it.
