# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The native frame contract: exact shapes, and refusals that say why."""

import library_fixtures as fx
import pytest

from emu import banks, records
from emu import messages as m


class TestTheShapeTable:
    def test_body_widths_are_frames_minus_the_ten_byte_overhead(self) -> None:
        assert records.NUMBERED_FRAME_OVERHEAD == 10  # noqa: PLR2004
        assert records.BODY_BYTES == {
            banks.Kind.PRESET: m.PRESET_DATA_BYTES - 10,
            banks.Kind.HYPERPRESET: m.HYPERPRESET_DATA_BYTES - 10,
            banks.Kind.MIDIMAP: m.MIDIMAP_DATA_BYTES - 10,
        }
        assert records.BODY_BYTES == {
            banks.Kind.PRESET: 556,
            banks.Kind.HYPERPRESET: 474,
            banks.Kind.MIDIMAP: 720,
        }

    def test_word_counts_are_half_the_body(self) -> None:
        assert records.WORD_COUNT == {
            banks.Kind.PRESET: 278,
            banks.Kind.HYPERPRESET: 237,
            banks.Kind.MIDIMAP: 360,
        }


class TestTheFrameDecoder:
    @pytest.mark.parametrize("kind", banks.Kind.ALL)
    def test_a_whole_invented_frame_decodes(self, kind: str) -> None:
        index = banks.regions(kind)[0].first + 5
        frame = fx.frame_for(kind, index, name="Invented")
        decoded = records.decode_frame(frame)
        assert decoded.category == records.RECORD
        assert decoded.record is not None
        assert decoded.record.kind == kind
        assert decoded.record.index == index
        assert decoded.record.body == frame[8:-2]
        assert decoded.record.device_id == 0
        assert decoded.record.version == 1

    def test_the_same_index_twice_is_two_records(self) -> None:
        first = fx.frame_for(banks.Kind.PRESET, 0, name="One")
        second = fx.frame_for(banks.Kind.PRESET, 0, name="Two")
        decoded = [records.decode_frame(f) for f in (first, second)]
        assert [d.record.index for d in decoded if d.record] == [0, 0]
        assert (
            decoded[0].record.body != decoded[1].record.body  # type: ignore[union-attr]
        )

    def test_a_bad_checksum_is_malformed_not_foreign(self) -> None:
        frame = bytearray(fx.frame_for(banks.Kind.PRESET, 0))
        frame[-2] ^= 0x01
        decoded = records.decode_frame(bytes(frame))
        assert decoded.category == records.MALFORMED
        assert "checksum" in decoded.detail
        assert decoded.kind == banks.Kind.PRESET

    @pytest.mark.parametrize("overlong", [1, 2])
    def test_the_wrong_width_is_refused(self, overlong: int) -> None:
        frame = fx.frame_for(banks.Kind.PRESET, 0, overlong=overlong)
        decoded = records.decode_frame(frame)
        assert decoded.category == records.MALFORMED
        assert "566 bytes" in decoded.detail

    def test_a_high_bit_body_byte_is_refused(self) -> None:
        body = bytearray(fx.body_for(banks.Kind.PRESET, "Invented"))
        body[100] = 0x80
        frame = fx.frame_for(banks.Kind.PRESET, 0, body=bytes(body))
        decoded = records.decode_frame(frame)
        assert decoded.category == records.MALFORMED
        assert "seven bits" in decoded.detail

    def test_an_unknown_version_is_unsupported_not_stored(self) -> None:
        frame = fx.frame_for(banks.Kind.PRESET, 0, version=2)
        decoded = records.decode_frame(frame)
        assert decoded.category == records.UNSUPPORTED
        assert decoded.record is None
        assert "version 0x02" in decoded.detail

    def test_the_proteus_product_id_is_unsupported(self) -> None:
        frame = fx.frame_for(banks.Kind.PRESET, 0, product=m.PROTEUS_ID)
        decoded = records.decode_frame(frame)
        assert decoded.category == records.UNSUPPORTED
        assert "Proteus" in decoded.detail
        assert decoded.record is None

    def test_another_manufacturer_is_foreign(self) -> None:
        frame = bytearray(fx.frame_for(banks.Kind.PRESET, 0))
        frame[1] = 0x41
        assert records.decode_frame(bytes(frame)).category == records.FOREIGN

    def test_a_configuration_reply_is_other_not_a_record(self) -> None:
        frame = bytes(
            [
                m.SYSEX_START,
                m.EMU_ID,
                m.MORPHEUS_ID,
                0,
                0x0D,  # Configuration Data
                0x01,
                m.SYSEX_END,
            ]
        )
        decoded = records.decode_frame(frame)
        assert decoded.category == records.OTHER
        assert "Configuration" in decoded.detail
        assert decoded.record is None

    def test_an_index_outside_every_region_is_refused(self) -> None:
        decoded = records.decode_frame(
            fx.frame_for(banks.Kind.PRESET, 384, name="Invented")
        )
        assert decoded.category == records.MALFORMED
        assert "no preset region" in decoded.detail

    def test_a_frame_too_short_to_hold_a_header_is_malformed(self) -> None:
        decoded = records.decode_frame(bytes([0xF0, 0x18, 0xF7]))
        assert decoded.category == records.MALFORMED


class TestBodyValidation:
    def test_a_wide_body_is_refused(self) -> None:
        with pytest.raises(m.ProtocolError, match="556 bytes"):
            records.validate_body(b"\x00" * 555, banks.Kind.PRESET)

    def test_a_high_bit_is_refused(self) -> None:
        body = bytearray(fx.body_for(banks.Kind.MIDIMAP, "Invented"))
        body[0] = 0xFF
        with pytest.raises(m.ProtocolError, match="seven-bit"):
            records.validate_body(bytes(body), banks.Kind.MIDIMAP)

    def test_an_unknown_kind_is_refused(self) -> None:
        with pytest.raises(m.ProtocolError, match="unknown record kind"):
            records.validate_body(b"\x00" * 10, "instrument")


class TestRegionLookup:
    @pytest.mark.parametrize(
        ("kind", "index", "region_id"),
        [
            (banks.Kind.PRESET, 0, "P-RAM"),
            (banks.Kind.PRESET, 127, "P-RAM"),
            (banks.Kind.PRESET, 128, "P-ROM"),
            (banks.Kind.PRESET, 383, "P-CARD"),
            (banks.Kind.HYPERPRESET, 0, "H-RAM"),
            (banks.Kind.HYPERPRESET, 255, "H-CARD"),
            (banks.Kind.MIDIMAP, 0, "M-RAM"),
            (banks.Kind.MIDIMAP, 31, "M-CARD"),
        ],
    )
    def test_the_boundaries_map_to_their_regions(
        self, kind: str, index: int, region_id: str
    ) -> None:
        assert banks.region_for(kind, index).id == region_id

    @pytest.mark.parametrize(
        ("kind", "index"), [("preset", -1), ("preset", 384), ("midimap", 32)]
    )
    def test_an_unknown_index_is_a_lookup_error(
        self, kind: str, index: int
    ) -> None:
        with pytest.raises(LookupError):
            banks.region_for(kind, index)

    def test_a_bool_is_not_an_index(self) -> None:
        with pytest.raises(LookupError):
            banks.region_for(banks.Kind.PRESET, True)

    def test_an_unknown_kind_is_a_lookup_error(self) -> None:
        with pytest.raises(LookupError):
            banks.region_for("instrument", 0)
