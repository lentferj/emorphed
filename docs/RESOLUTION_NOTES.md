<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors -->

# Resolution notes

How each thing was established. `TODO.md` says what is open.

## 1. The manual is the specification, and that is unusual

E-mu printed the whole MIDI specification — twenty-six pages, every
command, every data layout — as chapter 11 of the Operation Manual. No
writing away, no separate document, and it extracts as text because the
PDF has real fonts rather than being a scan.

Set against the rest of this collection: the Korg X5D has a MIDI
implementation chart and then the index; the Alesis NanoSynth has one
line; the Ensoniq SQ-R's manual gives a postal address and a three-week
wait. E-mu simply printed it.

The German edition was not needed and was not used.

## 2. Fourteen bits, and what it costs to forget

Every data word is two MIDI bytes — bits 0–6 first, then bits 7–13 — and
is *signed two's complement sign-extended to bit 13*, the manual says,
"regardless of the parameter's value range". So a pan documented as ±7
still arrives as fourteen bits, and reading it unsigned turns −7 into
16377.

`messages.signed` exists for that and is tested with that number.

## 3. The checksum, measured

The manual gives it as one line in each data-message layout: `cs
Checksum`. What it actually is: **the low seven bits of the sum of the
data bytes**.

Verified against every preset dump in the collection — 2176 of them,
plus 512 hyperpresets and 64 midimaps — and all 2752 match. That is why
`dumps.read_bytes` can report a file as *damaged* rather than only as
the wrong length, which none of the sibling readers can do.

## 4. Where the manual contradicts itself

The Preset Request paragraph, page 228:

> Preset numbers are: 0-127 RAM, 128-255 ROM, 256-319 CARD. Values
> 0x0400+ the bank number (0-2) represent request for banks. (Banks are
> blocks of 128 presets.)

Those two sentences disagree. The first gives 320 presets; the second
gives three banks of 128, which is 384. A full dump from the owner's own
instrument holds presets 0–383, contiguous, every checksum good.

Resolved in favour of 384: two statements against one, and the two are
the ones that can be checked. `banks.py` says so at the point of the
decision rather than in a commit message nobody will read again.

## 5. A preset index is not a program number

The Preset Request's first line: "Uses preset index values (not the same
as program numbers)." A Program Map sits between the two, and for a
preset in ROM or on a card there may be no program number at all until a
map gives it one.

So `banks.Slot` carries `index` — what SysEx addresses — and exposes
`program_change` as a documented *assumption*, true only while the
default map is in force. `morphcli select` prints that caveat every time
rather than claiming to have selected something.

This is the same family of trap as the sibling rxved's, where the
manual counts programs from 1 and MIDI from 0, and the sibling
ensqsqed's, where a program change *is* the bank select. Three
instruments, three different ways for a number not to mean what it says.

## 6. Bank Select is Controller 32 here

The manual's MIDI table gives the sequence literally:

```
Bank Select    Bn 00 00 20 bb Cn pp
```

Controller 0 set to zero, Controller 32 carrying the bank, then the
program change. The sibling nanosyned's instrument is the exact
opposite: its manual says it ignores Controller 32 entirely and only
Controller 0 works.

Neither is wrong. A helper that sent both "to be safe" would be lying
about one of them, which is why each project spells out its own.

## 7. One message gets every name

`Preset List Request` (0x12) returns every preset name in one reply, in
the order the instrument shows them, twelve ASCII characters each with a
null terminator. There are equivalents for hyperpresets and midimaps.

No other instrument in this collection can do this. The Wavestation
needs a whole-bank dump and the names decoded out of it; the NanoSynth
needs 128 separate requests; the X5D needs one bulk dump per bank. Here
it is one message out and one back.

**A caught error in the manual:** the Preset List Data section's byte
table gives its own command ID as `0F`, which is Instrument List Data's
ID and is what the block above it uses. The Command Summary table on
page 227 says `13`. The summary is right and the detail block is a
copy-paste slip; `Command.PRESET_LIST_DATA` is `0x13`. Worth knowing,
because a browser built on the detail block would wait forever for a
reply that had already arrived under another number.

## 8. Edisyn was not used

A copy of Edisyn with Morpheus support is on this machine. Edisyn is
Apache-2.0 and this project is GPL-2.0, which are incompatible in that
direction, so none of its code was read into this project. E-mu's own
specification is complete and was sufficient — it is cited in every
docstring that depends on it.

One later, narrow exception in kind: the Hyperpreset Data send frame
(`0x45`) was cross-checked against Edisyn as an implementation-derived
reference (frame shape/fields compared; no code copied, no Apache-2.0 code
read into this project). That cross-check is recorded as synthetic and
unverified in §33; it is not a confirmation and does not relax the
no-code-copied boundary.

## 9. Rules carried in from the sibling projects

Arrived with the ported code: workers do MIDI and nothing else, because
the favourites store is SQLite and refuses cross-thread use; `_busy` is
set on the thread that checks it; favourites act on the row's own bank;
TOML values are escaped so a port name with a quote cannot poison the
config; a bad catalog row is skipped rather than fatal; `config.toml` is
disposable and gitignored while the favourites store lives in the
platform data directory; and the manufacturer's names are never
committed.

## 10. Adopted vinsynlib 0.4.2's frame, build line and work gate (T1, T2, T5)

**Task T1** (`dd33a6b`) pins `vinsynlib>=0.4.2` and `entry.MINIMUM = (0, 4,
2)`. The floor is justified by `build.build_of`, `ui.report.ReportScreen`
and undo's `plan`/`settle`; the gate stays stdlib-only (rule 1 of the
prompt). Verified by `tests/test_entry.py` and the sanity import
`vinsynlib.ui.report.ReportScreen`.

