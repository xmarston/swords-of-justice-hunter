"""Where the app keeps its files.

Portable build (PyInstaller): everything lives next to the .exe, so the folder can be
copied or unzipped anywhere. From source: the current folder, or SOJHUNTER_HOME.

    <home>/data/settings.json     settings (holds the Discord webhook: never commit it)
    <home>/data/stats.json        encounter counters
    <home>/data/encounters.jsonl  history shown in the table
    <home>/data/logs/             one log file per day
    <home>/data/clips/            last 20 s of video when a hunt stops on something odd
    <home>/ffmpeg/ffmpeg.exe      bundled ffmpeg (portable build); else ffmpeg from PATH
"""

from __future__ import annotations

import os
import pathlib
import shutil
import sys
from typing import Final

__all__ = [
    "CLIPS",
    "DATA",
    "FROZEN",
    "HOME",
    "LOGS",
    "PACKAGE",
    "UI",
    "WINDOW_PROFILE",
    "ffmpeg",
]

FROZEN: Final[bool] = bool(getattr(sys, "frozen", False))
PACKAGE: Final[pathlib.Path] = pathlib.Path(__file__).resolve().parent
UI: Final[pathlib.Path] = PACKAGE / "ui"

HOME: pathlib.Path
if FROZEN:
    HOME = pathlib.Path(sys.executable).resolve().parent
else:
    HOME = pathlib.Path(
        os.environ.get("SOJHUNTER_HOME") or pathlib.Path.cwd()
    ).resolve()

DATA: Final[pathlib.Path] = HOME / "data"
LOGS: Final[pathlib.Path] = DATA / "logs"
CLIPS: Final[pathlib.Path] = DATA / "clips"
WINDOW_PROFILE: Final[pathlib.Path] = DATA / "window-profile"


def ffmpeg() -> str:
    """The bundled ffmpeg if there is one, else the one on PATH."""
    bundled = HOME / "ffmpeg" / "ffmpeg.exe"
    if bundled.exists():
        return str(bundled)
    return shutil.which("ffmpeg") or "ffmpeg"
