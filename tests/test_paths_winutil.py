"""Tests for sojhunter.paths and sojhunter.winutil."""

from __future__ import annotations

import ctypes
import runpy
import subprocess
import sys
import types
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest

from sojhunter import paths, winutil

if TYPE_CHECKING:
    from pathlib import Path

ON_WINDOWS = sys.platform == "win32"
if ON_WINDOWS:
    import winsound


# ---------------------------------------------------------------- paths
def test_public_names_exist() -> None:
    for name in paths.__all__:
        assert hasattr(paths, name), name


def test_layout_is_under_home() -> None:
    assert paths.DATA == paths.HOME / "data"
    assert paths.LOGS == paths.DATA / "logs"
    assert paths.CLIPS == paths.DATA / "clips"
    assert paths.WINDOW_PROFILE == paths.DATA / "window-profile"
    assert paths.UI == paths.PACKAGE / "ui"
    assert paths.PACKAGE.name == "sojhunter"


def test_ffmpeg_prefers_the_bundled_exe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bundled = tmp_path / "ffmpeg" / "ffmpeg.exe"
    bundled.parent.mkdir()
    bundled.write_bytes(b"")
    monkeypatch.setattr(paths, "HOME", tmp_path)
    monkeypatch.setattr(paths.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    assert paths.ffmpeg() == str(bundled)


def test_ffmpeg_falls_back_to_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "HOME", tmp_path)
    monkeypatch.setattr(paths.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    assert paths.ffmpeg() == "/usr/bin/ffmpeg"


def test_ffmpeg_last_resort_is_the_bare_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "HOME", tmp_path)
    monkeypatch.setattr(paths.shutil, "which", lambda _name: None)
    assert paths.ffmpeg() == "ffmpeg"


def run_paths() -> dict[str, Any]:
    """Execute the module's top level afresh, without touching sys.modules."""
    return runpy.run_path(str(paths.PACKAGE / "paths.py"))


def test_home_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SOJHUNTER_HOME", str(tmp_path))
    monkeypatch.delattr(sys, "frozen", raising=False)
    ns = run_paths()
    assert ns["HOME"] == tmp_path.resolve()
    assert ns["DATA"] == tmp_path.resolve() / "data"
    assert ns["FROZEN"] is False


def test_home_defaults_to_the_current_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SOJHUNTER_HOME", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.chdir(tmp_path)
    assert run_paths()["HOME"] == tmp_path.resolve()


def test_frozen_build_lives_next_to_the_exe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exe = tmp_path / "app" / "hunter.exe"
    exe.parent.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setenv("SOJHUNTER_HOME", str(tmp_path / "ignored"))
    ns = run_paths()
    assert ns["FROZEN"] is True
    assert ns["HOME"] == exe.parent.resolve()


# ---------------------------------------------------------------- winutil
def test_flags_are_ints_and_match_subprocess() -> None:
    assert getattr(subprocess, "CREATE_NO_WINDOW", 0) == winutil.NO_WINDOW
    assert getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0) == winutil.ABOVE_NORMAL
    assert getattr(subprocess, "IDLE_PRIORITY_CLASS", 0) == winutil.IDLE
    if ON_WINDOWS:
        assert winutil.ABOVE_NORMAL == 0x8000
        assert winutil.IDLE == 0x40


@pytest.fixture
def not_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winutil, "sys", types.SimpleNamespace(platform="linux"))


@pytest.mark.usefixtures("not_windows")
def test_priority_is_a_no_op_off_windows() -> None:
    assert winutil.above_normal_priority() is False


@pytest.mark.usefixtures("not_windows")
def test_beep_is_silent_off_windows() -> None:
    winutil.beep()  # would play 10 tones on a real Windows machine


@pytest.mark.skipif(not ON_WINDOWS, reason="needs ctypes.WinDLL")
class TestWindows:
    def fake_kernel32(self, result: int) -> mock.MagicMock:
        k = mock.MagicMock()
        k.GetCurrentProcess.return_value = -1
        k.SetPriorityClass.return_value = result
        return k

    def test_priority_call(self, monkeypatch: pytest.MonkeyPatch) -> None:
        k = self.fake_kernel32(1)
        monkeypatch.setattr(winutil.ctypes, "WinDLL", lambda *_a, **_kw: k)
        assert winutil.above_normal_priority() is True
        k.SetPriorityClass.assert_called_once_with(-1, winutil.ABOVE_NORMAL)

    def test_priority_failure_is_reported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        k = self.fake_kernel32(0)
        monkeypatch.setattr(winutil.ctypes, "WinDLL", lambda *_a, **_kw: k)
        assert winutil.above_normal_priority() is False

    def test_private_dll_does_not_touch_the_shared_one(self) -> None:
        before = ctypes.windll.kernel32.SetPriorityClass.argtypes
        winutil.above_normal_priority()
        assert ctypes.windll.kernel32.SetPriorityClass.argtypes == before

    def test_beep_plays_the_pattern(self, monkeypatch: pytest.MonkeyPatch) -> None:
        played: list[tuple[int, int]] = []
        monkeypatch.setattr(winsound, "Beep", lambda f, ms: played.append((f, ms)))
        winutil.beep((440, 880), ms=10)
        assert played == [(440, 10), (880, 10)]
        played.clear()
        winutil.beep()
        assert len(played) == 10
