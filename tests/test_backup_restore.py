# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 emorphed contributors

"""Reading one of emorphed's own backup envelopes back for a restore."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import library_fixtures as fx
import pytest

from emu import backup, banks, messages


def _words(name: str, width: int) -> list[int]:
    words = list(messages.encode_name(name))
    words.extend((i * 17 + 3) & 0x3FFF for i in range(width - len(words)))
    return words


def test_a_midimap_backup_resolves_to_its_location_and_words(
    tmp_path: Path,
) -> None:
    words = _words("Restored Map", 360)
    record = backup.save_midimap(
        words,
        device_id=7,
        slot=5,
        directory=str(tmp_path),
        source="test fixture",
    )
    plan = backup.restore_plan(str(tmp_path / record.id))
    assert plan.kind == backup.KIND_MIDIMAP
    assert plan.slot == "5"
    assert plan.name == "Restored Map"
    assert plan.words == tuple(words)


def test_a_preset_backup_resolves_to_its_slot_and_words(
    tmp_path: Path,
) -> None:
    words = messages.from_words(fx.body_for(banks.Kind.PRESET, "Alphabet"))
    record = backup.save_preset(
        words,
        device_id=7,
        slot=3,
        directory=str(tmp_path),
        source="test fixture",
    )
    plan = backup.restore_plan(str(tmp_path / record.id))
    assert plan.kind == backup.KIND
    assert plan.slot == "3"
    assert plan.words == tuple(words)


def test_a_truncated_block_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "short.json"
    path.write_text(
        json.dumps(
            {
                "format": backup.FORMAT,
                "kind": backup.KIND_MIDIMAP,
                "slot": "5",
                "name": "Short",
                "saved": 0.0,
                "device_id": "7",
                "source": "test",
                "blocks": {
                    "midimap": base64.b64encode(
                        messages.to_words([1, 2, 3])
                    ).decode("ascii")
                },
            }
        )
    )
    with pytest.raises(ValueError, match="words"):
        backup.restore_plan(str(path))


def test_a_file_that_is_not_a_backup_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "other.json"
    path.write_text('{"kind": "not-ours", "blocks": {}}')
    with pytest.raises(ValueError):
        backup.restore_plan(str(path))
