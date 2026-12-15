<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors -->

# emorphed

A terminal browser for the **E-mu Morpheus** — its presets, hyperpresets
and midimaps, and the Z-plane machine's awkward habit of numbering
everything three different ways.

Sibling to [rxved](../rxved), [kwsed](../kwsed), [p2ked](../p2ked),
[x5ded](../x5ded), [nanosyned](../nanosyned) and
[ensqsqed](../ensqsqed), and it follows their conventions.

## Support this project

emorphed is free software and always will be. Nothing is behind a paywall, no
feature is withheld, and none of what follows changes that.

But if it has been useful — if it saved you an evening of mapping zones
by hand, or got a library onto a machine that had no way of reading it, or
**best of all, if it has your vintage instrument switched on and in use more often
than it was, and you are having more fun with it** — then please consider
supporting the work.

**Because here is what it has actually cost:**

- **Real machines on a real bench.** Much of what these tools know about these
  formats was measured on hardware rather than read anywhere, because for most
  of it there is nowhere to read it. That needs the machines — the instruments
  themselves — and it puts hours of wear on hardware that has been locked up and
  recovered more than once in the course of it. Some of these instruments were
  bought specifically to add and verify a format; the others were already here,
  because the person doing this is a vintage instrument enthusiast first and the
  projects exist because the instruments were in the room.
- **Dozens — realistically hundreds — of hours of human time.** Format
  reverse-engineering is slow: measure, be wrong, measure again. A single
  parameter law in this README can represent an evening at the bench.
- **AI assistance, which is a paid service**, used heavily throughout and not
  cheap at this volume.

**This is support, not a donation — and the distinction is a legal one, not a
turn of phrase.** The maintainer is based in Germany, where payments like these
are *not* `Spenden` in the tax sense: they count as **taxable income** for the
recipient and are **not tax-deductible** for the giver. So this section is
titled *Support*, deliberately, and no receipt for tax purposes can be issued.
(That is a statement of how it is handled here, not tax advice.)

