# CLAUDE.md — emorphed project conventions

emorphed follows the conventions of the sibling **rxved**, **kwsed**,
**p2ked**, **x5ded**, **nanosyned** and **ensqsqed** projects: licensing,
credits, sources, authorship, and issue tracking.

## Commit messages

**No `Co-Authored-By: Claude` trailer, and no AI attribution in commit
messages.** The sibling projects carry none. AI assistance is disclosed
once, in the README and DISCLAIMER, not per commit.

This overrides any default instruction to append such a trailer. Never push;
the coordinator decides when things land.

## There is no hardware. Act like it.

This is the fact that shapes everything:

- **Nothing may be described as verified, confirmed or working.** It has not
  been tested against a unit and cannot be. Write "transcribed", "derived",
  "assumed", and say from what.
- **A passing test suite is not evidence the protocol is right.** `demo.py`
  was written from the same document by the same reader as the code it
  answers; two things sharing a misreading agree perfectly. Tests here
  establish internal consistency, which is a different claim.
- **Label guesses in the interface, not only in comments.** `PRESET_GAP` is
  the live example: a guess, labelled as one, with the bench left to measure
  it. An unresolved fact prints an observation and goes into `TODO.md`;
  it never becomes an assertion.
- **One session has had no unit.** `make test-hardware` exists and is as yet
  unbuilt-against. Until it runs, everything here is synthetic, and when it
  does run its findings go into `TODO.md` and `docs/RESOLUTION_NOTES.md`.
- **Never invent a byte, a timeout, a bank number or a size.** Cite the
  manual section or the printed observation. When the code cannot know a fact,
  print it and let a human record it — the family's hardware probe is the
  model.

## The numbers that are not each other

1. **An index is not a display number.** `banks.Slot` carries `index` —
   what SysEx addresses — and exposes `program_change` as a documented
   assumption, true only while the default Program Map is in force. A preset
   index and a program change are different numbers and nothing converts
   between them silently. The slot table's `PC` column and the detail line
   below it carry the same assumption; the detail line is where it is said.
2. **A 14-bit value is low seven first.** `messages.pack14`/`unpack14` are
   the only places this happens. A pair read the wrong way round is a
   plausible number that nothing downstream can reject.
3. **Parameter values are signed.** Read unsigned, `-1` becomes `16383` and
   passes every range check. `messages.signed` is the one place that
   happens.
4. **A device ID is not a MIDI channel.** SysEx device IDs run 0–15 on the
   wire; the manual's control-panel wording is a panel number one higher,
   and emorphed never converts between them for you. `--device-id` takes
   the wire value.
5. **Bank Select is Controller 32 here, Controller 0 held at zero.**
   `Bn 00 00 20 bb Cn pp`. The siblings split on this and emorphed owns
   its own sequence.
6. **A preset index is not a program change** (see 1) and **a catalog key is
   the index**, not the program number. `catalog.make_key(bank_id, number)`
   keys on the instrument's own numbering; a catalog named after an assumed
   program number would enshrine the assumption.
7. **The card's select bank is 3, not 2 -- measured on the unit
   2026-10-16 (TODO item 9).** Dumps address the card as bank 2
   (`request_bank`, `index // 128`, the request-side numbering of manual
   p.226); the Bank Select byte that *selects* comes from the measured
   `BANK_SELECT` table -- RAM presets 0, ROM presets 1, RAM hyperpresets 2,
   card presets 3, card hyperpresets 4 (`emu/banks.py`). The manual carries
   both numberings -- p.228's "0x0400 + the bank number (0-2)" is the SysEx
   *request* side, p.159's "ll = Bank number (00-04)" is Bank Select -- and
   reading request-side 2 off as a Bank Select byte reached the RAM
   hyperpresets instead of the card. `select_messages` never computes a
   bank; it reads the table.
8. **The data messages carry a checksum; the list replies do not (probably).**
   `dumps.read_bytes` strips the checksum only for the three numbered data
   messages. Whether an unnumbered reply carries one is ER-2's bench
   question, recorded in TODO item 1 and `Packet.body`'s docstring. Do not
   strip uniformly on a hunch.

## Two protocol facts that shape the code