**Task T2** (`26d8ce0`) retires emorphed's local `ReportScreen`/`PromptScreen`
and takes `vinsynlib.ui.report.ReportScreen` (a subclass adding `enter` as a
closer, copied from rxved's three-line subclass) and `vinsynlib.ui.prompt.
PromptScreen`. The body is a `VerticalScroll`, so device info, search
results and help scroll. `_build_line()` uses `vinsynlib.build.build_of` for
`(("emorphed", __file__), ("vinsynlib", None))` and is prepended by the
help report and the device report. `make_parser` gained
`distribution="emorphed"` so `--version` is one implementation. `BusyGate`
replaced the `_busy` flag / `RLock` pair, and `QUIET_BRIDGE_ERRORS` was
folded into `_BRIDGE_ERRORS`. Verified by `tests/test_report.py` (subclass
of the library frame, escape/q/enter close, scroll body, `_build_line`
agreeing with `build_of("vinsynlib")`) and `tests/test_app.py` /
`tests/test_conformance.py`.

**Task T5** (`9738de7`) makes `UndoLog(gate_hook=self._undo_gate)` the
first object in `__init__`, because a watcher can fire before the constructor
finishes (p2ked, `p2k/app.py:353`). Favourites, rating and tags/notes flip on
the main thread (SQLite is local); undo sends the *previous* value back.
`V` (`rating_filter`) pushes `vinsynlib.ui.modals.RatingFilterScreen`; escape
returns unchanged, `x`+enter clears; state parked via
`emu/config.py`'s `load_ui_int`/`load_ui_bool`/`save_ui_state` under
`rating_stars` and `rating_at_least`. Verified by `tests/test_app.py` and
`tests/test_favorites.py`. Live names are loaded from the sidecar before the
first frame (`rxved/app.py:2970-2974` order) and persisted after a
successful read via
`favorites.refresh_names` from the main thread.

Sources: rxved (`rxved/screens.py:20-43, 240-303`, `app.py:2756`, `:66`,
`:2999-3021`, `:2970-2974`), p2ked (`p2k/app.py:88-91`, `:353`,
`:1449-1748`), the library's `ui/modals.py`, `undo.py`, `build.py`,
`ui/work.py`, `ui/report.py`.

## 11. Catalog on the library's grammar (T3)

**Task T3** (`c5af02d`): `emu/catalog.py` keeps its public API but keys
become `vinsynlib.catalog.make_key` (`"P-RAM:013"`), `UNNAMED = "--"` is the
printed placeholder, `split_key` reads keys back. Printed (generated) vs
live (read off the unit) layers kept apart, live wins, `differs` flags a
disagreement with `*`. `load(path=None)` reads `emu/data/catalog.json` with
the family's leniency — missing file returns `Catalog.empty()`; bad rows are
counted to stderr, never fatal. The Morpheus rows carry no `kind`; keys are
`make_key(bank_id, number)`. The catalog test class was split out of
`tests/test_store.py` into `tests/test_catalog.py`. Verified by
`tests/test_catalog.py` and `tests/test_store.py`, with
`tests/test_config_paths.py` unchanged (`devchecks.foreign_imports` clean).

Sources: p2ked (`p2k/catalog.py`), rxved (`xv/catalog.py:61`). Manual §§ as
previously recorded (the key grammar and UNNAMED come from the library, not
from the manual).

## 12. Live names survive the session (T4, T5)

**Task T4** (`75bbbf9`) binds `emu/livenames.py` to `vinsynlib.livenames`
(`FILE_NAME`, `key`, `load`, `save`, `apply_to`), supplying the default path
beside the favourites DB via `favorites.data_dir`. `default_path()`,
`load`, `save`, `apply_to` are thin bindings that only supply the path and
emorphed's own docstring — the sidecar is separate from the catalog file so
that a `git clean` in a checkout cannot take the user's read-off names.
`--live-names` overrides the default path (rxved naming). Tests:
`tests/test_livenames.py` (15 tests, `tmp_path` stores): missing loads empty,
corrupt warns and loads the readable subset, `apply_to` sets live names and
skips unparseable keys, save writes atomically and never raises on `OSError`,
key round-trip. No app wiring in T4; T5 does that (see §10).

Sources: rxved (`rxved/livenames.py`, 119 lines), the library's
`livenames.py`.

## 13. Scan offer and screen (T7)

**Task T7** (`423619e`): `emorphed/scan.py` defines `ScanOffer = str`
(`"scan" | "later" | "never"`), `ScanOfferScreen` (`y`/`n`/`d`, escape ==
later, "never" persisted via `config.save_ui_state("scan_offer_dismissed",
True)`) and `ScanScreen` (progress line + Cancel; cancel is a
`threading.Event`; mount-safe before compose). Both screens are MIDI-free;
the app drives the wire. The offer fires when the catalog is empty and not
dismissed and not demo (`_maybe_offer_scan`, p2ked shape). `S` reads all
three kinds with the free name requests (one exchange per kind, silent),
applies to the catalog, persists live names and announces the count; progress
on the shared `ScanScreen`; the cancel event checked between kinds. The
Morpheus has no per-bank scan that plays — documented in the screen's honest
text (rxved's honesty standard, `rxved/scan.py:63`): no sound accompanies a
name read here either. Verified by `tests/test_scan.py`
(offer answers, persistence of "never", mount-safe progress, cancel honoured
between requests, no MIDI from the screens).

Sources: p2ked (`p2k/scan.py`, 184 lines), rxved (`rxved/scan.py:74-212`).

## 14. Kind views: hyperpresets and midimaps become browsable (T8)

**Task T8** closes TODO item 4 (`eab7d11`): a key (`k`) cycles the right
pane across preset → hyperpreset → midimap. `names(kind)` already reads all
three in one exchange each; the browser now has the views and the catalog
keys (`catalog.make_key(bank_id, number, kind=…)`). Hyperpreset and midimap
regions per `emu/banks.py` (H-RAM/H-CARD, M-RAM/M-CARD 16+16); display
numbers follow the index-vs-number rule per kind; card and writable flags
shown; names from the live read win over the catalog and persist through the
sidecar. `enter` selects presets only — hyperpresets and midimaps refused
with `notify_status(..., refused=True)`. The refusal follows the family's
styling. Verified by `tests/test_app.py` (cycle, three name reads landing
in the right regions, refusal sentence on `enter`, cursor silence) and
`tests/test_conformance.py` (`keys.legend(...)` extras include the new key).

Sources: emorphed's existing preset table machinery;
p2ked's "kinds-of-containers are fixed tables" rule (`p2k/roms.py`).

## 15. Hyperpresets and midimaps enter/quota (no write path) — the backup envelope (T6)

**Task T6** (`9101b7d`), the family's CLI and the backup envelope.
`emu/backup.py`: `from vinsynlib import backup as _backup` + `FORMAT`;
`Backup(_backup.Backup)` record; `APP_NAME`, `KIND = "preset"`,
`BLOCK = "preset"`; `default_dir()` = `<data_dir>/backups`;
`save_preset(words, …)` takes the preset's own bytes from `messages` (never a
re-description); `list_backups(dir)`; `load(id)` refuses wrong kind/missing
block. Pure stdlib + our messages module. **No restore** is offered: the
Morpheus write path does not exist; `load` exists and `restore` is
explicitly not offered, docstring naming the TODO-6 design decision
(arm-then-fire, parked). `morphcli backup save <region>` reads a whole RAM
region (128 requests with `PRESET_GAP`, behind `--yes` per the family sweep
convention) with `render.progress`; `backup list` (offline, newest first,
corrupt listed with `error`). `morphcli fav` carries `--add/--remove/--rate/
--tags/--note/--tag/--search/--rating-at-least/--rating-exactly/--order`
(rxved's surface, `rating_cell` glyphs in list output); `morphcli tags`
(counts); `morphcli ports` (via `vinsynlib.midi.list_ports`/`render_ports`,
imported inside the command body so non-MIDI commands never pay for rtmidi).
Tables/progress from `vinsynlib.render` (`table`, `progress`); `spec.flag_help`
for emorphed-specific flag help. Verified by `tests/test_backup.py`
(round-trip, never-overwrite names, refuse-wrong-kind) and
`tests/test_cli_favorites.py` (12 tests, demo-device-driven so every command
runs without hardware).

Sources: p2ked (`p2k/backup.py`, 250 lines), rxved (`rxved/cli.py:39-41`,
`:1186-1221`).

## 16. Hardware suite (T9) — the bench is built, and was run 2026-10-15

**Task T9** (`581c4ed`): `tests/conftest.py` adds `pytest_addoption("--hardware")`
and the env twin `EMORPHED_HARDWARE=1`, plus a session-scoped `bridge`
fixture — `MorpheusBridge.connect()` (remembered ports first); on failure
retry once with `connect(scan=True)`; failing that, `pytest.skip` with the
named-causes list (powered off, port renumbered, busy session, Rx Exclusive
off / Master Exclusive off). Close in `finally`. `tests/test_hardware.py`
is read-only and asserts only manual-guaranteed facts, printing observations:
`version()` frame shape and device id in reply; `configuration()` structural
sanity plus a printed observation of RAM sizes for TODO item 2 and card
presence; one `names(kind)` exchange per kind (12 ASCII chars in 32–127,
count matches the reply's word — structural, no name values asserted); one
`read_preset` from a RAM slot (566-byte frame, checksum recomputed from the
data bytes agrees — ER-2's bench step — words re-decode); one
`preset_bank_request` exchange (full-bank read on the 40 s timeout class,
checksum status of every frame printed, reply/absence resolving TODO item 1's
bank-request question); a timing probe of two preset requests spaced
`PRESET_GAP` apart (prints the measured gap tolerance for TODO item 3); the
card question printed, not selected — selecting would move the machine and is
left as a manual bench step (TODO item 9). `Makefile` gains `test-hardware`:
`pytest tests/test_hardware.py --hardware -o addopts="" -p no:cacheprovider -rs -s`.
No agent runs it. Verified by collection only:
`.venv/bin/pytest tests/test_hardware.py --hardware --collect-only -q`
(collection succeeds; no device traffic) plus `make lint typecheck` and a
green `pytest tests/ -q`.

Sources: rxved/p2ked `tests/conftest.py`, p2ked's probe style at
`tests/test_hardware.py:194`. Manual: identity, configuration, name-list and
preset data message layouts (Operation Manual, MIDI chapter).

## 17. Catalog extraction tool (T10)

**Task T10** (`5af2160`): `tools/extract_catalog.py` builds
`emu/data/catalog.json` (gitignored) from a user-supplied name listing — a
Cakewalk `.ins` as the primary source, or a plain-text preset list via
`--from-text`. Region targeting via `--region P-ROM` etc.; rows land via
`catalog.make_key`; the tool never invents a name. Guards: duplicate display
numbers refused, control characters and unprintables refused, names survive a
re-read (p2ked's guards, `p2k/tools/extract_catalog.py:51-120`). Tests on
invented fixtures only (`tests/fixtures/invented.ins`); no network, no local
file presence required. Verified by `tests/test_extract.py` and
`python tools/extract_catalog.py --help`.

Sources: p2ked (`p2k/tools/extract_catalog.py`, 414 lines), rxved
(`rxved/tools/extract_catalog.py` guard philosophy). Manual: not applicable
— the names are the user's own files' (rule 4).

## 18. Documentation (T11)

**Task T11** (this commit) adds `CLAUDE.md` (family conventions in
emorphed's facts: index vs display number; device IDs 0–15 with the
panel-number distinction; workers/MIDI rule; no hardware and "act like it";
the fenced write park, TODO 6; never commit E-mu names; the two-file ledger;
no pushes without approval) and rewrites `README.md`, `TODO.md` and this
file. `README.md` now covers the new surface: favourites with undo
(`z`/`Z`), rating filter (`V`), live names kept between sessions
(`--live-names`), backup envelope (`morphcli backup save|list`, read-only),
scan (`S`, `ScanOfferScreen`), new CLI commands (`fav`, `tags`, `ports`,
`backup`), and `make test-hardware` for the bench. Honest limits stay
truthful: no write path and no `restore`. CLI surface spell-checked against
`morphcli --help` and `emorphed --help` (console scripts per `pyproject.toml`:
`emorphed`, `morphcli`).

## 19. The bench run, and what it found (2026-10-15)

**Source: this run, not a document.** A human ran `make test-hardware` on a
powered-on Morpheus (`tests/test_hardware.py` via `tests/conftest.py`'s
`--hardware` gate). The raw output is kept outside the checkout at
`~/temp/hardware_run_vsl042.txt`. Result: **5 passed, 3 failed**. The suite
is read-only by construction: no Bank Select, no Program Change, no write
of any kind; what it sent was Version, Configuration, Preset, Hyperpreset,
Midimap, Preset-Bank and Preset List requests only.

**Answered:**

* Version: request `F0 18 0C 07 0A F7` → reply with device ID 7 and body
  `02 31 30 33` (firmware read as 2.103). The bridge's request/reply
  matching works against a real unit.
* A RAM preset read returned the expected **566-byte frame** (body 556),
  and the recomputed checksum `0x3c` equals the byte on the wire — the
  first confirmation of §3's measurement against hardware rather than
  against dumps.
* A preset **bank request is answered** (44 messages within the 40 s
  window); the last two are clean 566-byte preset frames whose checksums
  match. So "does a whole-bank request answer at all" is now yes.
* `PRESET_GAP` timing: two preset requests 100 ms apart were both answered;
  observed spacing **100.1 ms**, total 298.2 ms. One observation, one unit
  (TODO item 3) — the constant stays labelled a guess in the code, but the
  read direction now has a data point.
* Configuration returned 19 bytes
  (`00 03 07 72 01 7F 00 00 00 02 46 01 20 00 18 00 08 00`); recorded as
  printed, not decoded. It does not by itself settle TODO item 2 (320 vs
  384) — that needs a card-fitted unit and a decoded response.

**"Not answered" — corrected 2026-10-16:**

* **All three name-list requests answered.** The 2026-10-15 result was a
  **bench defect, not the protocol**: the three hardware tests asked for a
  streamed list reply on a **2.0 s** timeout. A raw re-run with the
  timeouts the protocol needs (the deep dive, §20) shows every one replies
  and parses — `0x12`→`0x13` at 3.73 s (5000 B, 384 names), `0x50`→`0x51`
  at 2.52 s (3336 B, 256 names), `0x52`→`0x53` at 0.15 s (424 B, 32
  names). §7's "one message gets every name" stands.
* The bank request's 42 non-final messages were **674 bytes with the
  object number stepping 0, 3, 6, … and a recomputed checksum that does
  not match** the last byte. The deep dive (§20) shows they are **separate
  messages**, not concatenated frames, each carrying one preset's 556-byte
  body at offset 8 with 108 unexplained trailing bytes. The bank framing
  stays the open question, recorded in TODO item 1.

**What this changes in the code: the test's timeout only.** The 2.0 s
timeout was the defect and is corrected in the companion commit
(`2356ba5`); no parser or framing change follows. The hardware file is
still opted in, so `make check` was never affected.

## 20. The deep dive: list replies work, the bank framing is the open question (2026-10-16)

**Source: this run, not a document.** A read-only probe of the same unit
(device ID 7) with the timeouts the protocol actually needs, captured
without a command filter — three raw logs kept outside the checkout at
`~/temp/diag_morpheus_run1.txt` (arrival times and sizes),
`~/temp/diag_morpheus_run2.txt` (the list payloads parse; the bank frame
structure) and `~/temp/diag_morpheus_run3.txt` (which presets the bank
frames contain). Nothing was written, selected or played.

**The 2026-10-15 "name-list requests did not answer" was a bench defect,
not a protocol finding.** Given a 40 s window the replies arrive and parse
exactly:

| request | reply | arrives | size | names |
| --- | --- | --- | --- | --- |
| `0x12` preset list | `0x13` | **3.73 s** | 5000 B | **384** |
| `0x50` hyperpreset list | `0x51` | **2.52 s** | 3336 B | **256** |
| `0x52` midimap list | `0x53` | **0.15 s** | 424 B | **32** |

Each body is `2 + 13 * count` bytes (run 2: 4994 = 2 + 13×384, 3330 =
2 + 13×256, 418 = 2 + 13×32, all `match=True`), and every name is exactly
**twelve printable characters** (`name lengths [12]`). The three
`test-hardware` tests failed on a **2.0 s test timeout**; `bridge.names()`
waits **40 s** (`BANK_TIMEOUT`, also the run's "bank timeout: 40.0"), so
the app was never affected. This settles §7 and TODO item 1's `names()`
probe: the one-message-gets-every-name mechanism works on hardware.

**ER-2 is settled in the other direction: unnumbered replies carry no
checksum.** Run 2 reads the last byte of every list body as `0` — the last
name's `0x00` terminator, not a checksum — and run 1 shows the Version
reply's trailing byte as `0x33` (`'3'`, the last character of the
firmware string). `messages.parse` strips nothing for unnumbered messages,
which the hardware run confirms is correct. The `MISMATCH` lines in the
2026-10-15 log were the *test* comparing a whole-blob tail against the
first frame's checksum, not the parser disagreeing with the unit.

**The bank request is answered but its framing is unexplained.** Bank 0
returns **44 messages, 29440 bytes (~30 kB)**. Forty-two are **674
bytes**, each a full **556-byte preset body beginning at offset 8** (run
2: `preset 0 body[:512] found at offset 8`; run 3 confirms the first
frames carry the presets 0/3/6/9/12/15 read separately) with the object
number stepping by three (**0, 3, 6, … 123**) and **108 unexplained
bytes** between the body and the checksum (674 = 8 header + 556 body +
108 + 2); the trailing byte matches **no** recomputed checksum span: run
2 recomputes four spans over a 674-byte frame (664 B, 667 B and 556 B
twice) and **none** equals the byte on the wire (`0x71`). The last two
messages are clean **566-byte** frames at numbers **126** and **127**
whose checksums match. So the format is neither the plain preset frame nor
a fixed-size bank cell; it is **open**, and the app does not use bank
requests.

**What this changes in the code: nothing but the test.** No parser or
framing change follows from any of it. The 2.0 s timeout is the defect and
is corrected in the companion commit (`2356ba5`). The remembered-device-ID
probe defect (`emu/bridge.py`) is fixed in `801afbf`: the
remembered port is now probed with the remembered device ID, so the
misleading "Probing every port" line no longer appears when the
remembered port is the right one.

## 21. The Bank Select mapping is measured — the card is bank 3 (2026-10-16)

**Source: this run, not a document.** A human ran
`tools/bench_bank_numbers.py --yes` on a powered-on Morpheus. The tool
sends Bank Select + Program Change and asks the operator what was heard; it
**plays the unit**, is human-attended only, and refuses to run without a
TTY. The raw record is kept outside the checkout at
`~/temp/bench_bank_run.txt`. Five probes, each Bank Select bank `ll` with
Program Change 0 on the unit's channel (display 7 = wire `0xB6`):

| ll | PC | the tool expected | the operator heard | reaches |
| --- | --- | --- | --- | --- |
| 0 | 0 | RAM preset 0 | "nothing, but the preset is correct" | presets, RAM (0-127) |
| 1 | 0 | ROM preset 128 | "nothing, but preset is correct" | presets, ROM (128-255) |
| 2 | 0 | hyperpreset 0 | `000-2` | hyperpresets, RAM (0-127) |
| 3 | 0 | card preset 256 | "preset correct, but `000-3`" | presets, card (256-383) |
| 4 | 0 | hyperpreset 128 | `000-4` | hyperpresets, card (128-255) |

The unit's display is `NNN-B` = the object within the bank, then the bank
number. The measured table is therefore fixed: **P-RAM 0, P-ROM 1, H-RAM 2,
P-CARD 3, H-CARD 4.** Nothing here is arithmetic.

**Two numberings, and the manual keeps them on different pages.** The Preset
Request text (p.228) says "Values 0x0400 + the bank number (0-2)" for
presets -- RAM/ROM/CARD. That is the **SysEx REQUEST** numbering and belongs
to the request side only. The **Bank Select** numbering the wire actually
uses is the p.159 box, "ll = Bank number (00-04)", the five rows above.
Reading "bank 2" as a Bank Select byte is the bug the measurement caught: in
the browser a `P-CARD` slot sent `ll=2` and reached the **hyperpresets**
instead of the card presets. The companion commit (`2762c6e`) replaces the
old `index // 128` arithmetic in `select_messages` with the fixed
`BANK_SELECT` table (`emu/banks.py`) and renames the old `bank_of` to the
request-side `request_bank`.

**The edisyn cross-check is now confirmed, not merely suspected.** edisyn's
Morpheus implementation (`EmuMorpheus.java:1262`, "because the card's actual
bank is bank 3") bumps the card to 3 on the CC0/CC32 pair. The review
recorded it as an open discrepancy (TODO item 9) because that class also
covers the UltraProteus and the comment did not say which machine it was
proven on. **This run confirms it for the Morpheus: the card is bank 3.**
Its `CARD 384-511` dump comment is a separate, **dump-side** axis
(`bank * 128 + number` with the card at bank 2); that is not the Bank Select
axis and was not what the tool tested. The instrument's numberings stay
distinct.

**Why preset and hyperpreset share the program space.** Manual p.31,
"Preset/Hyper to MIDI Channel Assign": a Midimap assigns a preset **or** a
hyperpreset (program) per MIDI channel, which is why a Program Change
reaches a hyperpreset at all and why the two kinds are interleaved across
the five Bank Select banks. A midimap is not a program: p.159 is explicit
that System Exclusive is the only way to make one current -- which is what
`select_messages` refuses, and what the browser's midimap path sends over
SysEx behind a confirmation (`a6e4c74`).

**One tool bug before the measurement.** The first 2026-10-16 run of the
same tool measured nothing: it read the **stored** MIDI channel (the unit
keeps it zero-based, 6 for display 7) and subtracted one, so it addressed
the wrong channel and heard silence. The human-answered record above is from
the corrected tool. Stored channels are not display channels -- a useful
warning, since the stored value is zero-based and the display is not.

## 22. The midimap editor: parameters are editable, the store is fenced (2026-10-16)

**Source: the plan file `~/temp/emporhed_midimap_editor.txt` and the code
that landed.** The recipe below is what the plan recorded; the
"implemented" notes are what the code now does. Nothing here was measured
on a unit until 2026-10-16, when the write bench was run (below).

**The bench run, and the bug it found (2026-10-16).** `tools/bench_midimap_write.py
--yes` was run against the unit (device 7, remembered port). Its first two
runs FAILED, both informatively:

* the first "passed" on a no-op: channel-1 volume was already 127, the +1
  nudge clamped to 127, and the same value read back and "agreed". A
  verification that cannot fail proves nothing, so the tool now picks its
  direction from the value, walks three benign parameters (`Ch. Volume`,
  `Ch. Pan`, `Ch. Mix Bus`) until one can move, and FAILS if none can;
* the second genuinely differed -- write 126, read back 127. The write was
  right and the READ-BACK was wrong: `read_parameter` re-read the *stored*
  midimap dump, while a parameter write edits the *scratch* map. The
  manual says it on the Midimap Request page (p.232): "**The scratch map
  is accessed by requesting MASTER settings or individual parameter
  requests.**" `read_parameter` now sends a Parameter Request (0x02) and
  checks that the reply echoes the parameter it asked for (Parameter Data
  is the one reply whose discriminator is the parameter number, not the
  command alone); `read_midimap` stays the *stored* map and says so.

With that fixed the bench passes on the unit: channel-1 volume 127 -> 126,
read back and agreed; restored to 127, read back and agreed; a backup was
saved first. The STORE half remains unverified on hardware.

**The recipe and its sources.**

* Parameters are numbered **2048-2407**, 360 of them: the manual's table
  page is **250** ("2048-2407 Midimap Vers. 1 Parms"; `264 Midi Mode` sits
  one page earlier, p.249, which is how the first draft of the plan came to
  cite the wrong pages). Those cites were wrong in the first draft and were
  corrected against the PDF page by page **and** against the manual's own
  cross-reference on **p.254**, whose worked example says "The Midimap
  parameter offset numbers shown on pages 233-234 must be added to the base
  offset" (355 + 2048 = 2403 for FX A Amt). The cites in
  `emu/midimap.py`, `emu/bridge.py` and here now read accordingly. **360 =
  (730 - 10) / 2**: the midimap data message is 730 bytes -- a ten-byte
  frame around 360 fourteen-bit words -- the same count
  `messages.MIDIMAP_DATA_BYTES` and `parse_dump` use. The offset/name/range
  table itself is on **pp. 233-234**.
* **Write one parameter:** command `0x03`, `param = 2048 + offset`, value
  fourteen bits low-seven-first (`emu/messages.py` `parameter_data`;
  `MorpheusBridge.write_parameter` validates `2048 <= param <= 2407`). It
  edits the **scratch** map (manual **p.233**: a stored map loaded into the
  current location reloads the scratch map from it -- "If map is sent to
  current selected location, the scratch map will be loaded from the newly
  stored map"). The front-panel "Save Midimap" wording that states a write
  erases what is there is on p.36.
* **Read the whole map:** command `0x46` (Midimap Request), answered by a
  `0x47` Midimap Data dump of 360 words (`bridge.read_midimap`; a body
  shorter than 360 words raises with the manual's no-card wording, the
  case for midimaps 16-31).
* **Store:** sending a `0x47` dump **writes that location and erases what
  was there**. The plan cites the manual's "Save Midimap" text on **p.36**:
  "Changes made to a Midimap are not made permanent until the Midimap is
  Saved ... Writing to a Midimap location erases the existing Midimap in
  that location." `bridge.send_midimap` is that store, and says so in its
  own docstring. Hence the fence below.

**The offset table itself** is the manual's "Midimap Data ... Offset /
Name / Range" (offset 0 the twelve-character Midimap Name, 12 Ch. Program,
13 Ch. Bank, 14 Ch. Volume, 15 Ch. Pan, 16 Ch. Mix Bus, ...), transcribed
in `emu/midimap.py` as the 360-row `PARAMS` table: a name block of twelve
words, sixteen identical twenty-word channel blocks at stride 20, and the
global/effect tail -- the same shape and labels as the plan's list.

**edisyn corroboration (facts only; Apache-2.0 against our
GPL-2.0-or-later, §8, nothing copied).** edisyn's `EmuMorpheusMap.java`
numbers the same parameters with `PARAM_OFFSET = 2048`, and its
`requestDump` uses command `0x46` with `bank * 16 + number` for the
RAM/card split. Both agree with the range and the request above, and both
are checkable without reading edisyn again.

**What is implemented.**

* `emu/midimap.py` -- the 360-row `PARAMS` table, `PARAM_BASE = 2048`,
  `param_at`/`offset_of`, `parse_dump` and `spell`. Read/display only; it
  writes nothing.
* `emu/messages.py` -- `midimap_request` (0x46), `midimap_data` (0x47, the
  store frame), and the existing `parameter_data` (0x03).
* `emu/bridge.py` -- `read_midimap` (0x46 -> 0x47, 360 words; a short body
  refused with the no-card wording), `write_parameter` (range-validated)
  and `read_parameter`. `read_parameter` sends a Parameter Request (0x02)
  for that one parameter and reads back one small frame, per the manual's
  scratch-map sentence (p.232: "The scratch map is accessed by requesting
  MASTER settings or individual parameter requests") -- not a 730-byte
  dump. `send_midimap` is the store.
* `emorphed/edit.py` -- the pure rules: `EditGate` (locked by default,
  `toggle`, `describe`, `refuse`), `EditLog`, and `MidimapEditor.allow`
  (range and enumeration refusal) and `finish`, which logs an edit **only
  when the read-back agrees**; a value that did not take is reported and
  not logged.
* `emorphed/midimapui.py` -- the modal editor: one row per word, a cell
  cursor, `+`/`-` nudge, digit typing, a picker for enumerations, `r`
  re-read, `w` gate, `z`/`Z` undo, `s` store, and a status line inside the
  modal that a refusal lands in.
* `emorphed/app.py` -- `m` opens the editor (read the current map in a
  worker, then push the screen); the gate is made once per app and
  `--allow-write` arms only the **start** state; **backup before the first
  write** (`emu/backup.py` `save_midimap`, kind/block "midimap"); `z`/`Z`
  undo through the UndoLog; and the **arm-then-fire store**: ask for a
  location 0-31, then a `ConfirmScreen` naming what happens ("STORE to
  location N: erases what is there"), then `send_midimap` plus a re-read.
  A store is **refused outright** when no backup succeeded this session.

**What is NOT implemented.**

* **No preset writes.** Preset Data sent *to* the unit would replace a
  preset; nothing in emorphed sends it. Presets are read, selected and
  backed up only.
* **No CLI write path and no `restore`.** `morphcli` still only reads.
* The **store is unverified on hardware**. The parameter-write half was
  proven on 2026-10-16 by `tools/bench_midimap_write.py` (above); the
  store half — sending a whole `0x47` dump to a location — is the unrun
  half and remains unverified.

**Scratch versus stored -- the distinction the fence rests on.** A
parameter write edits the unit's **scratch** midimap: the value it is using
right now, live, and **not permanent**. Only a **store** makes an edit part
of a stored location, and a store writes the whole location, **erasing what
was there**; loading a stored map into the current location reloads the
scratch map from it. So the editor guards the safe route -- parameter
writes, one value at a time, each read back -- and keeps the store as a
separate, destructive action behind a named confirmation and a backup
taken first.

## 23. The midimap editor flaw-fix wave: named effects, a named prompt, and the scratch re-read (2026-10-16)

**Source: the code, read at its site** (`emu/midimap.py`,
`emorphed/midimapui.py`, `emorphed/app.py`, `emu/bridge.py`) **and the
manual pages the code cites.** Three commits, one theme: stop the editor
from saying things the unit does not.

**The reported "value (32-127)" was the name rows.** The editor's `⏎`
prompt for a plain range used to be `f"value ({low}-{high}):"`. The twelve
name characters (offsets 0-11) were each its own one-character parameter
with range **32-127**, so pressing `⏎` on any of them produced the
unlabelled prompt `value (32-127)` -- a range with no parameter name
attached. The fix (`f275727`) makes the twelve characters **one "Midimap
Name" row** whose `⏎` is a text prompt, and gives every range row a
**labelled** prompt of the form `"<label>: <low>-<high> (now <value>)"`,
pre-filled with the current value. The range a name character carries is
still 32-127 (`set_name` refuses a character outside it), but it is now
said as a name field, not as a bare number.

**The effect types are named, and the names are the manual's.** `emu/midimap.py`
now carries `_FX_A_NAMES` (**25** types, including "No Effect") and
`_FX_B_NAMES` (**9**, including "No Effect" and "Ring Modulate"), with a
per-type parameter table in `fx_params`. The names and their order come
from the manual's effects section -- **pp. 41-53**: the A types from the
pages through the examples at **pp. 42-52** (the `FX A Type` parameter note
in the code reads "manual pp. 41-52") and the B set at **p. 53** (the
`FX B Type` note reads "manual p. 53"). Where the manual breaks a type
down, the parameters are its; where it does not -- "Ring Modulate" and
"No Effect" -- the table is empty and `fx_params` returns the generic
fallback (`("Parm 1", -8192, 8191)`). **No parameter name is invented.**

**The name is text on the wire.** `name_of`/`set_name` read and write the
twelve words as ASCII **32-127**, pad-or-truncate to twelve; `set_name`
refuses a character outside the range, naming it. This is the same field
the manual prints as offset 0 "Midimap Name 12 chars" (pp. 233-234), now
presented as one row rather than twelve.

**The re-read was reading the wrong map.** The `r` re-read (inside the
editor) used the stored `0x46/0x47` dump while a parameter *write* edits the
**scratch** map, so editing and then re-reading looked like a revert. The
manual's Midimap Request page (**p.232**) says it: "The scratch map is
accessed by requesting MASTER settings or individual parameter requests."
The re-read (`041ee7d`, `bridge.read_scratch_params`) is now **360
Parameter Requests** -- one per parameter -- and the cost is stated in the
interface ("re-read the scratch (360 parameter requests); N did not
answer"), because there is no scratch dump message to make it cheaper. A
parameter that stays silent keeps the value on screen.

**The assumed index.** The current-midimap index comes from
`bridge.current_midimap`, which only *selecting* a midimap sets (a read does
not make a map current on the unit). With nothing selected this session the
editor treats the index as **assumed** (0) and says so -- "midimap 0
(assumed -- nothing selected this session)" -- rather than presenting a
guess as the live map. The same wave writes the **name** through twelve
parameter writes with a read-back each, as one `NameChange` record so a
single `z` restores the whole previous name.

## 24. ER-F1 — the bool sweep stopped at `device_id`; resolved for emorphed (2026-10-17)

**Source: this ledger entry, not a document.** The guard now lives in the
shared library, and this repository no longer carries the bug.

`emu/config.py` is a thin binding of `vinsynlib.config.Settings`
(`_settings = Settings(...)`); every numeric loader is delegated to it.
`vinsynlib/config.py:438` (`load_channel`) reads
`isinstance(value, bool) or not isinstance(value, int)`, so a hand-edited
`channel = true` comes back as `None` rather than `True`. `load_last_recv_port`
is string-typed (`:464`) and cannot admit a bool. `tests/test_store.py::
TestABoolIsNotANumber` (`:229-278`) walks every numeric loader and passes.

The sibling-repo sweep (ensqsqed, kwsed, p2ked, x5ded, nanosyned, rxved)
is out of this repository's scope (CLAUDE.md: do not edit siblings) and is
left to those projects' own ledgers.

## 25. The patch library: lossless import, checked reads, snapshot dry runs (2026-12-12)

The shared `vinsynlib.syxdb` store gained its third adopter. The wave added
`emu/records.py` (the native frame contract), `emu/codec.py`, `emu/syxdb.py`,
an ordered importer, a device-only capture sweep, eight `db-*` commands and
a thin screen over the shared browser. **No hardware was involved; every
statement below is derived from source, the manual's transcription or a
synthetic test.**

Four decisions are worth recording because the first drafts got them wrong:

1. **Never import through `dumps.Library`.** Its dictionaries key on
   `(kind, index)`, so a file holding two complete frames for one slot keeps
   only the last. The library importer walks frames in input order and hands
   every occurrence to the duplicate policy. A repeated slot is not
   corruption; two different bodies at one address are a fact about a file.
2. **Raw `F0` scanning is not SMF support.** A Standard MIDI File writes
   `F0`, a variable-length event size, the payload *without* its own `F7`,
   and may continue across events. A 566-byte frame wrapped in an SMF event
   is not found by the old scanner. `.mid`/`MThd` is refused with that
   sentence instead of being silently mis-read.
3. **Checksums must be checked before `Packet` strips them.**
   `messages.parse` discards the numbered reply's checksum; a width check on
   the body cannot prove transport integrity. `bridge.request` now decodes
   the raw frame for the three record commands, skips a valid late reply
   within the same deadline, refuses a malformed matching reply, and leaves
   unnumbered replies exactly as they were. `read_midimap` re-raises a
   wrong-width frame as its short-dump class, so "no card" stays one
   possible meaning rather than a diagnosis.
4. **A dry run must simulate its own inserts, on a snapshot.** Looking up
   only against the original library misses a duplicate earlier in the same
   file. Opening the real file through `SyxLibrary` can migrate it or enable
   WAL, so reports and dry runs use `Connection.backup` from a `mode=ro`
   source into a scratch file. Within that scratch store the same policy
   walk runs; no count-only loop is involved.

The capture screen is deliberately not a new UI framework. The shared
`CaptureSource` seam is synchronous, while emorphed's rule is that workers
do MIDI and the main thread does everything else. A one-shot
`StagedCaptureSource` holds the worker's frozen result; the app owns the
exchange claim, the progress modal and the cancel event; then the shared
screen's own `action_capture` performs the policy walk and insert ledger on
the main thread. Shutdown sets the cancel event before the existing
five-second worker wait, because one checked read is bounded by the bridge
timeout plus one gap.

The codec is conservative on purpose. Only the twelve-word name field is
masked for the sound digest; FX fields and hyperpreset/midimap references
still count. There is no FX-only or remap tier, and the plan's wording says
what that means: not that the unit cannot remap, only that this codec
implements no such equivalence. The shared `full` tier can match renamed
records with different full digests.

Evidence status: observed locally in files -- native numbered frames carry
data-format version `01` and the three exact widths; synthetic tests cover
repeated indices, SMF refusal, checksum/width/version/product refusals,
policy parity, snapshot immutability, thread separation, cancellation and
borrowed/owned store lifetime. **Not observed at the time:** whether
captured bodies equal a real unit's stored data, whether `PRESET_GAP` is
adequate for hyperpreset sweeps, and the unit's behaviour on versions other
than `01`. The first of those was closed by the hardware run recorded in
section 26.

## 26. The library wave on real hardware (2026-12-13)

**Source: `make test-hardware`, `morphcli db-capture`, `morphcli backup
save`, and `tools/bench_midimap_write.py`, run against one unit.** ROM
2.103, SysEx device ID 0, card fitted. The unit was initialised at the
front panel first; before that it answered nothing on any port at any
device ID, and no cause was inferred from that silence.

**The safety snapshot, and what it proves.** `db-capture` over P-RAM,
P-CARD, H-RAM, H-CARD, M-RAM and M-CARD stored 544 records -- 256 presets,
256 hyperpresets, 32 midimaps -- with no failed and no unattempted slot.
Every captured preset body was then decoded with `messages.from_words` and
compared with the 256 preset backup envelopes written by `backup save` in
the same session: **256 identical, 0 differing**. A capture is therefore
shown to carry the same words a backup carries, on this unit, for presets.
The hyperpreset and midimap bodies are covered by the same frame
validation but have no envelope to compare against, so that half remains
argued rather than compared.

**The bridge checks, against real frames.** All 544 frames passed the
`01`-only version check, the exact-width check and the checksum check the
bridge and importer now enforce. `read_preset(0)` was one 566-byte frame
with a matching checksum and 278 words; `preset_bank_request(0)` was 128
frames of 566 bytes with checksums on all 128. No 674-byte frame appeared,
so the framing question did not arise on this unit.

**Pacing.** The gap sweep answered at every gap it offers (0, 25, 50, 75,
100, 150, 250 ms) and reported no first-unanswered gap; a 544-request
capture at `PRESET_GAP` = 100 ms ran without a timeout. `PRESET_GAP` stays
labelled a guess: this says 100 ms worked, not what the minimum is, and
nothing about hyperpresets or midimaps specifically.

**The store.** `TestHardwareStore` changed midimap 0 offset 0 (45 -> 65),
stored, read back equal, restored (65 -> 45) and read back equal.
`bench_midimap_write.py --store 0` then performed the same store with a
typed second confirmation and read back **360/360** words agreeing. The
store step is no longer unexercised on hardware; persistence across a
power cycle is still the manual observation of TODO item 6.

**A finding the run did not expect.** All sixteen RAM midimaps held one
identical map, and it is not `mm.DEFAULT_WORDS`: 13 of 360 words differ,
the twelve name characters and offset 347 ("FX B Parm Vals", 0 against the
committed 1). The committed capture came from this slot family in October,
so the December init replaced it -- or the ROM's own default differs from
that capture. Either way `DEL` on this unit would write a map the unit does
not currently hold. The new name is deliberately not recorded (E-mu's
content); the question is open in `TODO.md`.

## 27. The preset send: library rows back to RAM (2026-12-13)

**Source: the manual's `Preset Data` frame shape and the family's send
pattern in `../tg500ed`.** tg500ed's library screen hands its visible rows
to a project `Sender` (`vinsynlib`'s `send_handler` seam); the handler
plans every target, takes a targeted safety copy, writes through a gated
`WriteSession` with a read-back, and keeps an inverse per write. emorphed
copies that shape with one difference: the MIDI work runs in a worker,
because this project's rule is that only workers talk to the device.

**The frame.** `messages.preset_data` mirrors `midimap_data`:
`F0 18 0C dd 01 01 nn 0n <556-byte body> cs F7`, 566 bytes, 278 words.
The command, version and address bytes are the ones the read path already
parses; the builder is the only new spelling. A frame built by it re-imports
as one whole record, which is how the builder was checked against real data.

**The fence, in the order it runs.** Plan the whole selection before any
I/O (non-preset rows, `P-ROM`/`P-CARD`, duplicate targets and overruns
refuse); read every target and save its words into
`backups/safety/pre-library-send-<random>/`; write one frame per slot,
paced by `PRESET_GAP`, and read the slot back; report only agreeing
read-backs and push one `PresetChange` per agreed write for `z`/`Z`. A
failed read or copy refuses the send with nothing written. A bare timeout
stops the sweep and names the unattempted slots. `db-send` requires
`--yes` for a live run; `--dry-run` prints the plan and opens nothing. The
app requires the armed write gate.

**Only `P-RAM`.** `P-ROM` is fixed and `P-CARD` is marked not writable, so
`bridge.send_preset` refuses both before sending. Whether the unit accepts
a card write is unmeasured; TODO item 10 holds the bench.

**The hardware proof (one slot).** RAM 0 held the factory default (identical
to ROM 0) before the run. The first 128-slot favourite bank of the user's
own file was read offline, its slot-0 body rebuilt into a one-frame `.syx`
with `preset_data`, imported into a scratch library, and sent with
`morphcli db-send --yes`. The CLI reported `sent 1, failed 0, unattempted 0`
and a safety directory. The unit's RAM 0 then read back **identical to the
file's body** and different from the factory default. The safety copy was
loaded from its envelope, checked equal to the pre-send words, sent back,
and read back equal; RAM 0 was again identical to ROM 0. So write, read-back
and the safety-copy round trip are observed on one slot; a 128-row run, a
mid-run cancel and a hardware read-back disagreement are not.

**Test leakage found and fixed.** The UI send test wrote its safety copies
into the real `backups/safety` tree (demo data). The test now points
`emu.backup.default_dir` at its temporary directory; the leaked demo
directories were removed. The app itself still writes to the real tree,
which is the point of a safety copy.

**Tests.** 25 unit tests for the frame, the bridge refusal, planning and
execution; five CLI tests (dry run writes and creates nothing, missing
`--yes` is a usage refusal, a demo send leaves a safety copy, a ROM row
refuses the selection, the source filter narrows it); two UI tests (locked
gate writes nothing; an armed send writes and `Z` restores). The suite is
702 passed, 10 skipped.

## 28. The library preview: edit-buffer load, read-back, audition (2026-12-13)

**Source: the manual's parameter ranges and the family's preview pattern.**
The Morpheus manual gives three version-1 parameter blocks on p.250 --
2048-2407 (Midimap), 8192-8469 (Preset) and 8704-8940 (Hyper) -- and Preset
Data's base is 8192 (p.229). Parameter Data and Parameter Request frames are
the two layouts on p.234; Parameter Data carries no acknowledgement, so the
unit's own read-back is the only evidence a word took. `emu/params.py` holds
those counts, derived from the inclusive endpoints and checked against
`records.WORD_COUNT`: preset 278, hyperpreset 237, midimap 360.

The phrase and the note-off discipline are corroboration, not protocol
authority. `../tg500ed/tg500ed/screens/library_send.py` and
`../rxved/xv/bridge.py` use the same four-note arpeggio, velocity 96, 0.15 s
hold and 0.02 s gap; `../ensqsqed/sq/bridge.py` adds the explicit per-note
note-off and Controller 123 (All Notes Off) in a `finally`. The pattern was
transcribed and adapted; it was not copied as a protocol source and proves
nothing about this instrument.

**The design.** `l` reads the row under the cursor, validates the whole body
before any device exchange (`preview.plan`), and loads its 278 words into the
live preset edit buffer with Parameter Data. It then reads every attempted
word back with Parameter Requests and reports **verified** only when all
agree, **mismatch** with the differing offsets otherwise, and **refused** or
**failed** with the reason. The buffer is the live one a front-panel edit
lands in, not a stored slot, and nothing is stored. The cost is stated
plainly: 278 writes, which get no reply, plus 278 reads, each a round trip; the
pacing constant between writes is a guess pending the bench. The reads start
with one parameter and then go in batches of eight, stopping at the first
batch with a silent word, so a unit that is off costs one timeout rather than
278.

**Snapshot and restore on close.** Before the first preview of a session the
adapter reads the whole edit buffer (`preview.snapshot`) and writes those
words into `backups/safety/pre-library-preview-*` through
`backup.save_preset`. A failed snapshot or safety copy refuses the preview
with "nothing was written". The session keeps the pre-library words, not the
last preview's words, so repeated previews restore what was there before the
library opened. The restore runs when the library closes and is itself
written and read back. It is a write, so it is behind the gate: a locked gate
refuses it, and the status says the buffer was not restored. A busy exchange or
a failed read-back defers it as well. In every case the session keeps the
original words, reopening the library reuses them, and the next close retries.
Quitting restores too (`action_quit`, after the cancelled workers have been
waited for): the same gated, read-back write, run in the restore worker and
awaited, so it also covers a quit with the library still open and a load that a
quit cancelled partway. The restore worker returns its problems instead of
writing the status bar there, because the library screen may be on top. A
locked gate, a busy exchange or a failed read-back is printed to stderr by
`main` once the terminal is handed back, with the safety directory, since the
interface that would have said it is gone.

**The gate.** `w` must be armed. The application checks it in
`request_library_preview` and the adapter checks it again in
`EmuLibraryPreviewer.preview`; a locked gate refuses before a byte is sent.

**Presets only.** `preview._numbers` accepts only `banks.Kind.PRESET`;
hyperpreset (8704-8940) and midimap (the 2048-2407 scratch map) are refused
with a sentence. The midimap is a special case, not an omission: it is not an
audible object and loading it reroutes channels, so it is deferred with the
hyperpreset. Neither is in this version.

**Compare Mode.** Master parameter 326 (p.250, range 0-1) is read once per
session. When it reads as On, a verified verdict carries the warning that
SysEx edits may not be heard outside the Preset menu. The read is advisory: a
refused read is treated as "off" and changes no evidence.

**Auto-preview deferred.** `a` would load the highlighted row when the cursor
rests, which sends MIDI on cursor movement, against the cursor-silence
contract. It stays refused with that sentence. TODO item 11 is the revisit;
if it is ever allowed it will be a named exception with its own carve-out,
not a quiet toggle.

**The two-file ledger.** The bench questions are TODO item 12; this entry is
how the design was derived. Item 11 records the auto-preview decision. When
the bench runs, its observations go into those items and a new resolution
entry, not into the code as assertions.

**Evidence status: synthetic only, bench required.** The preview is
transcribed from the manual and exercised by synthetic tests: the parameter
arithmetic, the plan's whole-body refusal, the snapshot's refusal of a
partial read, the read-back mismatch path, the gate, the restore-on-close,
and the audition's note-off/CC 123 `finally`. A passing suite here proves
internal consistency, not the unit. `tools/bench_preview.py` is the
human-attended step -- it refuses without `--yes`, snapshots, loads one
record, reads it back, optionally auditions, restores, and prints timings --
and **no agent runs it**. Until it does, the preview is synthetic and is
described that way everywhere.

## 29. Standard MIDI files, and `db-file-send` (2026-12-13)

**Source: the MIDI 1.0 file format, and `tg500ed send` for the shape.**

`.mid` files are now a library source. The reason they used to be refused is
still true -- a SysEx event carries a variable-length size after `F0`, may be
continued by a later `F7` event, and may sit inside an `F7` escape event --
so raw `F0` ... `F7` scanning would manufacture records. `emu/smf.py`
therefore walks the file: header chunk, then each `MTrk`, stepping over
delta times, meta events, channel messages (with running status) and system
common bytes, and assembling SysEx from `F0`/`F7` events. What it returns is
the same complete messages a raw stream would have carried, which
`emu.importer` then hands to the one splitter and one record decoder the
other formats use. A truncated track keeps the frames found before the
damage and gets an issue; an unterminated SysEx is dropped with an issue
naming it; a file with no SysEx says so.

Content decides the format, as before: `MThd` at the start means an SMF even
under a `.syx` name, and a `.mid` suffix over bytes that do not start with
`MThd` is refused with that sentence. The picker lists `.mid`/`.midi` among
its priority suffixes.

`morphcli db-file-send FILE` is the second half of `db-import` and this
project's spelling of `tg500ed send`: read the file, keep its preset
records (reporting how many non-preset records were skipped), plan the whole
selection, print it, and -- behind `--yes` -- write through
`emu.presetsend.execute`, exactly as `db-send` and `i` do: read every
target, safety-copy it, write, read back, report only agreement. A record
whose provenance is ROM or the card is refused; `--slot N` places the file's
presets from slot N and is the documented way to copy a ROM-sourced dump
onto RAM. `--dry-run` prints the plan and opens nothing.

**The run's report is a modal, not a line.** The shared library screen's
walk already collects every decision (`run.skipped`, `run.asked`) but closed
with one sentence, so "skipped 12" was the whole of what a user could see.
Two additive seams in vinsynlib change that: `Skip` now carries `row` (the
incoming record the decision dropped, when the walk has it — `apply_policy`
alone does not), and `LibraryScreen.report_import_run(run, verb=, inserted=,
stopped=, tail=)` is a no-op hook called once per finished run. emorphed
overrides the hook to push a `ReportScreen` listing the counts and each
skipped program with its reason. Every finished run reports, including one
that skipped nothing: the first cut suppressed the modal on a clean run, and
that read as "no report at all" to a user whose imports simply had no
duplicates — a report that appears only sometimes cannot be relied on. The
alternative — re-walking the rows in emorphed to rebuild the
ledger — would have duplicated the policy engine and the insert chain, which
is exactly what the shared screen exists to prevent.

**Released 2026-12-13, in vinsynlib 0.6.1.** Both seams are in the published
sdist and wheel (`Skip.row`, `LibraryScreen.report_import_run`), emorphed's
pin is `vinsynlib>=0.6.1`, and the report tests were run with 0.6.1 installed
into a scratch directory ahead of the checkout on `sys.path`, so the modal is
verified against the release rather than against the working copy it was
written in.

**Evidence status: synthetic.** 128 records were read from one real `.mid`
during development, and the importer and CLI tests build their files byte by
byte; no unit was driven. The file send reuses the path proved on one slot on
2026-12-13, but a multi-slot sweep is TODO item 13.

## 30. The preview's finish marker, its modal, and the menu that cannot be read (2026-12-14)

**Source: the Morpheus Operation Manual pp.26, 227, 229, 234 and 250; the
preview code as it stood after §28.**

**Can the host ask which menu the unit is showing?** No documented command
does. The Command Summary (p.227) is requests and data for presets,
parameters, tuning tables, program maps, master settings, version,
configuration, instrument/filter/effect lists, names, hyperpresets and
midimaps. Configuration Data (p.238) reports counts; Master Settings Data
(pp.235-236) reports global parameters and the scratch midimap. None
carries the display or menu. Compare Mode is master parameter 326 (p.250),
and p.26 says edits "will not be heard except when the Preset menu is
enabled" when it is On -- but the menu itself is unreadable. The interface
therefore says that it cannot check, rather than presenting a guess as the
live menu. TODO item 12's B10 records the same finding for the bench.

**The name is the finish marker.** A record's name is its first twelve
words; p.229's layout starts with it. The load now writes offsets 12-277
first and reads them back, then -- only if every sound word agreed -- writes
the name and reads it back. A user watching the LCD sees the name change at
the end of the load. The read-back of the name is twelve small frames after
the last character, not another full sweep. A load whose sound read-back
disagreed is not renamed, so the LCD does not claim a load the unit did not
take. Whether the Morpheus repaints its name on a Parameter Data write is
unmeasured; that is B4.

**The transfer is modal.** The preview runs in the application's worker, and
the worker now reports a phase and a word count on the main thread. A
`PreviewProgressScreen` owns the keyboard for the exchange: every key is
stopped, so a second `l` or a cursor move cannot reach the library beneath
it. `esc`/`q` set the worker's own cancel event; the snapshot refuses with
"nothing was written" and the load reports the prefix it sent and read back.
The Compare caveat is read **before** the snapshot and put in the dialog, so
it is visible during the transfer rather than only in the verdict.

**The speed.** The reads were sleeping `PARAM_GAP` between one Parameter
Request and the next, but the next request was already waiting for the
previous reply; the sleep only added latency. The bridge now sends each
request as soon as the previous answer arrives, with no extra gap. Writes
still need pacing, so they go in bursts of eight with `PARAM_GAP` between
bursts: eight twelve-byte Parameter Data frames are 96 bytes, inside the
566-byte Preset Data frame the unit already receives without an inter-byte
pause (p.229). The read-back remains the evidence; a dropped frame shows as
a mismatch. Both numbers are still the old guess and stay labelled as one
(B5) -- the 2026-12-13 bench measured a gap sweep for *preset reads*, not
for parameter writes.

**PC / LSB / MSB, and `s` in the browser.** The slot table now carries
`PC`, `LSB` and `MSB` beside the index. `PC` is `Slot.program_change`, the
program number only under the default Program Map; the detail line says so.
`LSB` is the measured Bank Select table (`emu/banks.py`), and `MSB` is the
controller-0 byte the sequence holds at zero. A midimap has none of them and
shows blanks. The main browser's `s` sends one file through
the same plan, confirmation, safety copy and read-back as `db-file-send`;
the library screen keeps `s` as its sort key, so the two cannot collide.

**Evidence status: synthetic.** Every path above is exercised by the
synthetic tests; `tools/bench_preview.py` is still unrun and no agent may
run it. The name repaint, the burst tolerance, the packet delay's effect on
read-back time and the menu question are all TODO item 12.

## 31. The library load mapping: names first, bodies only for targets (2026-12-14)

**Source: rxved's load mapping (`0ac6c44`, `e538909`, `dfe9ece`, `32610c3`,
`d13e4e2`, `09952c2`), the Morpheus manual pp.227/229/234/250, and the
existing `emu.presetsend`.**

**The flow.** `i` in the library no longer plans own-slot targets. It reads
the P-RAM names first -- one Preset List Request, the instrument's whole
list in one silent exchange (p.227) -- and opens a two-pane mapping: source
rows on the left (`#`, `name`, `target`, `state`), P-RAM `000`-`127` on the
right with their current names. The state is name-based: `overwrite` in bold
red for a slot holding a real program, `write` for empty or `INIT ...`,
`refused` for a bad body, an out-of-range slot or a duplicate assignment.
This is a warning, not the safety decision.

**Why names first, bodies later.** A whole P-RAM body snapshot is 128
566-byte dumps; the names are one reply. The mapping needs names to show
what each slot holds, but only the assigned slots need bodies -- for the
identical check and the fence's exact `replaces`. So the target bodies are
read after `ctrl+s`, only for the mapped slots. A failed, cancelled or
incomplete target read refuses the whole load; an identical body is skipped.
The mapping opens for every visible row; only assigned rows are written.
`A` fills the free slots in order and leaves any rows past 128 unassigned,
so a large library can be cherry-picked without pre-filtering.

**The fence and the write.** The fence names every destination and the
program it replaces, counts the real programs that will be lost, and uses
arm-then-fire (`a`, then `w`); opening and arming send nothing, and a stray
key disarms. The write is the existing `presetsend.execute`: each target is
read and safety-copied first, written, and read back; only agreement is
reported and leaves a `PresetChange` for `z`/`Z`. The target carries the
name and body the fence showed; `execute`'s safety read compares both, so a
slot changed on the unit since the fence refuses the whole send before any
write. That is rxved's re-plan-under-the-fence property, kept without a
second full plan.

**The CLI is unchanged.** `db-send` still plans each row to its own
provenance slot and refuses duplicate targets; `db-file-send` and the main
browser's `s` still send one file. The mapping is the TUI's explicit way to
place many rows that share a source slot.

**Evidence status: synthetic.** The mapping, the names, the target read, the
fence and the change check are covered by synthetic tests; the only
hardware evidence for a preset write remains the one-slot send of
2026-12-13. The flow's bench questions are TODO item 14.

## 32. A file from another region is mapped, not refused

**Source: a user's own multi-region dump, read offline.**

**The observation.** One `.syx` file held **384 preset records**: 128
from `P-RAM`, 128 from `P-ROM` and 128 from `P-CARD`, in that order,
with no reader issues. `emu/importer.py` reads such a file losslessly
and each preset record carries the source region it came from, in
first-appearance order. Only counts are recorded here; no preset,
instrument or file name is.

**The failure.** Own-slot planning refused the file at its first
`P-ROM` record, because `P-ROM` and `P-CARD` are not destinations.
Forcing a start slot instead overran P-RAM: 384 records placed from
any start pass slot 127. Neither spelling could send what the file
actually held.

**The decision.** The browser's `s` keeps the existing own-slot
confirmation path when every preset record is `P-RAM` and the plan
is valid. Otherwise it opens a **source choice** first -- one row
per source region, `"<REGION> — <count> preset(s)"`, in
first-appearance order, from a modal list; the choice reads nothing
from the unit and writes nothing. The chosen region's records then
go through the existing P-RAM load mapping (§31): P-RAM names first
(one Preset List Request; a failed or shorter-than-128 list opens no
mapping), the two-pane mapping screen, only the mapped target
bodies read, the arm-then-fire fence (`a`, then `w`), and
`emu.presetsend.execute` -- per-target read, safety copy, write,
read-back, `PresetChange` for `z`. Source rows show their
provenance as `"<REGION> <number:03d>"` (for example `P-ROM 000`,
`P-CARD 000`): the display number within its own region, never a
P-RAM destination and never a program change. The gate is checked
before the file picker, before the source choice, before the target
read and again at the fence. `morphcli db-file-send` is unchanged:
own-slot placement, refusal of `P-ROM`/`P-CARD` provenance, and
`--slot N` placing the file's presets in P-RAM from N. ROM and card
are provenance, never destinations; a copied record lands in a
P-RAM slot the user assigned. No new protocol message, no card
write, no select, no audition, and no hyperpreset or midimap write
follows from this.

**Why the pre-assignment stops at 128.** The mapping opens with the
whole source bank already proposed when the region has 128 records
or fewer: record *i* of the group is proposed for P-RAM slot *i*,
and the user can unassign (`u`), reassign, or accept. A region with
more than 128 records opens with nothing assigned; the user maps a
subset, `A` fills the free slots in order, and only assigned rows
are written. Capping the proposal at the 128 slots P-RAM actually
has means the mapping never silently truncates a bank: what is not
assigned is visibly unassigned, not dropped.

**Evidence status: synthetic, bench open.** The source choice, the
whole-bank pre-assignment, the >128 unassigned case and the mapped
file send are transcribed and exercised synthetically; no unit has
been driven through them. The only hardware evidence for a preset
write remains the one-slot send of 2026-12-13. The bench questions
are TODO item 14.

## 33. H-RAM hyperpreset write path — transcribed, synthetic/unverified (bench open)

**Source: this codebase (synthetic) + an implementation-derived Edisyn
cross-check. No hardware confirmation.** A Hyperpreset Data send path for
`H-RAM` exists in code, but it has **not** been run against a Morpheus and
must not be described as verified, confirmed or working.

**Frame facts (transcribed, implementation-derived).**
`emu/messages.py` `hyperpreset_data` (docstring, `emu/messages.py:690`) builds
`F0 18 0C dd 45 01 nn 0n ... cs F7`: command `0x45`
(`Command.HYPERPRESET_DATA`), version byte `0x01`, fourteen-bit number
low-seven-first, then the 237-word (474-byte) body encoded by `to_words`
(each signed fourteen-bit word low-seven-first), then the low-seven-bits
checksum of the body bytes (`checksum`), then `F7`. The body width is
`HYPERPRESET_WORDS == 237` (`messages.HYPERPRESET_WORDS`;
`Command.SIZES[HYPERPRESET_DATA] == 2 + 2 * HYPERPRESET_WORDS == 476`).
The docstring records the derivation as "derived from the Edisyn cross-check
and this module's existing parser (`Command.SIZES` / `_NUMBERED`), not
verified against hardware". This is an **implementation-derived cross-check**
(frame shape/fields compared as a reference); **no Edisyn code was copied**
into this project and the Apache-2.0/GPL-2.0 boundary noted in §8 remains
respected. The frame is therefore transcribed and internally consistent with
the parser, not confirmed by a unit.

**Write boundary (code, fail-closed).** `emu/bridge.py` `send_hyperpreset`
accepts only index 0-127 and refuses any index whose region is not
`H-RAM` / not writable before a byte is sent (`banks.region_for` plus an
explicit `H-RAM` writable check); it also refuses a body whose width is
not 237 or whose words are not representable. `emu/hypersend.py` plans the
whole selection first (non-hyperpreset row / unwritable region / duplicate
target / overrun refuses before any request), reads and safety-copies every
target before the first write, writes then reads back, and reports only
all-237-word agreement as sent. Unlike the preset sweep it stops at the
first uncertain write (`uncertain` + `unattempted`) because a slot's state
is unknown after a failed/uncertain read-back. `H-CARD` is source-only and
is never a write target.

**Bench (open evidence, human-run only).** `tools/bench_hyperpreset_write.py`
is the one-slot proof: it reads H-RAM `--index` (0-127 only), saves a
backup, writes a replacement body, reads back and compares all 237 words,
then restores the original and reads back again. It requires `--yes` and a
TTY, refuses H-CARD/non-range indices and malformed bodies, and is not run
by agents. **No run has been recorded.** The bench remains the open evidence
item until a human records results; until then the path stays
synthetic/unverified and no hardware support is claimed.