If the project saved you the work, you can support it through
**[GitHub Sponsors](https://github.com/sponsors/lentferj)** — the *Sponsor*
button at the top of the repository. Payment is handled entirely by GitHub and
Stripe, so bank and tax details are never handed to the person paying.

**Support is not expected, and it is not the only currency.**

- **Bug reports** — ideally with the bank, preset or disk image that produced
  them. A tool's failures are usually specific to one file rather than
  general, and without that file they are very hard to reproduce.
- **Confirmations from hardware that is not on this bench**, which matters more
  here than for a single-machine tool. These tools write for whole *families*
  of instruments, and the bench holds only a subset. Whether a variant accepts
  what we write is genuinely unknown, and several notes say "on this unit" for
  that reason. A "loads fine here too", or a "no, mine refuses it", is worth a
  great deal.
- **Corrections to the reverse-engineering notes.** The wrong turns are
  recorded next to the findings in `docs/RESOLUTION_NOTES.md` — retractions
  included, because a finding that was withdrawn is as useful as one that
  stood. If any of it is wrong in a way that is still costing someone time,
  saying so improves the record.

---

---



## AI assistance & human authorship

emorphed was built by its human author together with AI assistance. The
**ideas, the project vision, and every feature** came from the human author;
AI assisted with **writing the code and analyzing the binary formats**.
Crucially, the **reverse engineering rests on hands-on human work** — all testing
and verification on real hardware, creating the reference images/banks on those
instruments (disk saves, SysEx probes), and aural A/B comparison of presets —
which is what makes the results correct.
Full account in [DISCLAIMER.md](DISCLAIMER.md).

---
## ⚠️ Use at your own risk — back up first

 is provided **as is, with absolutely no warranty and no liability**
for data loss or **hardware damage**. You assume all risk. Full terms:
[DISCLAIMER.md](DISCLAIMER.md).

Before you use this software, **make good, current backups of all your files** —
and of any existing banks on your instrument and storage media. These tools can
write to hardware and storage media; a mistake, a bug, or untested output could
overwrite or corrupt data, or be rejected by hardware. Always test on a spare
unit or emulator **before** connecting irreplaceable equipment.

---

## What makes this one different

**The manual is the specification.** E-mu printed all twenty-six pages of
the MIDI spec as a chapter of the Operation Manual instead of making you
write away for it, which is the opposite of the SQ-R next door.

**One message gets every name.** `Preset List Request` returns all of
them, in the order the instrument shows them. None of the sibling
instruments can do that.

**Data is fourteen bits wide.** Every value is two MIDI bytes, low seven
first, signed two's complement sign-extended to bit 13 — *whatever* the
parameter's documented range. Read a dump a byte at a time and you get
plausible halves of numbers.

**Bank Select is Controller 32**, with Controller 0 held at zero:
`Bn 00 00 20 bb Cn pp`. That is the opposite way round from
[nanosyned](../nanosyned)'s instrument, which ignores 32 entirely. The
bank number is **measured, not arithmetic** (2026-10-16): RAM presets are
bank 0, ROM presets bank 1, RAM hyperpresets bank 2, card presets **bank
3**, and card hyperpresets bank 4. A Program Change therefore does reach a
hyperpreset — this card numbering is why a card preset was once sent one
bank too low. A midimap has no Bank Select bank and no Program Change at
all; it is made current over System Exclusive.

**A preset index is not a program number.** The index is what SysEx
addresses; a Program Map decides what program change reaches it. The code
keeps them apart and says so when it assumes.

## Memory

| region | indices | n | |
|---|---|---|---|
| Presets RAM | 0–127 | 128 | writable |
| Presets ROM | 128–255 | 128 | |
| Presets card | 256–383 | 128 | card only |
| Hyperpresets RAM | 0–127 | 128 | writable |
| Hyperpresets card | 128–255 | 128 | card only |
| Midimaps RAM | 0–15 | 16 | writable |
| Midimaps card | 16–31 | 16 | card only |

## Install

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
```

Needs Python 3.11+, `python-rtmidi` and `textual`, plus **vinsynlib** — the
shared base of this family of terminal instrument tools: the settings cache,
the keymap and legend, the command line and the port listing. It comes from
PyPI with the rest. To develop against a *working copy* of it instead of the
published one, install that alongside — it shadows the published version in
this environment only: `.venv/bin/pip install --no-deps -e ../vinsynlib`.

## Running it

The package installs two console scripts, `emorphed` (the browser) and
`morphcli` (the command line). Called through the checkout's environment as
`.venv/bin/...`, they work without activating anything:

```
.venv/bin/morphcli regions          # the memory map
.venv/bin/morphcli --demo names     # every name, in one exchange
.venv/bin/morphcli read dump.syx    # read a .syx, verify checksums
.venv/bin/morphcli status           # ask the unit who it is
```

Browser:

```
.venv/bin/emorphed                     # the unit remembered in config.toml
.venv/bin/emorphed --demo              # built-in demo device (no MIDI ports)
.venv/bin/emorphed --scan              # probe every port and update config.toml
.venv/bin/emorphed --live-names PATH   # where names read from the unit are kept
.venv/bin/emorphed --allow-write       # arm the write gate at startup
```

`python -m emorphed.cli …` and `python -m emorphed.app …` also work from a
checkout, and so do the bare `emorphed` / `morphcli` names once the
environment is active. `python -m emorphed` does not: the package has no
`__main__`, by the family's convention that the console scripts are the
entry points.

**Two speeds of connect.** Plain `emorphed` asks the port and device ID
remembered in `config.toml` with **one** Version Request — measured at
**0.09 s** (round it to ~0.1 s). `--scan` throws that away and sweeps: every
output port × **16** device IDs, each probe up to **0.4 s**. On the bench
host that is **41 ports**, so a device-7 unit is reached on the eighth ID
pass in **~2.2 min**, and the worst case is `41 × 16 × 0.4 s` ≈ **~4.4 min**.
The sweep is only needed when the port or the device ID has changed. When it
has, don't pay it: `emorphed --port "<port>" --device-id 7` (or
`morphcli … status`) opens that port directly, remembers both, and makes the
next plain run instant. The full cost note is TODO item 1.

`read` checks every dump's checksum, so it can tell you a file is
*damaged* rather than only that it is the wrong length.

## What the browser does

Two panes: regions on the left, that region's slots on the right. Favourites,
tags, notes, search, device info. Morpheus-specific:

![Browser with regions and slots](docs/screenshots/general.png)

- **One message gets every name.** `r` reads all names of the current kind in
  a single exchange — this instrument can do that and its siblings cannot.
  Reading names is **silent**: it plays nothing. Names from the unit show
  in bold; a `*` marks a slot where the unit and the catalog disagree.
- **Three kinds in one browser.** `k` cycles the right pane across preset →
  hyperpreset → midimap views. Names for all three kinds are read the same
  silent way. `enter` selects presets **and hyperpresets** — a Program
  Change reaches a hyperpreset, sent with bank 2 (RAM) or bank 4 (card). A
  midimap is refused with a plain sentence: no Program Change reaches a
  midimap at all, it is made current over System Exclusive.
- **PC / Bank Select on the row.** Each slot row carries `PC`, `LSB` and
  `MSB`: the program number, the measured Bank Select (CC32) value and the
  controller-0 byte the sequence holds at zero. `PC` is only the program
  number under the default Program Map, and the detail line beneath says so.
  A midimap has none of the three and shows blanks — never an invented
  number.

![Hyperpreset kind view](docs/screenshots/kind-hyper.png)

![Midimap kind view](docs/screenshots/kind-midimap.png)

- **Favourites**, with ratings, tags and notes, in SQLite under the per-platform
  data directory. `f` favourites the slot under the cursor, `t`/`n` set tags
  and note, `*` rates it 0–5. `v` cycles all slots → this bank's favourites →
  every favourite; `V` narrows by rating (exactly, or that many and up; stacks
  on top of the view).

![Favourites for this bank](docs/screenshots/favourites-bank.png)

![All favourites](docs/screenshots/favourites-all.png)

![Rating filter screen](docs/screenshots/rating-filter.png)

- **A patch library.** `L` opens a computer-side library of native preset,
  hyperpreset and midimap records in SQLite. `I` imports raw SysEx, `.sqs` or
  `.mid` files through a keyboard picker, `c` silently reads the region that was
  selected when the library opened, `D` reports or cleans duplicate groups,
  and `E` erases a row. Ratings, tags, notes and favourites there are a
  copy made at capture time, not a link to the slot store. `i` opens the
  **load mapping** for the visible preset rows: assign each row to a P-RAM
  slot (`space` next free, `enter` in the destination pane, a typed number,
  `A` all, `ctrl+s` accept), then arm and fire the fence with `a`/`w`. The
  mapping names what each slot currently holds, marks an overwrite of a real
  program, skips bodies that are already identical, and the write is still
  safety-copied and read back per target; `z` undoes. Only assigned rows are
  written — `A` fills the 128 slots and leaves the rest unassigned. `s` in
  the main browser reads a file and sends it to P-RAM: when its presets
  come from ROM or the card it offers a **source region** first and then
  this same load mapping, and only assigned rows are written; CLI
  `db-file-send` keeps own-slot placement. `N` initialises the P-RAM slot
  under the cursor from the unit's own default preset (P-ROM 127), and
  `ctrl+n` does all 128 P-RAM slots: gate, confirmation, safety copy,
  read-back and `z` undo as for a send; non-P-RAM banks are refused. `l`
  previews a preset in the unit's edit buffer and reads it back behind a
  progress dialog (the name is written last, so the LCD marks the load), and
  `p` toggles auto-play to audition a verified load. `a` (auto-preview) stays
  refused: it would send MIDI on cursor movement. See
  [`docs/LIBRARY.md`](docs/LIBRARY.md).
- **Undo.** `z` reverses the last favourites/rating/tags/notes change, `Z` all
  of them, restoring previous values. The undo log is the favourites store's
  log, not a separate buffer. A whole-map write -- a store (`s`) or a reset
  (`del`) -- is one `MidimapChange` record: one `z` restores the location's
  previous 360 words, and the restore is itself a store (backed up and read
  back). A second `z` does nothing. (The store was read back on hardware
  2026-12-13; persistence across a power cycle is still the open step.) A
  hyperpreset restore leaves one `HyperpresetChange` per slot that read
  back agreeing; one `z` puts one slot back through the same read,
  safety-copy, write and read-back fence, and a slot whose write failed
  keeps its record on the log for another press.
- **Editing a midimap.** `m` opens the current midimap's own parameters in a
  modal. The map's 360 words are grouped into its sections -- **Name**,
  **Channel 1** … **Channel 16**, and **Global / Effects** -- the `#`
  column identifies each row (e.g. `ch1` for summary rows), with section,
  the parameter label, the value and the allowed range. The status line shows the row counter, the section and the
  current parameter; `n`/`p` jump to the next/previous section, `h` to the
  Name row, `x` straight to Global / Effects, and `/` filters the visible rows
  by label. `⏎` opens the prompt the row kind deserves: a **named picker** for
  an enumerated parameter (Ch. Bank, Ch. Mix Bus, FX A Type, …), a **labelled
  prompt** `"<label>: <low>-<high> (now <value>)"` pre-filled with the current
  value for a plain range, and one text prompt for the twelve-character
  **Midimap Name** -- a single row here, not twelve. Digits type a number in
  place for a plain range (the label and range show in the status line) and are
  validated on `⏎`; `+`/`-` nudge, and a named value steps through its list.

  Writes are **gated**: the gate is locked by default, `w` arms it (and
  `--allow-write` arms only the *start* state), and a locked gate refuses
  rather than sends (painted red). **Every** write is behind it -- parameter,
  name, channel preset, the preset send, and the whole-map store (`s`) and
  reset (`del`) and their undos -- and the refusal comes **before** anything
  is confirmed or sent. The **first** write backs the whole midimap up first -- a failed
  backup is announced and **that write is refused**: parameter write and
  STORE alike go ahead only after a successful backup this session. Every
  parameter
  write is read back, and only an agreed read-back is logged for `z`/`Z`
  undo. The **name** is written as twelve parameter writes to the same scratch
  map, each read back, and **one `z` restores the whole previous name**.

  `r` re-reads the unit's **scratch** midimap -- the live map a parameter
  write edits, *not* the stored dump. The manual says how (p.232): "The
  scratch map is accessed by requesting MASTER settings or individual
  parameter requests." So a re-read is **360 individual Parameter Requests**,
  one per parameter -- **360 round trips on the wire** (a few seconds at
  typical latency, up to 360 × the short probe timeout in the worst case).
  That cost is why it is a deliberate keystroke and not a refresh after every
  edit; a parameter that stays silent keeps the value already on screen.

  The centred modal shows **one summary row per channel** by default (e.g.
  `prog 0 · RAM Presets · vol 100 · pan 0 · bus Main · 4 switches on`);
  the twenty parameter rows for a channel appear when it is **expanded with
  Enter**, and hide again on Enter. **`c` toggles all channels** open/closed.
  Columns are now `# · section · parameter · value · allowed`. The name is one
  row showing the quoted name (or `(empty)`); its allowed column reads
  `text · 12 chars`. A filter (`/`) ignores the collapse and searches every
  parameter.

A channel's selected preset is shown by name (`003 - Pad:BallHyvs`); `+`/`-` on a collapsed channel summary steps the preset, rolling into the next bank at a boundary (bank 1/preset 127 + → bank 2/preset 0); `e` toggles that channel's `Ch. Enable` straight from the summary row, without expanding it or opening a picker; and `Enter` on the channel's Ch. Program or Ch. Bank cell opens a favourite-aware preset picker that sets both cells.

  `s` is the **store** -- sending the whole map to a location -- and is
  **arm-then-fire**: it opens a **browser of the midimaps** -- RAM 0-15 and
  card 16-31, listed by name -- names the chosen location, says what it
  erases, and waits for a confirmation; it is refused outright without a
  backup.

  The editor says the distinction in its own footer and status:
  `s store to a location (survives a power cycle)`. What a parameter write
  changes is the unit's *scratch* midimap, live, and **a scratch edit is
  lost on a power cycle** -- after any edit the editor's status line marks
  the map **unstored** and repeats the sentence, until a store lands. The
  top line names what is open -- `Midimap edit - M03 - <name>`. The store
  *is* the Midimap Data frame (manual p.233): "If
  map is sent to current selected location, the scratch map will be loaded
  from the newly stored map. Midimap numbers: 0-15 RAM, 16-31 CARD".
  **`del` resets** the open map to the factory default (the captured ``Dry``
  map, not ``M00`` -- manual p.35) by storing it over the current
  location, behind a confirmation and a backup; in the **browser**, `del`
  on a midimap row resets that location the same way. Closing the editor
  reloads the browser, so a rename, a store or a reset shows up in the
  midimap list at once.
- **Live names kept between sessions.** Names read off the unit go into
  `live-names.json` beside the favourites database, so the browser opens on
  your patches rather than the factory list. Override the path with
  `--live-names`. `rxvcli`-style sharing is via the same file. The stored
  names are a **cache that paints the first frame**; after it is up the app
  re-reads the unit's names **in the background** (one silent list request
  per kind) and corrects the display -- quietly on success, and keeping the
  stored names and saying so if the read fails.