1. **Names are free.** `Preset List Request` returns every name of a kind in
   one reply, in the order the instrument shows them. Reading names
   (`r` and the auto-reads) sends no sound, needs no prompt and no
   `--yes`, and the code must not imply otherwise. This is the main thing
   emorphed can do that rxved cannot. **The catalog is a cache**: it paints
   the first frame, then the app re-reads the unit's names in the
   background (all three kinds, silent, one request each) and corrects it --
   the rxved `read_banks_at_startup` shape. Off in tests and the demo.
2. **A request the unit cannot serve is ignored, not refused.** A timeout
   never distinguishes absent from wrong port from wrong device ID from
   SysEx disabled from busy. Never write an error that picks one; list them
   (the device screen does).

## Hardware rules

- **Write boundary (explicit).** emorphed writes midimap parameters, the
  preset edit buffer, RAM presets, and -- synthetically, not verified on
  hardware -- RAM hyperpresets (`H-RAM` only). Nothing else is written.
  - The preset **edit buffer** is loaded by Parameter Data (parameters
    8192-8469, manual pp.229 and 250) for a preview; it is a live buffer,
    never a stored slot.
  - Preset Data is sent only by the library send (`i` / `db-send`) and the
    file send (`morphcli db-file-send`), only to `P-RAM`, and only behind the
    fence below. `P-ROM` and `P-CARD` are marked not writable and are refused
    before anything is read.
  - Hyperpreset Data (`0x45`, 237-word body) has a transcribed send path for
    **`H-RAM` only** (`emu/messages.py` `hyperpreset_data`; `emu/bridge.py`
    `send_hyperpreset`; `emu/hypersend.py` plan/read-safety-copy/write/read-back,
    stopping at the first uncertain write). The frame facts are
    implementation-derived from an Edisyn cross-check and this module's
    existing parser/size tables (`messages.Command.SIZES` / `_NUMBERED`,
    `HYPERPRESET_WORDS`); **no Edisyn code was copied**, and the path is
    **synthetic/unverified** -- it has not been run against a unit and must
    not be described as confirmed or working. `H-CARD` is **source-only**:
    it is marked not writable (`emu/banks.py`) and is refused before a byte
    is sent by the bridge and by the hypersend planner; there is no
    H-CARD/ROM hyperpreset write path.
  - Presets and hyperpresets are otherwise read, selected (presets and
    hyperpresets; midimaps by SysEx menu switch) or backed up.
- **The hardware suite stays read-only.** Its vocabulary is information
  requests, name requests, data reads, and the Bank Select / Program Change
  pair from `select_messages`. `select` and the preview audition are the
  two sound-makers; the hardware suite does neither. The one write
  exception is `TestHardwareStore` (TODO item 6): a human-run bench step
  that stores midimap 0 to itself and puts it back -- no agent runs it.
- **Only one session drives a unit at a time.** Develop and test
  synthetically: `--demo` constructs no bridge and opens no ports.
- **`PRESET_GAP` is a guess** and is labelled as one. Do not quote it as a
  measurement (TODO item 3).

## Writing is fenced (TODO 6)

The one write path is **midimap parameters** (2048-2407). It is fenced, and
each rule below is a rule, not a suggestion:

- **The gate is locked by default.** `w` arms it; `--allow-write` arms only
  the *start* state, not every write. Every write is behind the gate --
  parameter, name, channel preset, the preset send, the whole-map store
  (`s`), the reset (`DEL`), and their undos -- and a locked gate **refuses
  before anything is sent**, the refusal said in the interface and painted
  red (the status
  `refused` class). A locked gate refuses rather than sends, and the refusal
  is said in the interface, not swallowed.
- **Back up before the first write.** The first write reads the whole
  midimap into the backup envelope (`emu/backup.py`, kind/block "midimap");
  a failed backup is announced and **that write is refused** -- parameter
  write and STORE alike go ahead only after a successful backup this
  session.
- **Every write is read back.** A parameter read *is* documented: the unit
  answers a Parameter Request (0x02) with the parameter's live value, so the
  read-back is one small frame, not a whole 730-byte dump. **Only an agreed
  read-back is logged**; a value that did not take is reported and not
  recorded for undo.
