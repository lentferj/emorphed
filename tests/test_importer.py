# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""Lossless, ordered import: every occurrence kept, every refusal named."""

from pathlib import Path

import library_fixtures as fx
import pytest

from emu import banks, records
from emu import messages as m
from emu.importer import read_import


def _write(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def _iff_chunk(chunk_id: bytes, payload: bytes) -> bytes:
    padding = b"\x00" if len(payload) % 2 else b""
    return chunk_id + len(payload).to_bytes(4, "big") + payload + padding


def _banked_form(payload: bytes) -> bytes:
    body = _iff_chunk(b"BODY", payload)
    return b"FORM" + len(body).to_bytes(4, "big") + b"BANK" + body


def _banked_container(banks_in: list[bytes]) -> bytes:
    body = b"SQS " + b"".join(_banked_form(bank) for bank in banks_in)
    return b"LIST" + len(body).to_bytes(4, "big") + body


def _listed_form(payload: bytes) -> bytes:
    return b"FORM" + len(payload).to_bytes(4, "big") + payload


def _listed_container(prefix: bytes, banks_in: list[bytes]) -> bytes:
    body = b"    " + prefix + b"".join(_listed_form(bank) for bank in banks_in)
    return b"LIST" + len(body).to_bytes(4, "big") + body


def _vlq(value: int) -> bytes:
    """A Standard MIDI File variable-length quantity."""
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


class TestRawStreams:
    def test_two_bodies_for_one_slot_both_survive_in_order(
        self, tmp_path: Path
    ) -> None:
        first = fx.frame_for(banks.Kind.PRESET, 0, name="One")
        second = fx.frame_for(banks.Kind.PRESET, 0, name="Two")
        source = read_import(_write(tmp_path, "two.syx", first + second))
        assert [entry.slot.index for entry in source.records] == [0, 0]
        assert [entry.body for entry in source.records] == [
            first[8:-2],
            second[8:-2],
        ]
        assert [entry.frame_ordinal for entry in source.records] == [1, 2]
        assert source.format == "syx"
        assert not source.issues

    def test_concatenated_kinds_keep_their_slots_and_provenance(
        self, tmp_path: Path
    ) -> None:
        frames = [
            fx.frame_for(banks.Kind.PRESET, 5, name="Alpha", device=0),
            fx.frame_for(banks.Kind.HYPERPRESET, 130, name="Beta", device=2),
            fx.frame_for(banks.Kind.MIDIMAP, 17, name="Gamma", device=1),
        ]
        source = read_import(_write(tmp_path, "mixed.syx", b"".join(frames)))
        assert [
            (entry.slot.bank_id, entry.slot.number, entry.slot.index)
            for entry in source.records
        ] == [
            ("P-RAM", 5, 5),
            ("H-CARD", 2, 130),
            ("M-CARD", 1, 17),
        ]
        assert [entry.device_id for entry in source.records] == [0, 2, 1]
        assert [entry.frame_ordinal for entry in source.records] == [1, 2, 3]
        assert all(entry.segment_ordinal is None for entry in source.records)
        assert not source.issues
        assert source.foreign_frames == 0
        assert source.other_messages == 0

    def test_a_bad_checksum_does_not_hide_the_next_good_frame(
        self, tmp_path: Path
    ) -> None:
        body = fx.body_for(banks.Kind.PRESET, "Broken")
        bad = fx.frame_for(
            banks.Kind.PRESET,
            0,
            body=body,
            checksum=m.checksum(body) ^ 0x01,
        )
        good = fx.frame_for(banks.Kind.PRESET, 1, name="Good")
        source = read_import(_write(tmp_path, "checksum.syx", bad + good))
        assert [entry.slot.index for entry in source.records] == [1]
        assert len(source.issues) == 1
        issue = source.issues[0]
        assert issue.category == records.MALFORMED
        assert issue.location == "frame 1"
        assert "checksum" in issue.detail

    def test_a_truncated_trailing_header_is_reported_not_stored(
        self, tmp_path: Path
    ) -> None:
        good = fx.frame_for(banks.Kind.PRESET, 0, name="Good")
        source = read_import(_write(tmp_path, "truncated.syx", good + b"\xf0"))
        assert len(source.records) == 1
        assert source.records[0].slot.index == 0
        assert len(source.issues) == 1
        assert source.issues[0].category == "skipped"
        assert "1 bytes" in source.issues[0].detail

    @pytest.mark.parametrize(
        ("name", "payload", "category", "fragment"),
        [
            ("empty", b"\xf0\xf7", records.MALFORMED, "too short"),
            (
                "version",
                fx.frame_for(banks.Kind.PRESET, 1, version=2),
                records.UNSUPPORTED,
                "version 0x02",
            ),
            (
                "proteus",
                fx.frame_for(banks.Kind.PRESET, 1, product=m.PROTEUS_ID),
                records.UNSUPPORTED,
                "Proteus",
            ),
            (
                "range",
                fx.frame_for(banks.Kind.PRESET, 384, name="Far"),
                records.MALFORMED,
                "no preset region",
            ),
        ],
    )
    def test_a_refused_frame_never_becomes_a_record(
        self,
        tmp_path: Path,
        name: str,
        payload: bytes,
        category: str,
        fragment: str,
    ) -> None:
        source = read_import(_write(tmp_path, f"{name}.syx", payload))
        assert source.records == ()
        assert len(source.issues) == 1
        assert source.issues[0].category == category
        assert fragment in source.issues[0].detail

    def test_foreign_and_other_messages_are_counted_apart(
        self, tmp_path: Path
    ) -> None:
        foreign = bytearray(fx.frame_for(banks.Kind.PRESET, 0))
        foreign[1] = 0x41
        other = bytes(
            [
                m.SYSEX_START,
                m.EMU_ID,
                m.MORPHEUS_ID,
                0,
                m.Command.CONFIGURATION_DATA,
                0x01,
                m.SYSEX_END,
            ]
        )
        good = fx.frame_for(banks.Kind.PRESET, 1, name="Good")
        source = read_import(
            _write(
                tmp_path,
                "counts.syx",
                bytes(foreign) + other + good,
            )
        )
        assert len(source.records) == 1
        assert source.foreign_frames == 1
        assert source.other_messages == 1
        assert not source.issues


class TestStandardMidiFiles:
    def test_an_smf_event_is_refused_before_raw_frame_scanning(
        self, tmp_path: Path
    ) -> None:
        frame = fx.frame_for(banks.Kind.PRESET, 0, name="Hidden")
        # A real SMF event: F0, a VLQ length, then the payload without the
        # leading F0 and without the F7 that only the event carries.
        payload = frame[1:-1]
        event = b"\xf0" + _vlq(len(payload)) + payload
        track = b"\x00" + event + b"\x00\xff\x2f\x00"
        smf = (
            b"MThd"
            + (6).to_bytes(4, "big")
            + bytes([0, 0, 0, 1, 0, 96])
            + b"MTrk"
            + len(track).to_bytes(4, "big")
            + track
        )
        path = _write(tmp_path, "smf-hidden.syx", smf)
        with pytest.raises(ValueError, match="Standard MIDI Files"):
            read_import(path)

    def test_a_renamed_midi_file_is_refused_by_its_suffix(
        self, tmp_path: Path
    ) -> None:
        raw = fx.frame_for(banks.Kind.PRESET, 3, name="Renamed")
        path = _write(tmp_path, "renamed.mid", raw)
        with pytest.raises(ValueError, match="Standard MIDI Files"):
            read_import(path)


class TestUnknownContainers:
    def test_unknown_container_magic_is_named_and_refused(
        self, tmp_path: Path
    ) -> None:
        path = _write(tmp_path, "blob.bin", b"RIFF\x00\x00\x00\x00")
        with pytest.raises(ValueError) as caught:
            read_import(path)
        message = str(caught.value)
        assert "RIFF" in message
        assert "not a raw SysEx stream" in message


class TestSqsContainers:
    def test_a_banked_container_keeps_form_ordinals_and_empty_banks(
        self, tmp_path: Path
    ) -> None:
        first = fx.frame_for(banks.Kind.PRESET, 5, name="Alpha")
        second = fx.frame_for(banks.Kind.HYPERPRESET, 130, name="Beta")
        data = _banked_container([first, b"", second])
        source = read_import(_write(tmp_path, "banked.sqs", data))
        assert source.format == "sqs"
        assert len(source.records) == 2  # noqa: PLR2004
        assert [entry.segment_ordinal for entry in source.records] == [1, 3]
        assert [entry.frame_ordinal for entry in source.records] == [1, 1]
        assert [
            (entry.slot.bank_id, entry.slot.number) for entry in source.records
        ] == [("P-RAM", 5), ("H-CARD", 2)]
        assert source.records[0].body == first[8:-2]
        assert source.dropped == 0
        assert not source.issues

    def test_two_forms_may_reuse_one_index(self, tmp_path: Path) -> None:
        first = fx.frame_for(banks.Kind.PRESET, 5, name="One")
        second = fx.frame_for(banks.Kind.PRESET, 5, name="Two")
        data = _banked_container([first, second])
        source = read_import(_write(tmp_path, "reused.sqs", data))
        assert [entry.slot.index for entry in source.records] == [5, 5]
        assert [entry.body for entry in source.records] == [
            first[8:-2],
            second[8:-2],
        ]
        assert [entry.segment_ordinal for entry in source.records] == [1, 2]

    def test_a_listed_prefix_is_unassigned_and_banks_are_not_doubled(
        self, tmp_path: Path
    ) -> None:
        prefix = fx.frame_for(banks.Kind.PRESET, 0, name="Pre")
        first = fx.frame_for(banks.Kind.PRESET, 6, name="One")
        second = fx.frame_for(banks.Kind.MIDIMAP, 17, name="Two")
        data = _listed_container(prefix, [first, second])
        source = read_import(_write(tmp_path, "listed.sqs", data))
        assert source.format == "sqs"
        assert len(source.records) == 3  # noqa: PLR2004
        assert [entry.segment_ordinal for entry in source.records] == [
            None,
            1,
            2,
        ]
        assert [entry.slot.index for entry in source.records] == [0, 6, 17]
        assert [entry.frame_ordinal for entry in source.records] == [1, 1, 1]
        assert not source.issues

    def test_a_malformed_container_is_a_value_error(
        self, tmp_path: Path
    ) -> None:
        data = b"LIST" + (4).to_bytes(4, "big") + b"SQS "
        path = _write(tmp_path, "broken.sqs", data)
        with pytest.raises(ValueError, match="no FORM"):
            read_import(path)

    def test_an_all_native_banked_container_is_refused(
        self, tmp_path: Path
    ) -> None:
        # No F0 anywhere, does not end in F7: MidiQuest-native data, not a
        # stream this build can decode.
        data = _banked_container([b"\x01\x02\x03\x04"])
        path = _write(tmp_path, "native.sqs", data)
        with pytest.raises(ValueError, match="native"):
            read_import(path)


class TestTheInputFile:
    @pytest.mark.parametrize(
        ("name", "data"),
        [
            (
                "unchanged.syx",
                fx.frame_for(banks.Kind.PRESET, 0, name="One")
                + b"\xf0"
                + fx.frame_for(banks.Kind.PRESET, 2, name="Two"),
            ),
            (
                "unchanged.sqs",
                _banked_container(
                    [
                        fx.frame_for(banks.Kind.PRESET, 5, name="Alpha"),
                        b"",
                        fx.frame_for(banks.Kind.MIDIMAP, 17, name="Beta"),
                    ]
                ),
            ),
        ],
    )
    def test_the_original_bytes_are_never_modified(
        self, tmp_path: Path, name: str, data: bytes
    ) -> None:
        path = _write(tmp_path, name, data)
        before = Path(path).read_bytes()
        read_import(path)
        assert Path(path).read_bytes() == before
