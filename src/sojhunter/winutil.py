"""Small Windows helpers (no-ops elsewhere)."""

from __future__ import annotations

import os
import subprocess

# Console programs (ffmpeg) open a console window when the app itself has none.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ABOVE_NORMAL = getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)
# Background work (near-miss clips) must never take CPU from the hunt.
IDLE = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)


def above_normal_priority() -> bool:
    """Run this process above normal priority, so other busy programs can't starve the hunt.

    The judge analyses ~540 full-HD frames per encounter. With heavy programs running
    (measured: a Unity batch run + WSL at 89 % CPU) it fell 4-7 s behind and the hunter
    sat on the battle menu. The app is idle most of the time, so this costs others little.
    """
    if os.name != "nt":
        return False
    import ctypes

    k = ctypes.windll.kernel32
    k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    # -1 is the current-process handle; as a plain int ctypes would cut it to 32 bits.
    return bool(
        k.SetPriorityClass(ctypes.c_void_p(-1), 0x8000)
    )  # ABOVE_NORMAL_PRIORITY_CLASS


def beep(pattern=(1200, 900) * 5, ms: int = 300):
    if os.name == "nt":
        import winsound

        for f in pattern:
            winsound.Beep(f, ms)