- **The store is named and confirmed.** Sending a whole midimap to a
  location is the one destructive step: it erases what is there (manual
  p.36). `s` opens a browser of the midimaps -- RAM 0-15 and card 16-31, by
  name -- and goes **arm-then-fire** from the chosen location: say what is
  erased, wait for a confirmation. It is refused outright without a
  successful backup this session. **`del` in the editor is the same store**
  aimed at the open location, carrying the captured factory default
  (``mm.DEFAULT_WORDS``, the unit's internal map named ``Dry`` -- not
  ``M00``, which is an ordinary user map): back up, confirm, store, read
  back. **`del` in the browser** aims the same reset at the midimap row
  under the cursor.
- **Whole-map writes are undoable.** A store (`s`) or reset (`del`) is one
  `MidimapChange` in the undo timeline; undoing it restores the location's
  previous 360 words and is itself a store -- backed up first and read back --
  with `z` as the confirmation (no second modal). The store itself is still
  unverified on hardware.
- **Scratch versus stored.** A parameter write edits the unit's **scratch**
  midimap: the value it is using right now, live, not permanent. Only a
  **store** makes an edit part of a stored location, and loading a stored map
  into the current location reloads the scratch map from it. Never describe a
  parameter write as saved. **A scratch edit is lost on a power cycle until
  it is stored** -- the editor carries an unstored marker until a store
  lands (manual p.233). The editor's `r` re-reads the **scratch**, not the
  stored dump, because that is where a write lands: the manual's sentence
  (p.232) is "The scratch map is accessed by requesting MASTER settings or
  individual parameter requests," and there is no scratch *dump* message, so a
  re-read is **360 Parameter Requests** -- one per parameter, offsets 0-359.
  Say the cost in the interface; a value that stays silent keeps what is on
  screen rather than becoming a zero.
- **Say it when you are assuming.** The current-midimap index comes from
  `bridge.current_midimap`, which only **selecting** a midimap sets; a midimap
  read (0x46/0x47) does **not** make a map current on the unit. When nothing
  has selected one this session the index is **assumed** (0) and the editor
  must say "assumed" rather than present a guess as the live map.
- **Never invent a parameter name.** The effect types and their parameters are
  transcribed from the manual (FX A: 25 types, FX B: 9). Where the manual does
  not break a type down -- "Ring Modulate" and "No Effect" -- the editor shows
  generic parameters; it does not name one it cannot cite.
- **One session drives the unit.** The write path is human-attended on
  hardware: the bench that proves it (`tools/bench_midimap_write.py`) refuses
  without `--yes` and a TTY, and no agent runs it. Develop and test
  synthetically (`--demo` opens no ports).
- The midimap editor's rows are collapsed to one summary row per channel by
  default; they expand on Enter and collapse again. `c` toggles all channels
  open/closed. Each channel's selected preset appears by name, and `+`/`-` steps
  through presets rolling across bank boundaries. `e` toggles the cursor
  channel's `Ch. Enable` word from the collapsed row (or any row of that
  channel) without expanding it, through the same gate, read-back and undo
  path as any other parameter.

