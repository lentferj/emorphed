# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The ``db-*`` command line: paths, policies, and no accidental writes."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

import library_fixtures as fx
import pytest

from emorphed.cli import main
from emu import banks
from emu import bridge as bridge_mod
from emu import favorites as favmod
from emu import syxdb as libdb


def write_syx(path: Path, *frames: bytes) -> Path:
    path.write_bytes(b"".join(frames))
    return path


def two_presets(path: Path) -> Path:
    return write_syx(
        path,
        fx.frame_for(banks.Kind.PRESET, 0, name="Alpha"),
        fx.frame_for(banks.Kind.PRESET, 0, name="Beta"),
        fx.frame_for(banks.Kind.HYPERPRESET, 0, name="Hyper"),
    )


def rows(path: Path) -> list[Any]:
    store = libdb.store(str(path))
    try:
        return store.list_records()
    finally:
        store.close()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestArgumentPlacement:
    def test_db_is_accepted_after_the_subcommand(self, tmp_path: Path) -> None:
        assert main(["db-list", "--db", str(tmp_path / "x.db")]) == 0

    def test_db_before_the_subcommand_is_an_argparse_error(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(SystemExit):
            main(["--db", str(tmp_path / "x.db"), "db-list"])

    def test_a_global_flag_stays_before_the_subcommand(
        self, tmp_path: Path
    ) -> None:
        code = main(
            [
                "--demo",
                "db-capture",
                "--db",
                str(tmp_path / "x.db"),
                "--region",
                "M-RAM",
                "--slot",
                "0",
            ]
        )
        assert code == 0
        assert [row.name for row in rows(tmp_path / "x.db")] == [
            "Demo Midimap"
        ]


class TestFileSend:
    """`db-file-send`: a file's presets straight to the unit's RAM."""

    def _file(
        self, tmp_path: Path, *frames: bytes, name: str = "in.syx"
    ) -> str:
        path = tmp_path / name
        path.write_bytes(b"".join(frames))
        return str(path)

    def test_a_dry_run_plans_every_preset_and_writes_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = self._file(
            tmp_path,
            fx.frame_for(banks.Kind.PRESET, 3, name="Alpha"),
            fx.frame_for(banks.Kind.PRESET, 9, name="Beta"),
        )
        assert main(["db-file-send", source, "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "2 preset(s)" in out
        assert "preset 003" in out and "preset 009" in out
        assert "would write 2 preset(s); nothing sent" in out

    def test_a_midi_file_is_a_source_like_a_syx_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        frame = fx.frame_for(banks.Kind.PRESET, 12, name="InSong")
        body = frame[1:]  # F0 ... F7, as the event's payload
        track = (
            b"\x00\xf0"
            + bytes([(len(body) >> 7) | 0x80, len(body) & 0x7F])
            + body
            + b"\x00\xff\x2f\x00"
        )
        source = tmp_path / "song.mid"
        source.write_bytes(
            b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60"
            + b"MTrk"
            + len(track).to_bytes(4, "big")
            + track
        )
        assert main(["db-file-send", str(source), "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "mid, 1 record(s), 1 preset(s)" in out
        assert "preset 012" in out

    def test_it_is_refused_without_yes(self, tmp_path: Path) -> None:
        source = self._file(
            tmp_path, fx.frame_for(banks.Kind.PRESET, 0, name="Alpha")
        )
        assert main(["db-file-send", source]) == 2  # noqa: PLR2004

    def test_a_demo_send_writes_and_leaves_a_safety_copy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        source = self._file(
            tmp_path, fx.frame_for(banks.Kind.PRESET, 5, name="Alpha")
        )
        assert main(["--demo", "db-file-send", source, "--yes"]) == 0
        assert list((tmp_path / "safety").iterdir())

    def test_non_preset_records_are_named_and_skipped(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = self._file(
            tmp_path,
            fx.frame_for(banks.Kind.PRESET, 1, name="Alpha"),
            fx.frame_for(banks.Kind.HYPERPRESET, 0, name="Stack"),
        )
        assert main(["db-file-send", source, "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "1 non-preset record(s) skipped" in out
        assert "preset 001" in out

    def test_an_explicit_slot_places_the_file_from_there(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = self._file(
            tmp_path,
            fx.frame_for(banks.Kind.PRESET, 100, name="Alpha"),
            fx.frame_for(banks.Kind.PRESET, 101, name="Beta"),
        )
        assert main(["db-file-send", source, "--slot", "20", "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "preset 020" in out and "preset 021" in out

    def test_a_rom_record_refuses_the_selection(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = self._file(
            tmp_path,
            fx.frame_for(banks.Kind.PRESET, 0, name="Alpha"),
            fx.frame_for(banks.Kind.PRESET, 128, name="Fixed"),
        )
        assert main(["db-file-send", source, "--dry-run"]) == 1
        err = capsys.readouterr().err
        assert "not writable" in err and "nothing sent" in err

    def test_a_file_with_no_presets_says_so(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = self._file(
            tmp_path, fx.frame_for(banks.Kind.MIDIMAP, 0, name="Map")
        )
        assert main(["db-file-send", source, "--dry-run"]) == 1
        err = capsys.readouterr().err
        assert "no preset records" in err


class TestImport:
    def test_repeated_slots_are_two_rows(self, tmp_path: Path) -> None:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        got = rows(target)
        assert [(row.kind, row.source_slot) for row in got] == [
            ("preset", 0),
            ("preset", 0),
            ("hyperpreset", 0),
        ]
        assert {row.source_path for row in got} == {str(source)}

    def test_dry_run_creates_no_library(self, tmp_path: Path) -> None:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert (
            main(["db-import", str(source), "--db", str(target), "--dry-run"])
            == 0
        )
        assert not target.exists()

    def test_dry_run_leaves_an_existing_library_byte_identical(
        self, tmp_path: Path
    ) -> None:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        before = digest(target)
        assert (
            main(
                [
                    "db-import",
                    str(source),
                    "--db",
                    str(target),
                    "--dry-run",
                    "--discard-full",
                ]
            )
            == 0
        )
        assert digest(target) == before

    def test_discard_full_skips_a_sound_duplicate(
        self, tmp_path: Path
    ) -> None:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "db-import",
                    str(source),
                    "--db",
                    str(target),
                    "--discard-full",
                ]
            )
            == 0
        )
        # Alpha and Beta have the same sound (only the name differs), so the
        # second is skipped under discard-full.
        assert [row.name for row in rows(target)] == ["Alpha", "Hyper"]

    def test_kind_filters_before_the_target_is_opened(
        self, tmp_path: Path
    ) -> None:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "db-import",
                    str(source),
                    "--db",
                    str(target),
                    "--kind",
                    "hyperpreset",
                ]
            )
            == 0
        )
        assert [row.name for row in rows(target)] == ["Hyper"]

    def test_no_record_of_the_requested_kind_is_a_failure(
        self, tmp_path: Path
    ) -> None:
        source = write_syx(
            tmp_path / "in.syx",
            fx.frame_for(banks.Kind.PRESET, 0, name="Alpha"),
        )
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "db-import",
                    str(source),
                    "--db",
                    str(target),
                    "--kind",
                    "midimap",
                ]
            )
            == 1
        )
        assert not target.exists()

    def test_bad_input_creates_no_library(self, tmp_path: Path) -> None:
        source = tmp_path / "bad.syx"
        source.write_bytes(b"\x00not sysex")
        target = tmp_path / "lib.db"
        with pytest.raises(SystemExit):
            main(["db-import", str(source), "--db", str(target)])
        assert not target.exists()

    def test_a_foreign_default_library_is_refused_without_opening_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No ``--db`` must check the conventional path too.

        Opening the real library for writing first would migrate it and
        leave it in WAL mode before the compatibility check could refuse it,
        so the file is compared byte for byte afterwards.
        """
        default = tmp_path / "default-library.db"
        store = libdb.store(str(default))
        try:
            store.insert_record(
                fx.body_for(banks.Kind.PRESET, "Alpha"),
                kind=banks.Kind.PRESET,
                source_kind="syx",
            )
        finally:
            store.close()
        # A row of a kind this build cannot read: the compatibility check
        # refuses the file, which is exactly what must happen before the
        # library is opened for writing.
        raw = sqlite3.connect(default)
        try:
            with raw:
                raw.execute("UPDATE records SET kind = 'bogus'")
        finally:
            raw.close()
        before = digest(default)
        monkeypatch.setattr("emu.syxdb.default_path", lambda: str(default))
        source = two_presets(tmp_path / "in.syx")
        assert main(["db-import", str(source)]) == 1
        assert digest(default) == before

    def test_a_standard_midi_file_is_imported(self, tmp_path: Path) -> None:
        # A real SMF event: F0, a VLQ length, then the payload. The body
        # itself carries no leading F0 and no trailing F7; the event does.
        source = tmp_path / "song.mid"
        frame = fx.frame_for(banks.Kind.PRESET, 0, name="Alpha")
        # The event's payload ends the SysEx: the F7 belongs to the message,
        # so it is counted in the length rather than left as a stray byte.
        payload = frame[1:]
        track = (
            b"\x00\xf0"
            # A variable-length quantity: the high bit says "another byte
            # follows", so 557 is 0x84 0x2D.
            + bytes([(len(payload) >> 7) | 0x80, len(payload) & 0x7F])
            + payload
            + b"\x00\xff\x2f\x00"
        )
        source.write_bytes(
            b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60"
            + b"MTrk"
            + len(track).to_bytes(4, "big")
            + track
        )
        target = tmp_path / "lib.db"
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        with libdb.store(str(target)) as store:
            rows = store.list_records()
        assert [row.kind for row in rows] == [banks.Kind.PRESET]
        assert rows[0].record == frame[8:-2]

    def test_a_bad_frame_beside_a_good_one_is_reported_but_kept(
        self, tmp_path: Path
    ) -> None:
        good = fx.frame_for(banks.Kind.PRESET, 1, name="Good")
        bad = bytearray(fx.frame_for(banks.Kind.PRESET, 2, name="Bad"))
        bad[-2] ^= 0x01
        source = write_syx(tmp_path / "in.syx", bytes(bad), good)
        target = tmp_path / "lib.db"
        # 1, not 0: the valid record is kept, but a frame was lost, and the
        # exit code is the only signal a script gets of that.
        assert main(["db-import", str(source), "--db", str(target)]) == 1
        assert [row.name for row in rows(target)] == ["Good"]

    def test_a_fully_rolled_back_transaction_is_a_failure(
        self, tmp_path: Path
    ) -> None:
        """A transaction that never commits must not read as success.

        Stands in for a disk-full or locked-database failure mid-insert: a
        store with a trigger that always refuses the write.
        """
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        libdb.store(str(target)).close()
        with sqlite3.connect(target) as conn:
            conn.execute(
                "CREATE TRIGGER forbid_insert BEFORE INSERT ON records "
                "BEGIN SELECT RAISE(FAIL, 'disk full'); END"
            )
        assert main(["db-import", str(source), "--db", str(target)]) == 1
        assert rows(target) == []


class TestListingAndAnnotations:
    def _library(self, tmp_path: Path) -> Path:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        return target

    def test_a_missing_target_lists_empty_without_creating_it(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "absent.db"
        assert main(["db-list", "--db", str(target)]) == 0
        assert not target.exists()

    def test_filters_are_applied(self, tmp_path: Path) -> None:
        target = self._library(tmp_path)
        assert (
            main(
                [
                    "db-list",
                    "--db",
                    str(target),
                    "--kind",
                    "preset",
                    "--search",
                    "^Alpha$",
                ]
            )
            == 0
        )

    def test_annotations_land_on_the_named_row(self, tmp_path: Path) -> None:
        target = self._library(tmp_path)
        first = rows(target)[0].id
        assert main(["db-rate", str(first), "4", "--db", str(target)]) == 0
        assert main(["db-tag", str(first), "warm", "--db", str(target)]) == 0
        assert main(["db-note", str(first), "note", "--db", str(target)]) == 0
        assert main(["db-fav", str(first), "--db", str(target)]) == 0
        row = rows(target)[0]
        assert (row.rating, row.tags, row.note, row.favourite) == (
            4,
            "warm",
            "note",
            True,
        )

    def test_an_annotation_on_a_missing_id_is_an_error(
        self, tmp_path: Path
    ) -> None:
        target = self._library(tmp_path)
        with pytest.raises(SystemExit):
            main(["db-rate", "9999", "3", "--db", str(target)])

    def test_a_file_that_is_not_a_database_is_an_error_not_a_traceback(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "not.db"
        target.write_text("this is not sqlite")
        with pytest.raises(SystemExit):
            main(["db-list", "--db", str(target)])

    def test_an_annotation_on_a_missing_library_is_an_error(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(SystemExit):
            main(["db-rate", "1", "3", "--db", str(tmp_path / "absent.db")])

    def test_an_out_of_range_rating_is_a_usage_error(
        self, tmp_path: Path
    ) -> None:
        target = self._library(tmp_path)
        assert main(["db-rate", "1", "6", "--db", str(target)]) == 2  # noqa: PLR2004


class TestDedupe:
    def _library(self, tmp_path: Path) -> Path:
        source = two_presets(tmp_path / "in.syx")
        target = tmp_path / "lib.db"
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        return target

    def test_report_changes_nothing(self, tmp_path: Path) -> None:
        target = self._library(tmp_path)
        before = digest(target)
        assert main(["db-dedupe", "--db", str(target), "--report"]) == 0
        assert digest(target) == before
        assert len(rows(target)) == 3  # noqa: PLR2004

    def test_discard_merges_annotations_and_deletes_the_duplicate(
        self, tmp_path: Path
    ) -> None:
        target = self._library(tmp_path)
        first, second = rows(target)[0], rows(target)[1]
        assert main(["db-fav", str(second.id), "--db", str(target)]) == 0
        assert main(["db-dedupe", "--db", str(target), "--discard"]) == 0
        survivors = {row.id: row for row in rows(target)}
        # The favourite is the survivor; the merge deletes the other row
        # and does not move the body or its digests.
        assert first.id not in survivors
        assert survivors[second.id].favourite

    def test_discard_is_a_failure_when_a_row_cannot_be_removed(
        self, tmp_path: Path
    ) -> None:
        target = self._library(tmp_path)
        survivor, blocked = rows(target)[0], rows(target)[1]
        with sqlite3.connect(target) as conn:
            conn.execute(
                "CREATE TRIGGER forbid_delete BEFORE DELETE ON records "
                f"WHEN OLD.id = {blocked.id} "
                "BEGIN SELECT RAISE(FAIL, 'blocked row'); END"
            )
        assert main(["db-dedupe", "--db", str(target), "--discard"]) == 1
        # The blocked row is still there; the command did not silently
        # report the group as cleaned.
        remaining = {row.id for row in rows(target)}
        assert {survivor.id, blocked.id} <= remaining


class TestCapture:
    def test_demo_capture_stores_a_stored_midimap(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "--demo",
                    "db-capture",
                    "--db",
                    str(target),
                    "--region",
                    "M-RAM",
                    "--slot",
                    "0",
                ]
            )
            == 0
        )
        got = rows(target)
        assert [(row.kind, row.source_kind) for row in got] == [
            ("midimap", "device")
        ]

    def test_slot_annotations_are_copied_not_linked(
        self, tmp_path: Path
    ) -> None:
        favourites = tmp_path / "favorites.db"
        favourites_store = favmod.Favorites(str(favourites))
        try:
            favourites_store.add(
                "M-RAM", 0, name="label", rating=5, tags="t", note="n"
            )
        finally:
            favourites_store.close()
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "--favorites",
                    str(favourites),
                    "--demo",
                    "db-capture",
                    "--db",
                    str(target),
                    "--region",
                    "M-RAM",
                    "--slot",
                    "0",
                ]
            )
            == 0
        )
        row = rows(target)[0]
        assert (row.favourite, row.rating, row.tags, row.note) == (
            True,
            5,
            "t",
            "n",
        )

    def test_a_dormant_annotation_is_copied_without_refavouriting(
        self, tmp_path: Path
    ) -> None:
        favourites = tmp_path / "favorites.db"
        favourites_store = favmod.Favorites(str(favourites))
        try:
            favourites_store.add(
                "M-RAM", 0, name="label", rating=4, tags="x", note="y"
            )
            # Un-favouriting keeps the metadata as a dormant row; the
            # capture must copy it without claiming the slot is favourite.
            favourites_store.remove("M-RAM", 0)
        finally:
            favourites_store.close()
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "--favorites",
                    str(favourites),
                    "--demo",
                    "db-capture",
                    "--db",
                    str(target),
                    "--region",
                    "M-RAM",
                    "--slot",
                    "0",
                ]
            )
            == 0
        )
        row = rows(target)[0]
        assert (row.favourite, row.rating, row.tags, row.note) == (
            False,
            4,
            "x",
            "y",
        )

    def test_a_demo_without_an_explicit_favourites_file_copies_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        default = tmp_path / "default-favorites.db"
        annotated = favmod.Favorites(str(default))
        try:
            annotated.add("M-RAM", 0, name="real", rating=5, tags="t")
        finally:
            annotated.close()
        monkeypatch.setattr("emu.favorites.default_path", lambda: str(default))
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "--demo",
                    "db-capture",
                    "--db",
                    str(target),
                    "--region",
                    "M-RAM",
                    "--slot",
                    "0",
                ]
            )
            == 0
        )
        row = rows(target)[0]
        assert (row.favourite, row.rating, row.tags) == (False, 0, "")

    def test_a_demo_capture_with_no_explicit_db_never_touches_the_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An unnamed ``--db`` in ``--demo`` must resolve to memory.

        Otherwise an invented sweep would land in the user's real,
        persistent library the next time ``morphcli`` is run for real
        against the same default path.
        """
        default = tmp_path / "default-library.db"
        monkeypatch.setattr("emu.syxdb.default_path", lambda: str(default))
        assert (
            main(
                [
                    "--demo",
                    "db-capture",
                    "--region",
                    "M-RAM",
                    "--slot",
                    "0",
                ]
            )
            == 0
        )
        assert not default.exists()

    def test_a_bad_slot_is_refused_before_the_device(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "lib.db"
        assert (
            main(
                [
                    "--demo",
                    "db-capture",
                    "--db",
                    str(target),
                    "--region",
                    "M-RAM",
                    "--slot",
                    "99",
                ]
            )
            == 2  # noqa: PLR2004
        )
        assert not target.exists()


class TestSend:
    """``db-send``: plan from the library, write through the safety fence."""

    def _library(self, tmp_path: Path) -> Path:
        target = tmp_path / "lib.db"
        source = write_syx(
            tmp_path / "in.syx",
            fx.frame_for(banks.Kind.PRESET, 0, name="Alpha"),
            fx.frame_for(banks.Kind.PRESET, 1, name="Beta"),
        )
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        return target

    def test_a_dry_run_names_the_plan_and_writes_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        target = self._library(tmp_path)
        before = digest(target)
        assert main(["db-send", "--db", str(target), "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "would write 2 preset(s)" in out
        assert digest(target) == before
        assert not (tmp_path / "safety").exists()

    def test_a_row_keeps_its_stored_slot(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The target is the row's own slot, not a sequential allocation."""
        target = tmp_path / "lib.db"
        source = write_syx(
            tmp_path / "in.syx",
            fx.frame_for(banks.Kind.PRESET, 73, name="Sparse"),
        )
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        assert main(["db-send", "--db", str(target), "--dry-run"]) == 0
        assert "would write preset 073" in capsys.readouterr().out

    def test_it_is_refused_without_yes(self, tmp_path: Path) -> None:
        target = self._library(tmp_path)
        assert main(["db-send", "--db", str(target)]) == 2  # noqa: PLR2004

    def test_a_demo_send_takes_a_safety_copy_and_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("emu.backup.default_dir", lambda: str(tmp_path))
        target = self._library(tmp_path)
        assert main(["--demo", "db-send", "--db", str(target), "--yes"]) == 0
        saved = list((tmp_path / "safety").iterdir())
        assert saved, "a live send must leave a safety copy behind"

    def test_a_rom_row_refuses_the_whole_selection(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        target = tmp_path / "lib.db"
        source = write_syx(
            tmp_path / "in.syx",
            fx.frame_for(banks.Kind.PRESET, 0, name="Alpha"),
            fx.frame_for(banks.Kind.PRESET, 128, name="Fixed"),
        )
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        assert main(["--demo", "db-send", "--db", str(target), "--yes"]) == 1
        assert "not writable" in capsys.readouterr().err

    def test_the_source_filter_takes_only_the_named_region(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        target = tmp_path / "lib.db"
        source = write_syx(
            tmp_path / "in.syx",
            fx.frame_for(banks.Kind.PRESET, 0, name="Alpha"),
            fx.frame_for(banks.Kind.PRESET, 128, name="Fixed"),
        )
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        assert (
            main(
                [
                    "db-send",
                    "--db",
                    str(target),
                    "--source-label",
                    "P-RAM",
                    "--dry-run",
                ]
            )
            == 0
        )
        assert "would write 1 preset(s)" in capsys.readouterr().out


class TestCapturePreflight:
    def test_an_invalid_target_is_refused_before_any_device_connects(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A broken ``--db`` is refused before the device is even opened.

        Previously the first thing to notice the broken file was
        ``insert_record``, long after a real sweep had already read every
        selected slot from the unit for nothing.
        """
        target = tmp_path / "broken.db"
        target.write_text("not a database")

        def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise AssertionError(
                "connected to a device before validating --db"
            )

        monkeypatch.setattr(bridge_mod.MorpheusBridge, "open", refuse)
        monkeypatch.setattr(bridge_mod.MorpheusBridge, "connect", refuse)
        code = main(
            [
                "--port",
                "fake",
                "db-capture",
                "--db",
                str(target),
                "--region",
                "M-RAM",
                "--slot",
                "0",
            ]
        )
        assert code == 2  # noqa: PLR2004


class TestOfflineCommandsOpenNoPort:
    def test_listing_never_constructs_a_bridge(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("an offline command opened MIDI")

        monkeypatch.setattr(bridge_mod.MorpheusBridge, "connect", refuse)
        monkeypatch.setattr(bridge_mod.MorpheusBridge, "open", refuse)
        # --scan would be meaningless offline; it must change nothing.
        assert main(["--scan", "db-list", "--db", str(tmp_path / "x.db")]) == 0
