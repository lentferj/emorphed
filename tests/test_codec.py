# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors

"""The codec contract, the store binding, and the two digests' meaning."""

import hashlib

import library_fixtures as fx
import pytest

from emu import banks
from emu import codec as codec_mod
from emu import messages as m
from emu import syxdb as emu_syxdb
from vinsynlib import devchecks, syxdb


class TestTheCodec:
    def test_the_three_kinds_have_the_stored_body_widths(self) -> None:
        table = emu_syxdb.CODEC.kinds
        assert set(table) == set(banks.Kind.ALL)
        for kind, spec in table.items():
            assert spec.record_bytes == fx.word_count(kind) * 2

    def test_the_shared_devchecks_pass(self) -> None:
        assert devchecks.check_codec(emu_syxdb.CODEC) == []

    def test_the_name_keeps_its_padding(self) -> None:
        body = fx.body_for(banks.Kind.PRESET, "Pad Name")
        # encode_name pads to twelve characters; the codec returns that,
        # not a trimmed label.
        assert emu_syxdb.CODEC.name(body, banks.Kind.PRESET) == "Pad Name    "

    def test_the_sound_mask_is_exactly_the_name_bits(self) -> None:
        mask = emu_syxdb.CODEC.sound_mask(banks.Kind.PRESET)
        assert sorted(mask.bits()) == list(range(0, m.NAME_CHARS * 2 * 8))
        assert len(mask) == m.NAME_CHARS * 2 * 8

    def test_a_rename_changes_the_full_digest_not_the_sound(self) -> None:
        one = fx.body_for(banks.Kind.PRESET, "One")
        two = fx.body_for(banks.Kind.PRESET, "Two")
        codec = emu_syxdb.CODEC
        assert syxdb.full_digest(one) != syxdb.full_digest(two)
        assert syxdb.sound_digest(
            one, banks.Kind.PRESET, codec
        ) == syxdb.sound_digest(two, banks.Kind.PRESET, codec)

    def test_a_non_name_change_changes_the_sound_digest(self) -> None:
        one = bytearray(fx.body_for(banks.Kind.PRESET, "Same"))
        two = bytearray(one)
        two[300] ^= 0x01  # somewhere well past the name
        codec = emu_syxdb.CODEC
        assert syxdb.sound_digest(
            bytes(one), banks.Kind.PRESET, codec
        ) != syxdb.sound_digest(bytes(two), banks.Kind.PRESET, codec)

    def test_fx_and_remap_tiers_do_not_exist(self) -> None:
        body = fx.body_for(banks.Kind.PRESET, "Same")
        codec = emu_syxdb.CODEC
        assert codec.fx_bytes(body, banks.Kind.PRESET) is None
        assert codec.extra_mask(banks.Kind.PRESET) is None
        assert codec.extra_mask_for(body, banks.Kind.PRESET) is None
        assert syxdb.extra_digest(body, banks.Kind.PRESET, codec) == ""

    def test_the_masked_sound_keeps_every_non_name_bit(self) -> None:
        body = fx.body_for(banks.Kind.MIDIMAP, "Masked")
        masked = syxdb.masked_sound(body, banks.Kind.MIDIMAP, emu_syxdb.CODEC)
        assert masked[24:] == body[24:]
        assert masked[:24] == bytes(24)

    def test_a_rename_tiers_as_full(self) -> None:
        one = fx.body_for(banks.Kind.PRESET, "One")
        two = fx.body_for(banks.Kind.PRESET, "Two")
        assert (
            syxdb.tier(one, two, emu_syxdb.CODEC, kind=banks.Kind.PRESET)
            == "full"
        )

    def test_the_golden_sound_digest_is_computed_independently(self) -> None:
        body = fx.body_for(banks.Kind.PRESET, "Golden", seed=3)
        # The expected value is written here from the definition: the name's
        # 24 bytes cleared, then SHA-256. It is not read back from the codec.
        expected = hashlib.sha256(bytes(24) + body[24:]).hexdigest()
        assert (
            syxdb.sound_digest(body, banks.Kind.PRESET, emu_syxdb.CODEC)
            == expected
        )

    def test_an_invalid_body_is_refused_by_the_mask_path(self) -> None:
        with pytest.raises(m.ProtocolError):
            emu_syxdb.CODEC.sound_mask_for(b"\x00" * 4, banks.Kind.PRESET)

    def test_the_codec_module_is_the_type_the_binding_uses(self) -> None:
        assert codec_mod.EmuCodec is type(emu_syxdb.CODEC)


class TestTheStoreBinding:
    def test_a_round_trip_keeps_all_three_kinds(
        self, tmp_path: object
    ) -> None:
        path = f"{tmp_path}/library.db"
        store = emu_syxdb.store(path)
        try:
            ids = []
            for offset, kind in enumerate(banks.Kind.ALL):
                body = fx.body_for(kind, f"Store {offset}")
                ids.append(
                    store.insert_record(
                        body,
                        kind=kind,
                        source_kind="syx",
                        source_slot=offset,
                    )
                )
            assert [store.get(i).kind for i in ids] == list(banks.Kind.ALL)
        finally:
            store.close()
        reopened = emu_syxdb.store(path)
        try:
            assert reopened.count() == len(banks.Kind.ALL)
        finally:
            reopened.close()

    def test_repeated_source_slots_are_two_rows(
        self, tmp_path: object
    ) -> None:
        store = emu_syxdb.store(f"{tmp_path}/library.db")
        try:
            first = fx.body_for(banks.Kind.PRESET, "One")
            second = fx.body_for(banks.Kind.PRESET, "Two")
            store.insert_record(first, kind="preset", source_slot=0)
            store.insert_record(second, kind="preset", source_slot=0)
            assert store.count() == 2  # noqa: PLR2004
        finally:
            store.close()

    def test_memory_is_preserved(self) -> None:
        store = emu_syxdb.store(":memory:")
        try:
            assert store.path == ":memory:"
            assert store.count() == 0
        finally:
            store.close()

    @pytest.mark.parametrize("path", ["", b"/tmp/not-text.db"])
    def test_a_path_that_means_nothing_is_refused(self, path: object) -> None:
        with pytest.raises(ValueError):
            emu_syxdb.store(path)  # type: ignore[arg-type]

    def test_a_high_bit_body_cannot_bypass_the_codec(self) -> None:
        store = emu_syxdb.store(":memory:")
        try:
            body = bytearray(fx.body_for(banks.Kind.PRESET, "Invented"))
            body[300] = 0x80
            with pytest.raises(m.ProtocolError):
                store.insert_record(
                    bytes(body), kind="preset", name="An Override"
                )
            assert store.count() == 0
        finally:
            store.close()