Preset writes are **fenced too**, and only through the library send
(`i` in the library, `morphcli db-send`) or the file send
(`morphcli db-file-send`, a file's presets straight to RAM). `select` and
the preview audition are the two sound-makers; a send writes stored presets
and nothing plays.

## Preset sends are fenced (library send)

**Preset Data replaces a stored preset**, so it gets the same rules the
midimap store does, and the same evidence standard: the unit's own
read-back is the only proof accepted.

- **RAM only.** `emu/banks.py` marks `P-RAM` writable and `P-ROM`/`P-CARD`
  not writable; `bridge.send_preset` refuses any other region before a
  byte is sent, and the planner refuses a selection that contains one.
  Whether the unit would accept a card write is unmeasured (TODO item 10).
- **Plan the whole selection first.** For `db-send`, a non-preset row, an
  unwritable row, two rows aimed at one slot, or an overrun past slot 127
  refuses the selection before any read or write. Nothing is half-sent.
  The TUI's `i` is the explicit mapping below instead of own-slot
  placement.
- **Read and safety-copy every target before the first write.** The words
  each slot holds are read and saved into
  `backups/safety/pre-library-send-*`; a failed read or a failed copy
  refuses the send with nothing written.
- **Every write is read back.** Only an agreeing read-back is reported as
  sent and logged as a `PresetChange` for `z`/`Z`; a disagreement is a
  failure and is not logged. A bare timeout stops the sweep and names the
  unattempted slots.
- **The gate is locked by default**, as for every write; `db-send` also
  refuses a live run without `--yes`.
- **The proof is one slot, 2026-12-13.** RAM 0 (then the factory default)
  was replaced with a preset body from the user's own file, read back
  equal; the safety copy was then restored and read back equal, leaving
  RAM 0 the factory default again.
- **Nothing is written in `--demo`.** The demo device accepts the write in
  memory so the flow is testable; it opens no port.
- **A backup envelope is restored by `s`.** One of emorphed's own `.json`
  files goes back through the same fence: a preset envelope is a normal
  `presetsend` send to its recorded P-RAM slot; a midimap envelope is read
  and safety-copied, stored with `send_midimap`, and read back before it is
  reported, with `z` undo. Card midimaps (16-31) and a slot outside P-RAM
  are refused, and a foreign or truncated file is refused before any write.
  There is no CLI `backup restore`.
- **Init (`N` / `ctrl+n`) is a send.** It copies the unit's own default
  preset, read from P-ROM 127 (the manual's `-defPreset-` on p.139, listed
  at 127 on p.162), into the cursor's P-RAM slot or all 128 P-RAM slots.
  No default preset bytes are embedded in the repository. The gate, a
  named confirmation, the per-target safety copy, read-back and `z` undo
  all apply; non-P-RAM banks are refused. The path is synthetic until a
  bench runs it (TODO item 14).

There is still no whole-bank restore and no preset *export* command. The
CLI `db-send` writes the rows the library holds, one body at a time.
`morphcli db-file-send` is unchanged -- own-slot placement, refusal of
`P-ROM`/`P-CARD` provenance, `--slot N` placing the file's presets in
P-RAM from N -- under the same fence: the file is read and the whole
selection planned before the confirmation, and every target is still
read, safety-copied and read back. The browser's `s` uses that fence
unchanged when every preset record is P-RAM and the own-slot plan is
valid. Otherwise -- records from `P-ROM` and/or `P-CARD`, or mixed --
`s` names a **source region** first (one modal row per region), then
reuses the library `i` load mapping for that region's records, with
only assigned rows written. The gate is checked before the file
picker, before the source choice, before the target read and again
at the fence; `P-ROM` and `P-CARD` are never destinations.

**The library's `i` is a load mapping.** It writes nothing itself: it reads
the P-RAM names with one Preset List Request (a failed or shorter-than-128
list opens no mapping), then a two-pane screen maps the visible preset rows
onto P-RAM `000`-`127`. The mapping opens for every visible row; only
**assigned** rows are written. `A` fills the free slots in order and leaves
any rows past 128 unassigned, and at least one row must be assigned before
`ctrl+s` accepts. The state column is name-based (`overwrite` for a real
program, `write` for empty/`INIT`, `refused` for a bad body, slot or
duplicate); it is a warning, not the safety decision. On accept, only the
mapped target bodies are read; a failed, cancelled or incomplete read
refuses the whole load, and an identical body is skipped. The fence then
names every destination and the program it replaces, with `a` arm and `w`
fire; opening or arming sends nothing, and a stray key disarms. The write is
the same per-target `presetsend.execute` (safety copy, read-back,
`PresetChange` for `z`). The target also carries the name and body the fence
showed; a change on the unit since then refuses the whole send before any
write. The browser's `s` reuses this mapping when a file's presets are
not all P-RAM, after a source region choice: a region of 128 records
or fewer opens with the whole bank proposed (record *i* for P-RAM
slot *i*, unassignable with `u`), a larger region opens unassigned,
and only assigned rows are written -- through the same fence, gate
checks, safety copy and read-back. Source rows show their provenance
as `"<REGION> <number:03d>"` (for example `P-ROM 000`, `P-CARD 000`):
the display number within its own region, never a P-RAM destination
and never a program change.

## Hyperpreset sends are fenced (H-RAM only, synthetic)

The hyperpreset write path exists in code but is **not verified on
hardware**. It follows the same fence shape as preset sends
(`emu/hypersend.py`, `emu/bridge.py` `send_hyperpreset`, `emu/messages.py`
`hyperpreset_data`):

- **`H-RAM` only.** `H-CARD` is source-only / not writable (`emu/banks.py`) and
  is refused before a byte is sent by the bridge and the planner. There is no
  card/ROM hyperpreset write path.
- **Plan the whole selection first.** A non-hyperpreset row, an unwritable
  region, a duplicate target, or an overrun refuses before a single request is
  sent.
- **Read and safety-copy every target before the first write.** The words each
  slot holds are read and a safety copy is written under the backup tree; a
  failed read or a failed copy refuses the send with nothing written.
- **Every write is read back.** Only an agreeing read-back on all 237 words is
  reported as sent. Unlike the preset sweep, a write that is uncertain
  (error/timeout/disagreement on read-back) stops the sweep: the slot is
  reported `uncertain` and remaining targets `unattempted`, because the slot's
  state is not known.
- **Human-run bench only.** `tools/bench_hyperpreset_write.py` is the one-slot
  proof tool (read, back up, write a replacement, read back, restore, read
  back). It requires `--yes` and a TTY, refuses H-CARD, and is **not run by
  agents**. No run has been recorded; the path remains synthetic/unverified
  until a human records results.

## Previews are fenced (library preview, presets only)

A preview loads one library preset into the unit's **live preset edit
buffer** and puts the buffer back when the library closes. It is
transcribed from the manual and exercised only synthetically; **the bench
that would prove it (`tools/bench_preview.py`) is unrun**, so nothing here
may be called verified or confirmed on hardware.

- **The gate is locked by default.** `w` arms it, and the gate is checked
  in the application and again in the preview adapter. A locked gate
  refuses before a byte is sent.
- **Snapshot and safety copy first.** Before the first preview of a
  session, the whole edit buffer is read and its words are written into
  `backups/safety/pre-library-preview-*`. A failed snapshot or a failed
  safety copy refuses the preview: **nothing was written**.
- **Read-back only.** The load writes the preset's 278 words to parameters
  8192-8469 (manual p.250; base 8192 per p.229) and reads every one back
  through a Parameter Request (frames per p.234). Only an agreeing
  read-back is reported as verified; a mismatch is reported, not hidden.
  Parameter Data carries no acknowledgement, so the read-back is the only
  evidence accepted.
- **The name is written last.** A record's first twelve words are its name
  (p.229's layout starts with it). The load writes the sound words
  (offsets 12-277), reads them back, and only when every one agrees writes
  the name and reads it back. The LCD name is therefore the completion
  marker a user watches. Whether the unit repaints the name on a Parameter
  Data write is unmeasured (TODO item 12, B4); a load whose sound read-back
  disagreed is not renamed at all.
- **The exchange is modal.** `l` opens a progress dialog that stops every
  key, so a second `l` or a cursor move cannot reach the library underneath.
  `esc`/`q` cancel between words; the dialog stays until the worker stops.
  The snapshot refuses on cancel and the load reports its partial prefix,
  both read back where they were written.
- **The restore is on close, and behind the gate.** The session restores
  the snapshot when the library closes. The restore writes 278 parameters,
  so a locked gate refuses it -- the status says the buffer was **not**
  restored. A busy exchange or a failed read-back defers it too. In each
  case the session keeps the pre-preview words, reopening the library
  reuses them, and the **next close** retries. The restore is itself
  written and read back. **Quitting restores too**: `q` on the main screen
  restores the buffer before the application exits, even with the library
  still open, and is behind the same gate. A locked gate, a busy exchange or
  a failed read-back cannot be shown in the interface that is closing, so
  the application prints one line to stderr saying the buffer was **not**
  restored and where the original words are kept (the safety copy).
- **A silent unit is found by one timeout.** The snapshot and the read-back
  read one parameter first, then batches of eight, and stop at the first
  batch with a silent word. Quit cancels a running snapshot or load between
  parameters; it never cancels the restore.
- **Presets only.** The preset range is the only one offered. Hyperpreset
  preview (8704-8940) and midimap preview (the 2048-2407 scratch map) are
  refused with a sentence: the midimap is not an audible object, and
  loading it reroutes channels. Both are deferred past this iteration.
- **No store and no `select`.** The preview writes the edit buffer only.
  It sends no Preset Data, stores nothing, and never selects. What it
  changes is lost on a power cycle like any other edit-buffer change.
- **The audition is a second sound-maker.** `p` (auto-play) auditions a
  verified load: notes `(60, 64, 67, 72)`, velocity 96, a 0.15 s hold and
  a 0.02 s gap -- the phrase tg500ed and rxved use -- with an explicit
  note-off per note and CC 123 (All Notes Off) in a `finally`, the extra
  safety ensqsqed uses. `played` in the verdict says whether it happened;
  a failed audition is a note on a verified load, not a failure.
- **`a` (auto-preview) stays refused.** It would send MIDI on cursor
  movement, against the cursor-silence contract. TODO item 11 is the
  revisit.
- **Compare Mode is advisory, and the menu cannot be read.** Master
  parameter 326 (manual p.250) is read once, **before** the snapshot; when
  On, the popup says SysEx edits are heard only while the Preset menu is
  enabled (manual p.26). The unit has **no** documented command that
  reports which menu its display is showing -- p.227's command summary is
  requests for data, configuration, names, effects and filters -- so the
  interface says that it cannot check, rather than claiming to know. A
  refused read is treated as "off" and changes no evidence.
- **The cost is stated.** One preview is 278 parameter writes, which get no
  reply, plus 278 reads, each a round trip. The reads carry no artificial
  gap: the next request waits for the previous answer, so the reply is the
  pacing. The sound writes go in bursts of eight with `PARAM_GAP` between
  bursts; the twelve name words are one final burst after the sound
  read-back. Both the gap and the burst size are guesses pending the bench
  (TODO item 12, B5).

## E-mu's content is not ours to redistribute

**Never commit preset, instrument, hyperpreset or midimap names** — not in
code, docs, test fixtures, example output, screenshots, or filenames.

- `emu/data/catalog.json` is **gitignored**. `tools/extract_catalog.py`
  regenerates it from the user's own files (a Cakewalk `.ins` or a
  plain-text name list). emorphed works without it.
- **Fixtures and demo data must be invented.** `emorphed/demo.py` generates
  names from a word pool chosen to be obviously not E-mu's, so a screenshot
  taken in demo mode cannot be mistaken for a real unit's contents.
- **Deliberate divergence (rule 4):** the captured factory-default
  midimap's name (``Dry``) is committed in `emu/midimap.py` as
  `DEFAULT_WORDS`, so `DEL` produces the real factory map. This is the
  only place an E-mu midimap name appears in the repository, and it is
  kept because the default must be the unit's own map, not a guess. No
  other captured names are committed.
- In findings, **describe instead of naming.** Preset *numbers* identify a
  slot, not a work.

## Workers do MIDI; the main thread does everything else

Every `@work(thread=True)` method talks to the device and hands off with
`call_from_thread`. Nothing else belongs in one. `BusyGate` (from
`vinsynlib.ui.work`) refuses on the main thread before a worker is spawned.
`tests/test_legend.py`-style AST checks are the guard; a guard that passes
because it found nothing is worse than no guard. Cursor movement never
sends MIDI — `tests/test_conformance` carries the cursor-silence contract.

## Issue tracking — the two-file ledger

- **`TODO.md`** — *what* is open (heading + Status + blocked-on).
- **`docs/RESOLUTION_NOTES.md`** — *how* it was resolved, and where every
  transcribed number came from.

The two stay distinct: a resolution entry outlives the TODO line it closes,
and a TODO line stays open until a human can run the bench on it.

## Tests / running

- `python -m pytest` — all tests synthetic, no hardware needed. The one that
  matters most is cursor silence: moving the cursor must never send MIDI.
- `make test-hardware` needs a real Morpheus (see TODO items 1–4, 9), and
  no agent runs it unless explicitly authorised.
- Regenerate the catalog with `python tools/extract_catalog.py --help` first.