# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright (C) 2026  emorphed contributors
#
# emorphed is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 2 of the License, or (at your option)
# any later version.
#
# ruff: noqa: PLR2004
"""Synthetic checks for the hyperpreset write bench (no MIDI, no input)."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from emu import banks
from emu import messages as m

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOL = os.path.join(
    os.path.dirname(_HERE), "tools", "bench_hyperpreset_write.py"
)

_WORDS = list(range(m.HYPERPRESET_WORDS))  # 237 invented fourteen-bit words
_ORIGINAL = [5] * m.HYPERPRESET_WORDS  # what the fake unit holds at first


def _tool() -> Any:
    spec = importlib.util.spec_from_file_location(
        "bench_hyperpreset_write", _TOOL
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bench = _tool()


def test_plan_accepts_a_valid_hram_slot_and_body() -> None:
    plan = bench.plan(index=0, replacement=_WORDS)
    assert plan.index == 0
    assert plan.replacement == _WORDS
    assert plan.label == "H-RAM 000"


def test_plan_accepts_last_hram_slot() -> None:
    plan = bench.plan(index=127, replacement=_WORDS)
    assert plan.index == 127
    assert plan.label == "H-RAM 127"


def test_plan_refuses_h_card_and_out_of_range_slots() -> None:
    for bad in (128, 200, 255, -1, 1000):
        with pytest.raises(ValueError):
            bench.plan(index=bad, replacement=_WORDS)


def test_plan_refuses_wrong_width() -> None:
    with pytest.raises(ValueError):
        bench.plan(index=0, replacement=_WORDS[:100])
    with pytest.raises(ValueError):
        bench.plan(index=0, replacement=[*_WORDS, 0])


def test_plan_refuses_out_of_range_word() -> None:
    bad = list(_WORDS)
    bad[5] = 0x4000  # past the fourteen-bit ceiling
    with pytest.raises(ValueError):
        bench.plan(index=0, replacement=bad)


def test_slot_index_validation() -> None:
    assert bench.slot_index(0) == (0, None)
    assert bench.slot_index(127) == (127, None)
    assert bench.slot_index("7") == (7, None)
    for bad in (128, 200, 255, -1, "nope", True):
        index, why = bench.slot_index(bad)
        assert index is None
        assert why is not None
    assert "H-CARD" in (bench.slot_index(128)[1] or "")
    assert "not a number" in (bench.slot_index("nope")[1] or "")


def test_load_replacement_round_trip(tmp_path: Any) -> None:
    path = tmp_path / "replacement.bin"
    path.write_bytes(m.to_words(_WORDS))
    got = bench.load_replacement(str(path))
    assert got == _WORDS


def test_load_replacement_refuses_wrong_width(tmp_path: Any) -> None:
    path = tmp_path / "short.bin"
    path.write_bytes(m.to_words(_WORDS[:10]))
    with pytest.raises(SystemExit):
        bench.load_replacement(str(path))


def test_load_replacement_refuses_bit_seven_bytes(tmp_path: Any) -> None:
    path = tmp_path / "bad.bin"
    path.write_bytes(bytes([0x80, 0x00]))
    with pytest.raises(SystemExit):
        bench.load_replacement(str(path))


def test_load_replacement_refuses_unreadable(tmp_path: Any) -> None:
    with pytest.raises(SystemExit):
        bench.load_replacement(str(tmp_path / "does-not-exist.bin"))


def test_results_table_format_is_stable() -> None:
    rows = [
        (bench.STEP_WRITE, "H-RAM 000", [1, 2, 3], [1, 2, 3], "yes"),
        (bench.STEP_RESTORE, "H-RAM 000", [9, 8, 7], [9, 8, 7], "yes"),
    ]
    out = bench.format_results(rows)
    assert "step | parameter | value written | read-back | agreed?" in out
    assert "H-RAM 000" in out
    assert out.count("yes") >= 2
    disagreed = bench.format_results(
        [(bench.STEP_WRITE, "H-RAM 000", [1], [2], "no")]
    )
    assert "no" in disagreed


def test_exit_code_verdict() -> None:
    assert bench.exit_code(True, True) == 0
    assert bench.exit_code(True, False) == 1
    assert bench.exit_code(False, True) == 1


def test_count_agreeing_words() -> None:
    assert bench.count_agreeing_words([1, 2, 3], [1, 9, 3]) == 2
    assert bench.count_agreeing_words([1, 2], [1, 2, 3]) == 2
    assert bench.count_agreeing_words([], []) == 0


def test_refuses_without_yes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    replacement = str(tmp_path / "replacement.bin")
    with pytest.raises(SystemExit):
        bench.main(["--index", "3", "--replacement", replacement])


def test_refuses_without_tty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    replacement = str(tmp_path / "replacement.bin")
    with pytest.raises(SystemExit) as caught:
        bench.main(["--yes", "--index", "3", "--replacement", replacement])
    assert "TTY" in str(caught.value)


def test_refuses_h_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    replacement = str(tmp_path / "replacement.bin")
    with pytest.raises(SystemExit) as caught:
        bench.main(["--yes", "--index", "200", "--replacement", replacement])
    text = str(caught.value)
    assert "H-CARD" in text or "0-127" in text


def test_help_exits_zero() -> None:
    with pytest.raises(SystemExit) as caught:
        bench.main(["--help"])
    assert caught.value.code == 0


def _backup_dir(tmp_path: Any) -> str:
    return str(tmp_path / "backups")


def _backup_path_from_output(out: str) -> str:
    prefix = "(2) saved backup: "
    for line in out.splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    raise AssertionError(f"no backup path in output:\n{out}")


def _backup_files(backup_dir: str) -> list[Path]:
    root = Path(backup_dir)
    if not root.exists():
        return []
    return sorted(root.rglob("*.json"))


def _install_fake_bridge(
    monkeypatch: pytest.MonkeyPatch,
    *,
    backup_dir: str | None = None,
    open_error: Exception | None = None,
) -> tuple[list[Any], list[Any], list[tuple[int, list[int]]]]:
    """Swap in an in-memory bridge class and record how it was opened."""
    open_calls: list[Any] = []
    connect_calls: list[Any] = []
    sent: list[tuple[int, list[int]]] = []

    class FakeBridge:
        description = "fake-out -> fake-in"

        def __init__(self) -> None:
            self._words: list[int] = list(_ORIGINAL)
            self.device_id = 0
            self.closed = False

        def read_hyperpreset(self, index: int) -> list[int]:
            return list(self._words)

        def send_hyperpreset(self, index: int, words: list[int]) -> None:
            self._words = list(words)
            sent.append((index, list(words)))

        def close(self) -> None:
            self.closed = True

        @classmethod
        def open(
            cls,
            port: str,
            *,
            recv_port: str | None = None,
            device_id: int = 0,
            channel: int = 0,
        ) -> FakeBridge:
            open_calls.append((port, recv_port, device_id, channel))
            if open_error is not None:
                raise open_error
            bridge = cls()
            bridge.device_id = device_id
            return bridge

        @classmethod
        def connect(
            cls,
            *,
            config_path: str,
            scan: bool = False,
            channel: int = 0,
            device_id: int = 0,
        ) -> FakeBridge:
            connect_calls.append((config_path, scan, channel, device_id))
            bridge = cls()
            bridge.device_id = device_id
            return bridge

    monkeypatch.setattr(bench.emu_bridge, "MorpheusBridge", FakeBridge)
    if backup_dir is not None:
        monkeypatch.setattr(
            bench.emu_backup,
            "default_dir",
            lambda: backup_dir,
            raising=True,
        )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    return open_calls, connect_calls, sent


def _install_tracked_bridge(  # noqa: C901, PLR0913
    monkeypatch: pytest.MonkeyPatch,
    *,
    backup_dir: str | None = None,
    initial_words: list[int] | None = None,
    interrupt_at: str | None = None,
    initial_read_error: Exception | None = None,
    restore_error: Exception | None = None,
    backup_error: str = "",
    backup_raises: BaseException | None = None,
) -> tuple[list[tuple[int, list[int]]], list[Any], list[Any]]:
    """A fake bridge recording every send, read and close, with faults.

    ``interrupt_at`` names the stage that raises KeyboardInterrupt:
    ``initial_read``, ``replacement_send``, ``replacement_read`` or
    ``restore_read``. A send records and applies its words before raising,
    as a real send may transmit before it is interrupted.
    """
    sent: list[tuple[int, list[int]]] = []
    events: list[Any] = []
    bridges: list[Any] = []

    class TrackedBridge:
        description = "fake-out -> fake-in"

        def __init__(self) -> None:
            self._words: list[int] = list(
                _ORIGINAL if initial_words is None else initial_words
            )
            self.device_id = 0
            self.closed = False
            self._read_count = 0
            self._send_count = 0

        def read_hyperpreset(self, index: int) -> list[int]:
            self._read_count += 1
            events.append(("read", self._read_count))
            if self._read_count == 1 and initial_read_error is not None:
                raise initial_read_error
            if interrupt_at == "initial_read" and self._read_count == 1:
                raise KeyboardInterrupt
            if interrupt_at == "replacement_read" and self._read_count == 2:
                raise KeyboardInterrupt
            if interrupt_at == "restore_read" and self._read_count == 3:
                raise KeyboardInterrupt
            return list(self._words)

        def send_hyperpreset(self, index: int, words: list[int]) -> None:
            self._send_count += 1
            events.append(("send", self._send_count, list(words)))
            sent.append((index, list(words)))
            self._words = list(words)
            if interrupt_at == "replacement_send" and self._send_count == 1:
                raise KeyboardInterrupt
            if restore_error is not None and self._send_count == 2:
                raise restore_error

        def close(self) -> None:
            events.append(("close",))
            self.closed = True

        @classmethod
        def open(
            cls,
            port: str,
            *,
            recv_port: str | None = None,
            device_id: int = 0,
            channel: int = 0,
        ) -> TrackedBridge:
            bridge = cls()
            bridge.device_id = device_id
            bridges.append(bridge)
            return bridge

        @classmethod
        def connect(
            cls,
            *,
            config_path: str,
            scan: bool = False,
            channel: int = 0,
            device_id: int = 0,
        ) -> TrackedBridge:
            bridge = cls()
            bridge.device_id = device_id
            bridges.append(bridge)
            return bridge

    real_save_device = bench.emu_backup.save_device

    def _save_device(*args: Any, **kwargs: Any) -> Any:
        if backup_raises is not None:
            raise backup_raises
        if backup_error:
            return SimpleNamespace(error=backup_error)
        return real_save_device(*args, **kwargs)

    monkeypatch.setattr(bench.emu_bridge, "MorpheusBridge", TrackedBridge)
    monkeypatch.setattr(
        bench.emu_backup, "save_device", _save_device, raising=True
    )
    if backup_dir is not None:
        monkeypatch.setattr(
            bench.emu_backup,
            "default_dir",
            lambda: backup_dir,
            raising=True,
        )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    return sent, events, bridges


def _replacement_path(tmp_path: Any) -> str:
    path = tmp_path / "replacement.bin"
    path.write_bytes(m.to_words(_WORDS))
    return str(path)


def _argv(tmp_path: Any, *extra: str) -> list[str]:
    return [
        "--yes",
        "--index",
        "3",
        "--replacement",
        _replacement_path(tmp_path),
        *extra,
    ]


def test_explicit_port_and_recv_port_are_opened_exactly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = _argv(
        tmp_path,
        "--port",
        "Explicit Out",
        "--recv-port",
        "Explicit In",
        "--device-id",
        "2",
    )
    assert bench.main(argv) == 0
    assert open_calls == [("Explicit Out", "Explicit In", 2, 0)]
    assert connect_calls == []
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]


def test_explicit_port_without_recv_port_opens_with_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, _sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = _argv(tmp_path, "--port", "Explicit Out")
    assert bench.main(argv) == 0
    assert open_calls == [("Explicit Out", None, 0, 0)]
    assert connect_calls == []


def test_no_explicit_port_uses_existing_connect_flow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = _argv(tmp_path, "--device-id", "4")
    assert bench.main(argv) == 0
    assert open_calls == []
    assert connect_calls == [(bench.emu_config.DEFAULT_PATH, False, 0, 4)]
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]


def test_scan_without_port_still_reaches_connect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, _sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = _argv(tmp_path, "--scan")
    assert bench.main(argv) == 0
    assert open_calls == []
    assert connect_calls == [(bench.emu_config.DEFAULT_PATH, True, 0, 0)]


def test_explicit_open_error_never_invokes_connect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, sent = _install_fake_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        open_error=RuntimeError("no such port"),
    )
    argv = _argv(tmp_path, "--port", "Wrong Out", "--recv-port", "Explicit In")
    with pytest.raises(RuntimeError, match="no such port"):
        bench.main(argv)
    assert open_calls == [("Wrong Out", "Explicit In", 0, 0)]
    assert connect_calls == []
    assert sent == []


def test_recv_port_without_port_is_refused_before_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = _argv(tmp_path, "--recv-port", "Explicit In")
    with pytest.raises(SystemExit) as caught:
        bench.main(argv)
    text = str(caught.value)
    assert "--recv-port" in text
    assert "--port" in text
    assert open_calls == []
    assert connect_calls == []
    assert sent == []


def test_scan_with_explicit_port_is_refused_before_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = _argv(tmp_path, "--scan", "--port", "Explicit Out")
    with pytest.raises(SystemExit) as caught:
        bench.main(argv)
    text = str(caught.value)
    assert "--scan" in text
    assert "--port" in text
    assert open_calls == []
    assert connect_calls == []
    assert sent == []


def test_explicit_port_still_refuses_h_card_before_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, _sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    argv = [
        "--yes",
        "--index",
        "200",
        "--replacement",
        _replacement_path(tmp_path),
        "--port",
        "Explicit Out",
    ]
    with pytest.raises(SystemExit):
        bench.main(argv)
    assert open_calls == []
    assert connect_calls == []


def test_explicit_port_still_refuses_bad_replacement_before_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    open_calls, connect_calls, _sent = _install_fake_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    short = tmp_path / "short.bin"
    short.write_bytes(m.to_words(_WORDS[:10]))
    argv = [
        "--yes",
        "--index",
        "3",
        "--replacement",
        str(short),
        "--port",
        "Explicit Out",
    ]
    with pytest.raises(SystemExit):
        bench.main(argv)
    assert open_calls == []
    assert connect_calls == []


def test_keyboard_interrupt_during_replacement_send_restores_original(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        interrupt_at="replacement_send",
    )
    with pytest.raises(KeyboardInterrupt):
        bench.main(_argv(tmp_path))
    out = capsys.readouterr().out
    # The restore was attempted with all of the original words and read
    # back, and the port closed only after that read-back.
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    assert events == [
        ("read", 1),
        ("send", 1, _WORDS),
        ("send", 2, _ORIGINAL),
        ("read", 2),
        ("close",),
    ]
    assert bridges[0].closed is True
    assert "VERDICT: PASS" not in out
    backup_path = _backup_path_from_output(out)
    assert os.path.isabs(backup_path)
    assert out.count(backup_path) >= 2


def test_keyboard_interrupt_during_replacement_readback_restores_original(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        interrupt_at="replacement_read",
    )
    with pytest.raises(KeyboardInterrupt):
        bench.main(_argv(tmp_path))
    out = capsys.readouterr().out
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    assert events == [
        ("read", 1),
        ("send", 1, _WORDS),
        ("read", 2),
        ("send", 2, _ORIGINAL),
        ("read", 3),
        ("close",),
    ]
    assert bridges[0].closed is True
    assert "VERDICT: PASS" not in out


def test_normal_success_restores_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path)
    )
    assert bench.main(_argv(tmp_path)) == 0
    out = capsys.readouterr().out
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    assert events[-1] == ("close",)
    assert bridges[0].closed is True
    assert "VERDICT: PASS" in out


def test_initial_read_failure_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        initial_read_error=RuntimeError("unit silent"),
    )
    assert bench.main(_argv(tmp_path)) == 1
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "VERDICT: PASS" not in out


def test_keyboard_interrupt_during_initial_read_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        interrupt_at="initial_read",
    )
    with pytest.raises(KeyboardInterrupt):
        bench.main(_argv(tmp_path))
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "VERDICT: PASS" not in out


def test_failed_backup_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch, backup_dir=_backup_dir(tmp_path), backup_error="disk full"
    )
    assert bench.main(_argv(tmp_path)) == 1
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "backup FAILED" in out
    assert "disk full" in out
    assert "VERDICT: PASS" not in out


def test_raising_backup_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        backup_raises=RuntimeError("disk full"),
    )
    assert bench.main(_argv(tmp_path)) == 1
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "backup FAILED" in out
    assert "VERDICT: PASS" not in out


def test_keyboard_interrupt_during_backup_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        backup_raises=KeyboardInterrupt(),
    )
    with pytest.raises(KeyboardInterrupt):
        bench.main(_argv(tmp_path))
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "VERDICT: PASS" not in out


def test_failed_restore_after_interrupt_prints_uncertainty_and_backup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        interrupt_at="replacement_send",
        restore_error=RuntimeError("restore exploded"),
    )
    with pytest.raises(KeyboardInterrupt):
        bench.main(_argv(tmp_path))
    out = capsys.readouterr().out
    # The restore was attempted with all of the original words, the port
    # closed after that attempt, and the interrupt was not masked.
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    assert events == [
        ("read", 1),
        ("send", 1, _WORDS),
        ("send", 2, _ORIGINAL),
        ("close",),
    ]
    assert bridges[0].closed is True
    assert "restore FAILED" in out
    assert "uncertainty" in out
    backup_path = _backup_path_from_output(out)
    assert os.path.isabs(backup_path)
    assert out.count(backup_path) >= 2
    restored = bench.emu_backup.device_restore_plan(backup_path)
    assert len(restored) == 1
    assert list(restored[0].words) == _ORIGINAL
    assert "VERDICT: PASS" not in out


def test_failed_restore_on_normal_path_never_reports_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        restore_error=RuntimeError("restore exploded"),
    )
    assert bench.main(_argv(tmp_path)) == 1
    out = capsys.readouterr().out
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    assert events[-1] == ("close",)
    assert bridges[0].closed is True
    assert "VERDICT: FAIL" in out
    assert "uncertainty" in out
    backup_path = _backup_path_from_output(out)
    assert os.path.isabs(backup_path)
    assert out.count(backup_path) >= 2
    assert "VERDICT: PASS" not in out


def test_keyboard_interrupt_during_restore_readback_never_reports_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        interrupt_at="restore_read",
    )
    with pytest.raises(KeyboardInterrupt):
        bench.main(_argv(tmp_path))
    out = capsys.readouterr().out
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    assert events == [
        ("read", 1),
        ("send", 1, _WORDS),
        ("read", 2),
        ("send", 2, _ORIGINAL),
        ("read", 3),
        ("close",),
    ]
    assert bridges[0].closed is True
    assert "uncertainty" in out
    backup_path = _backup_path_from_output(out)
    assert os.path.isabs(backup_path)
    assert out.count(backup_path) >= 2
    assert "VERDICT: PASS" not in out


def test_backup_is_hram_device_envelope_with_exact_original(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    backup_dir = _backup_dir(tmp_path)
    _open_calls, _connect_calls, sent = _install_fake_bridge(
        monkeypatch, backup_dir=backup_dir
    )
    assert bench.main(_argv(tmp_path)) == 0
    out = capsys.readouterr().out
    assert sent == [(3, _WORDS), (3, _ORIGINAL)]
    backup_path = _backup_path_from_output(out)
    assert os.path.isabs(backup_path)
    assert backup_path in out
    assert Path(backup_path).is_file()
    assert [str(path) for path in _backup_files(backup_dir)] == [backup_path]
    payload = json.loads(Path(backup_path).read_text(encoding="utf-8"))
    assert payload["kind"] == bench.emu_backup.KIND_DEVICE
    assert list(payload["blocks"]) == ["H-RAM:003"]
    restored = bench.emu_backup.device_restore_plan(backup_path)
    assert len(restored) == 1
    record = restored[0]
    assert record.region == "H-RAM"
    assert record.number == 3
    assert record.kind == banks.Kind.HYPERPRESET
    assert len(record.words) == m.HYPERPRESET_WORDS
    assert list(record.words) == _ORIGINAL
    with pytest.raises(ValueError):
        bench.emu_backup.restore_plan(backup_path)


def test_repeated_runs_do_not_overwrite_earlier_backup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    backup_dir = _backup_dir(tmp_path)
    _install_fake_bridge(monkeypatch, backup_dir=backup_dir)
    assert bench.main(_argv(tmp_path)) == 0
    first_path = _backup_path_from_output(capsys.readouterr().out)
    first_bytes = Path(first_path).read_bytes()
    assert bench.main(_argv(tmp_path)) == 0
    second_path = _backup_path_from_output(capsys.readouterr().out)
    assert second_path != first_path
    assert Path(first_path).read_bytes() == first_bytes
    files = _backup_files(backup_dir)
    assert {str(path) for path in files} == {first_path, second_path}
    for path in (first_path, second_path):
        restored = bench.emu_backup.device_restore_plan(path)
        assert len(restored) == 1
        assert restored[0].region == "H-RAM"
        assert restored[0].number == 3
        assert list(restored[0].words) == _ORIGINAL


def test_identical_replacement_refuses_before_backup_and_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    backup_dir = _backup_dir(tmp_path)
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=backup_dir,
        initial_words=list(_WORDS),
    )
    assert bench.main(_argv(tmp_path)) == 1
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "identical" in out
    assert "nothing was written" in out
    assert "VERDICT: PASS" not in out
    assert _backup_files(backup_dir) == []


def test_short_original_refuses_before_backup_and_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    short = _ORIGINAL[:100]
    sent, events, bridges = _install_tracked_bridge(
        monkeypatch,
        backup_dir=_backup_dir(tmp_path),
        initial_words=short,
    )
    assert bench.main(_argv(tmp_path)) == 1
    out = capsys.readouterr().out
    assert sent == []
    assert events == [("read", 1), ("close",)]
    assert bridges[0].closed is True
    assert "backup FAILED" in out
    assert str(m.HYPERPRESET_WORDS) in out
    assert "VERDICT: PASS" not in out
    assert _backup_files(_backup_dir(tmp_path)) == []