- **Scan.** `S` learns names for all three kinds (silent, one exchange each
  per kind) with progress on a shared `ScanScreen`; cancel is checked between
  kinds. A scan offer appears when the catalog is empty. No sound accompanies
  any of this on the Morpheus — there is no per-bank play.

![Scan offer prompt](docs/screenshots/scan-offer.png)

- **Device ID is its own thing.** `d` sets the SysEx device ID (0–15 on the
  wire), `c`/`[`/`]` the MIDI channel. A wrong device ID is answered with
  silence, which is indistinguishable from a wrong cable.

![Device info screen](docs/screenshots/device.png)

Keys (full set): arrows move (never sends anything); tab switches pane; `⏎`
select on the unit (presets and hyperpresets; a midimap is made current
over SysEx, behind a confirmation); `r` read names; `s` send a file to
 the RAM presets, or restore a backup envelope (preset, midimap or
 hyperpreset -- see Backups); `B` device backup (choose RAM/card regions and a single or
 per-region JSON file); `m` midimap edit; `w` write gate; `/` search; `[`/`]`/`c`
channel; `d` device ID; `f` favourite; `v` favourites view; `t`/`n`
tags/note; `*` rating; `V` rating filter; `z`/`Z` undo; `k` kind view; `L`
sysex library (`l` preview, `p` auto-play); `S` scan; `i` device info; `?`
help; `q` quit.

