"""The app window: Edge (or Chrome) in --app mode pointed at the local server."""

from __future__ import annotations

import os
import pathlib
import shutil
import socket
import subprocess
import time
import webbrowser

from sojhunter.paths import WINDOW_PROFILE

WINDOW_SIZE = "1296,860"
LISTEN_POLL = 0.2


def _app_browser() -> str | None:
    """A Chromium browser that supports --app windows: Edge (always on Windows 10/11), else Chrome."""
    roots = [
        os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
    ]
    for root in filter(None, roots):
        for rel in (
            r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
        ):
            p = pathlib.Path(root) / rel
            if p.exists():
                return str(p)
    return shutil.which("msedge") or shutil.which("chrome")


def port_in_use(port: int) -> bool:
    """Whether something already listens on 127.0.0.1:`port`."""
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def open_window(url: str) -> subprocess.Popen[bytes] | None:
    """Open `url` in an app window (or the default browser if there is no Edge/Chrome)."""
    browser = _app_browser()
    if not browser:
        webbrowser.open(url)
        return None
    return subprocess.Popen(
        [
            browser,
            f"--app={url}",
            f"--user-data-dir={WINDOW_PROFILE}",
            f"--window-size={WINDOW_SIZE}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate",
        ]
    )


def wait_listening(port: int, timeout: float) -> bool:
    """Wait up to `timeout` seconds for something to listen on `port`."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if port_in_use(port):
            return True
        time.sleep(LISTEN_POLL)
    return False
