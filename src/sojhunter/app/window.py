"""The app window.

Its own window (pywebview: WebView2 on Windows), so nothing of a browser shows in it: no
Edge menus, sync or backup offers, visual search or Copilot. If that window can't be made
(no WebView2 runtime), Edge (or Chrome) in --app mode is the fallback.
"""

from __future__ import annotations

import logging
import os
import pathlib
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from typing import TYPE_CHECKING

from sojhunter import APP_NAME
from sojhunter.paths import DATA, UI, WINDOW_PROFILE

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

WINDOW_SIZE = "1296,860"
NATIVE_SIZE = (1296, 860)
NATIVE_MIN_SIZE = (900, 600)
NATIVE_STORAGE = DATA / "webview"  # the window's own cookies and storage
LISTEN_POLL = 0.2
WATCH_PAUSE = 0.5  # seconds between checks of `should_close`


class NativeWindow:
    """The app in its own window, while `run` lasts."""

    def __init__(self) -> None:
        self._window: object | None = None

    def bring_to_front(self) -> bool:
        """Show the window over the others (the .exe was opened again). False if none."""
        window = self._window
        if window is None:
            return False
        try:
            window.restore()  # type: ignore[attr-defined]
            window.show()  # type: ignore[attr-defined]
            # Windows won't let another process take the focus: on top for a moment
            # brings it up all the same.
            window.on_top = True  # type: ignore[attr-defined]
            window.on_top = False  # type: ignore[attr-defined]
        except Exception:
            log.exception("could not bring the window to the front")
            return False
        return True

    def run(self, url: str, should_close: Callable[[], str | None]) -> str | None:
        """Show `url` until the window is closed or `should_close` gives a reason.

        Must run on the main thread. Returns why it ended, or None if no window could
        be made (then nothing was shown).
        """
        try:
            import webview  # noqa: PLC0415 - heavy (.NET), only needed here

            if os.name == "nt":
                # Without the WebView2 runtime pywebview would quietly use Internet
                # Explorer, which can't run the page: the Edge window is better then.
                from webview.platforms import winforms  # noqa: PLC0415

                if winforms.renderer != "edgechromium":
                    log.warning(
                        "no WebView2 runtime (%s): using Edge", winforms.renderer
                    )
                    return None
        except Exception:
            log.exception("no native window (pywebview did not load)")
            return None
        window = webview.create_window(
            APP_NAME,
            url,
            width=NATIVE_SIZE[0],
            height=NATIVE_SIZE[1],
            min_size=NATIVE_MIN_SIZE,
            background_color="#0D1724",
        )
        reason = ["window closed"]
        shown = threading.Event()

        def watch() -> None:
            shown.set()
            self._window = window
            while window in webview.windows:
                why = should_close()
                if why:
                    reason[0] = why
                    window.destroy()
                    return
                time.sleep(WATCH_PAUSE)

        try:
            webview.start(
                watch,
                gui="edgechromium" if os.name == "nt" else None,
                private_mode=False,
                storage_path=str(NATIVE_STORAGE),
                icon=str(UI / "icon.ico") if os.name == "nt" else None,
            )
        except Exception:
            log.exception("the native window failed")
            if not shown.is_set():
                return None
        finally:
            self._window = None
        return reason[0]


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