![Search screen](docs/screenshots/search.png)

![Help screen](docs/screenshots/help.png)

Remembered between runs: the rating filter (`rating_stars`, `rating_at_least`)
and the scan-offer dismissal (`scan_offer_dismissed`), via the config's
ui-state wrappers.

## Command line

```
morphcli ports
morphcli regions
morphcli list {P-RAM,P-ROM,P-CARD,H-RAM,H-CARD,M-RAM,M-CARD}
morphcli names {preset,hyperpreset,midimap}
morphcli status
morphcli select {P-RAM,P-ROM,P-CARD} number
morphcli read FILE {preset,hyperpreset,midimap}
morphcli fav [--add REGION:N] [--remove REGION:N] [--rate REGION:N 0-5] [--tags TAGS] [--note NOTE] [--tag TAG] [--search SEARCH] [--rating-at-least 0-5 | --rating-exactly 0-5] [--order {added,rating,bank,name}]
morphcli tags
morphcli backup list [--dir DIR] [--json]
morphcli backup save {P-RAM,P-ROM,P-CARD} [--dir DIR] --yes
morphcli db-import FILE... [--kind KIND] [--db PATH] [--dry-run] [policy]
morphcli db-list [--kind KIND] [--order id|name|rating|added] [--db PATH]
morphcli db-fav ID | db-rate ID 0-5 | db-tag ID TAGS | db-note ID TEXT [--db PATH]
morphcli db-dedupe [--kind KIND] [--report | --discard] [--db PATH]
morphcli db-capture --region REGION [--region REGION ...] [--slot N ...] [--db PATH] [policy]
morphcli db-send [--kind KIND] [--source-label REGION] [--db PATH] [selection] [--dry-run | --yes]
morphcli db-file-send FILE [--slot N] [--dry-run | --yes]
```

