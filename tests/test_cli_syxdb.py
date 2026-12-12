# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The ``db-*`` command line: paths, policies, and no accidental writes."""

from __future__ import annotations

import hashlib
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

    def test_a_standard_midi_file_is_refused(self, tmp_path: Path) -> None:
        # A real SMF event: F0, a VLQ length, then the payload without its
        # own F7 -- the shape raw scanning cannot read.
        source = tmp_path / "song.mid"
        payload = fx.body_for(banks.Kind.PRESET, "Alpha")
        source.write_bytes(
            b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60"
            + b"MTrk\x00\x00\x00\x00"
            + b"\x00\xf0"
            + bytes([len(payload) >> 7, len(payload) & 0x7F])
            + payload
            + b"\xf7"
        )
        target = tmp_path / "lib.db"
        with pytest.raises(SystemExit):
            main(["db-import", str(source), "--db", str(target)])
        assert not target.exists()

    def test_a_bad_frame_beside_a_good_one_is_reported_but_kept(
        self, tmp_path: Path
    ) -> None:
        good = fx.frame_for(banks.Kind.PRESET, 1, name="Good")
        bad = bytearray(fx.frame_for(banks.Kind.PRESET, 2, name="Bad"))
        bad[-2] ^= 0x01
        source = write_syx(tmp_path / "in.syx", bytes(bad), good)
        target = tmp_path / "lib.db"
        assert main(["db-import", str(source), "--db", str(target)]) == 0
        assert [row.name for row in rows(target)] == ["Good"]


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
