"""Small Windows helpers (no-ops elsewhere)."""

from __future__ import annotations

import logging
import subprocess
import sys
from typing import Final

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

log = logging.getLogger(__name__)

__all__ = ["ABOVE_NORMAL", "IDLE", "NO_WINDOW", "above_normal_priority", "beep"]

# Process creation flags. Console programs (ffmpeg) open a console window when the app
# itself has none. They are 0 off Windows, where subprocess lacks the constants.
NO_WINDOW: Final[int] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
#: Above-normal priority class (0x8000), also the value `SetPriorityClass` takes.
ABOVE_NORMAL: Final[int] = getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)
# Background work (near-miss clips) must never take CPU from the hunt.
IDLE: Final[int] = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)

DEFAULT_BEEP_PATTERN: Final[tuple[int, ...]] = (1200, 900) * 5
DEFAULT_BEEP_MS: Final[int] = 300


def above_normal_priority() -> bool:
    """Run this process above normal priority, so other busy programs can't starve the hunt.

    The judge analyses ~540 full-HD frames per encounter. With heavy programs running
    (measured: a Unity batch run + WSL at 89 % CPU) it fell 4-7 s behind and the hunter
    sat on the battle menu. The app is idle most of the time, so this costs others little.

    Returns:
        True if the priority was raised; False off Windows or if Windows refused.
    """
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    # GetCurrentProcess() is the pseudo-handle -1; HANDLE keeps it pointer-sized.
    ok = bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), ABOVE_NORMAL))
    if not ok:
        log.warning("could not raise priority (error %d)", ctypes.get_last_error())
    return ok


def beep(
    pattern: tuple[int, ...] = DEFAULT_BEEP_PATTERN, ms: int = DEFAULT_BEEP_MS
) -> None:
    """Play one beep per frequency (Hz) in ``pattern``, ``ms`` each. Silent off Windows."""
    if sys.platform != "win32":
        return
    import winsound  # noqa: PLC0415 - exists on Windows only

    for freq in pattern:
        winsound.Beep(freq, ms)