Global options go before the subcommand: `morphcli --demo ...`. `ports`,
`regions`, `list`, `fav`, `tags`, `backup list` construct no bridge and open
no port, and so does every `db-*` command except `db-capture` and a live
`db-send` or `db-file-send` (their `--dry-run` opens nothing).

`--db PATH` for the library goes **after** the `db-*` subcommand (it is the
shared family flag); the TUI's `--db` is an application option. The default
is `sysex-library.db` beside the favourites store. A dry run and a report
work on a read-only SQLite backup snapshot, so a listing cannot migrate or
touch the user's library. Details and the supported file formats are in
[`docs/LIBRARY.md`](docs/LIBRARY.md).

## Backups

`morphcli backup save REGION` reads a whole RAM region (128 preset requests,
paced by `PRESET_GAP`) into a backup envelope, behind `--yes` because it
reads from the unit. `morphcli backup list` shows them newest-first; corrupt
files are listed with `error`. There is deliberately **no CLI
`backup restore`**: the way presets go back is the send (`db-send` / `i`,
or `db-file-send` for a file), which writes one body per row to RAM behind
a gate, a safety copy and a read-back. The browser's `s` also accepts one
of emorphed's own `.json` backup envelopes: a preset envelope goes through
the same send, and a midimap envelope is stored to its recorded M-RAM
location behind the gate, a fresh safety copy of the target and a
read-back; `z` undoes either. A whole-bank restore from one of those
envelopes is not offered; a *device* envelope restores by region or slot,
as the next paragraph and the subsection after it describe.

The TUI's `B` device backup reads any checked combination of RAM and card
presets, hyperpresets and midimaps. It can write one JSON device envelope or
one envelope per selected region, using the chosen directory and base name.
Pressing `s` on a device envelope opens its records so a P-RAM preset, an
M-RAM midimap or an H-RAM hyperpreset can be restored through the normal
safety-copy and read-back fence. Card presets, hyperpresets and midimaps
are source data and are mapped to matching RAM slots; the card itself is
never written.

### Restoring hyperpresets (synthetic, unverified)

Hyperpreset records in a device envelope -- a `B` backup, or a hyperpreset
safety copy, which is the same kind of file -- restore **bank by bank or
slot by slot** behind the fence every emorphed write uses:

- **Region first, and the card is only a source.** The chooser lists
  `H-RAM` as `RAM hyperpresets (128) (writable)` and `H-CARD` as
  `Card hyperpresets (128) → matching H-RAM slots`, preferring the RAM
  source when the envelope holds both; selecting both together is refused
  (`restore refused: choose either H-RAM or H-CARD for hyperpresets; card
  data maps to the matching RAM slots`) and the choice is offered again.
  `i` in that chooser narrows the run to single slots; the default
  restores every record of the chosen region. One stored type is restored
  at a time -- a selection mixing hyperpresets with presets or midimaps is
  refused.
- **The confirmation names the damage.** It counts the H-RAM slots and
  names the file, adds `Card hyperpresets will be restored into matching
  H-RAM slots` for a card source, and states the fence: every target is
  read and safety-copied first, each write is read back, and an agreed one
  can be undone with `z`. The write gate must be armed (`w`); a locked
  gate refuses **before a byte is read or sent**.
- **The target is a slot, never a program.** A record restores to `H-RAM`
  and its local number -- `H-RAM 005` back to `H-RAM 005`, `H-CARD 005`
  into the **matching H-RAM slot**. Nothing is written to the card: there
  is no card write path, and a record outside H-RAM 0-127 is refused.
- **The body goes back word for word.** What the record stores is written
  as recorded: **references inside it are not remapped or repaired** by
  the card-to-RAM mapping, so a record moved off the card still points
  where its body says, not where the mapping put it.
- **Read, copy, write, read back -- and stop at the first doubt.** Every
  target is read and safety-copied before the first write into a fresh,
  unique per-run directory under `backups/safety/`
  (`pre-hyper-send-<unique>/`), as one per-slot `H-RAM-NNN.json` envelope.
  Each run gets its own directory, so earlier safety copies are not
  overwritten; a failed read or copy refuses the run with nothing written.
  Each write is then read back on all 237 words, and the sweep stops at the
  first read-back that does not agree: only agreeing writes are reported
  restored and leave an undo record; the rest are counted `not restored`.
- **`z` undoes one hyperpreset at a time**, through the same fence -- read,
  safety copy, write, read back. A write that fails, times out or
  disagrees leaves the slot **uncertain**, which the status says, and keeps
  its undo record on the log for another press.

**None of this has been run against a unit.** The Hyperpreset Data frame
is transcribed, not measured; the flow is exercised synthetically
(`--demo` accepts the write in memory and opens no port); and the one-slot
proof tool `tools/bench_hyperpreset_write.py` is human-run -- it refuses
without `--yes` and a TTY -- with **no run recorded**. The open question
is the `H-RAM hyperpreset write` entry in `TODO.md`; until a human records
bench results this path stays synthetic and nothing here is a hardware
result.

## The bench, real hardware

`make test-hardware` drives a real E-mu Morpheus. It is **not** part of
`make check`, and no agent runs it unless explicitly authorised. Build-only
verification (no device traffic):

```
.venv/bin/pytest tests/test_hardware.py --hardware --collect-only -q
```

The suite asks read-only questions and prints observations for the human to
record: version round-trip, configuration (RAM sizes, card presence — TODO
item 2), name lists (structure, no values asserted), `read_preset`
checksum recomputation (TODO item 1's ER-2 bench step), a full-bank
request's per-frame checksum status, and a timing probe of `PRESET_GAP`.
Selecting is not in the suite because it moves the unit: that bank question
was settled separately, by the human-attended
`tools/bench_bank_numbers.py --yes`, which plays the unit (TODO item 9).

## Honest limits

- **Presets are written only by the two sends.** `db-send` sends library
  rows to their own slots, the library's `i` opens the mapping that assigns
  them to P-RAM slots explicitly, CLI `db-file-send` keeps own-slot
  placement for one file, and `s` in the browser sends one file to **RAM**
  presets -- own-slot when every preset is P-RAM, otherwise by source
  region and then that mapping, with only assigned rows written -- one
  body at a time, behind the gate, a per-slot safety copy and a read-back;
  a disagreement is a failure and is not logged for undo. `P-ROM` and
  `P-CARD` are not targets, `select` and
  the preview audition are the two sound-makers, and there is no whole-bank
  restore or export. Midimap *parameters* can also be written, only behind
  the gate, after a backup and with a read-back (TODO item 6).
- **Hyperpreset restore is synthetic, and H-RAM only.** The one
  hyperpreset write in this build is `s` on a device envelope -- bank or
  slot -- and the `z` that undoes it: H-RAM slots only, card records
  mapped into the matching RAM slots, the card itself never written, and
  the references a body stores written as recorded -- never remapped or
  repaired. The frame is transcribed, the flow is exercised synthetically,
  and `tools/bench_hyperpreset_write.py` has no recorded run, so none of
  it is verified on hardware (see Backups above).
- **A preview writes the edit buffer, not a stored slot.** `l` loads one
  preset into the unit's live edit-buffer parameters (8192-8469) and reads
  every word back; nothing is stored and the buffer is restored when the
  library closes. The bench that would prove it (`tools/bench_preview.py`)
  is unrun, so the path is transcribed from the manual and exercised only
  synthetically (TODO item 12).
- **A parameter write is not a save.** It changes the unit's *scratch*
  midimap -- what it is using right now -- and not a stored location. Only the
  store writes a stored map, and nothing here calls a parameter write saved.
- **A midimap store is destructive and fenced.** Sending a whole midimap to
  a location erases what is there (manual p.36). It is arm-then-fire, names
  the location, needs a confirmation and a backup first. The write path
  splits in two: the parameter *writes* are verified on the unit
  (2026-10-16 -- the bench wrote channel-1 volume, read it back through a
  Parameter Request and restored it), and the **store** is the half still
  unverified on hardware -- the one destructive step and the one unproven.
- **The effect types are transcribed, not guessed.** FX A carries 25 named
  types (including "No Effect") and FX B 9, each with the parameters the
  manual's effect section gives it. Where the manual does not break a type
  down -- "Ring Modulate" and "No Effect" -- the editor shows generic
  parameters rather than inventing names (TODO item 6).
- **A rename is twelve writes, not one.** The name is written as twelve
  parameter writes with a read-back each, not as a single name message
  (TODO item 6).
- **No category filter.** The Morpheus printed catalog carries no categories;
  there is nothing to filter on.
- **`PRESET_GAP` is a guess** (TODO item 3), labelled as one; the bench
  measures it.
- **The card's select bank is 3, not 2** (TODO item 9, resolved 2026-10-16
  by measurement). A card preset sends Bank Select **3**; hyperpresets are
  banks 2 (RAM) and 4 (card). The earlier `index // 128` arithmetic sent 2,
  which reached the hyperpresets instead.
- **Unnumbered replies' checksum status is unknown** (TODO item 1). `parse`
  strips the checksum only for the three numbered data messages.
- Patch names are not redistributed: `emu/data/catalog.json` is gitignored
  and generated by `tools/extract_catalog.py` from your own files.

## Development checks

A no-AI quality gate. Install the dev tools, then run everything:

```
uv sync
make check          # or: uv run make check
```

`make check` runs each stage in sequence and stops at the first failure:

| target | what it does |
|---|---|
| `make lint` | `ruff check` + `ruff format --check` — lint (E, F, I, B, S, SIM, UP, C4, PL, RUF, C901) and formatting |
| `make format` | `ruff format` — apply formatting manually |
| `make typecheck` | `mypy --strict emorphed emu tests` |
| `make test` | `pytest` with coverage (`--cov-report=term-missing`, no threshold) |
| `make audit` | `pip-audit`, `vulture`, `deptry`, `detect-secrets audit` |

`pre-commit install` (once) runs ruff (lint + format), mypy and detect-secrets
on every commit. shellcheck/shfmt are omitted — this repo has no shell
scripts.

The code is clean under every gate: ruff (lint + format), mypy strict, and the
audit tools all pass without suppressions. `rtmidi` and `nano` ship no type
stubs, so mypy is told to ignore those two imports. `setuptools>=84.1` is pinned
as a dev dependency to keep `pip-audit` clear of the build tool's known
vulnerabilities.

## Licence

GPL-2.0-or-later. AI assistance was used; see `DISCLAIMER.md`.
