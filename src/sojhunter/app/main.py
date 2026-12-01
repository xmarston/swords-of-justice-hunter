"""Start-up: logging, priority, the web server and the app window, and the app's lifetime.

python -m sojhunter               # normal use
python -m sojhunter --no-window   # server only, open http://127.0.0.1:8765 yourself
python -m sojhunter --self-test   # check this install can run a hunt (exit code 0 = fine)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import pathlib
import subprocess
import sys
import threading
import time
import urllib.request
from typing import TYPE_CHECKING

from sojhunter import APP_NAME, __version__, i18n
from sojhunter import settings as cfg
from sojhunter.app.server import make_server
from sojhunter.app.state import DEFAULT_PORT, App
from sojhunter.app.window import NativeWindow, open_window, port_in_use, wait_listening
from sojhunter.paths import HOME, LOGS, UI, ffmpeg
from sojhunter.winutil import NO_WINDOW, above_normal_priority

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)
# Seconds to listen for an open window (it polls every second) before opening one.
REUSE_WAIT = 2.5
# Seconds the server may take to start listening.
LISTEN_TIMEOUT = 15.0
# Seconds a window may stay away after saying goodbye (a reload polls again at once).
BYE_GRACE = 8.0
# Seconds without any window, while no hunt runs, before the app quits.
IDLE_QUIT = 900.0
LOOP_PAUSE = 1.0
# Seconds to wait for the running app to take a request for an update check.
UPDATE_ASK_TIMEOUT = 3.0
FFMPEG_PROBE_TIMEOUT = 20.0
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _ffmpeg_output(ff: str, option: str) -> str:
    return subprocess.run(
        [ff, "-hide_banner", option],
        capture_output=True,
        text=True,
        timeout=FFMPEG_PROBE_TIMEOUT,
        creationflags=NO_WINDOW,
        check=False,
    ).stdout


def _ffmpeg_problems() -> list[str]:
    try:
        ff = ffmpeg()
        devices = _ffmpeg_output(ff, "-devices")
        build = _ffmpeg_output(ff, "-version")
    except (OSError, subprocess.SubprocessError) as e:
        return [f"ffmpeg: {e!r}"]
    problems = []
    if "dshow" not in devices:
        problems.append(f"{ff} cannot read capture cards (no dshow)")
    if "--enable-libx264" not in build:
        problems.append(f"{ff} cannot write clips (no libx264)")
    return problems


def self_test() -> int:
    """What the portable build needs to hunt, without any hardware. Logs each problem."""
    problems = []
    try:
        from sojhunter.hunt.runner import _sparkle_pool  # noqa: PLC0415 - a missing or renamed pool is a self-test problem, not a crash

        _sparkle_pool().shutdown()
    except Exception as e:  # noqa: BLE001 - a self-test reports any failure
        problems.append(f"sparkle worker processes: {e!r}")
    problems.extend(
        f"missing ui/{name}"
        for name in ("index.html", "app.js", "app.css", "icon.png")
        if not (UI / name).exists()
    )
    for code in i18n.LANGUAGES:
        i18n.set_language(code)
        if i18n.t("ui.start") == "ui.start":
            problems.append(f"missing translations: {code}")
    problems.extend(_ffmpeg_problems())
    for p in problems:
        log.error("self-test: %s", p)
    log.info("self-test %s", "FAILED" if problems else "passed")
    return 1 if problems else 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-window", action="store_true", help="only run the server")
    ap.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="web UI port (default %(default)s)",
    )
    ap.add_argument(
        "--self-test", action="store_true", help="check this install, then exit"
    )
    return ap.parse_args(argv)


def _setup_logging() -> None:
    """Log to data/logs/app-YYYYMMDD.log (a launcher tails it), and to the console if any."""
    LOGS.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.FileHandler(
            LOGS / f"app-{dt.date.today():%Y%m%d}.log", encoding="utf-8"
        )
    ]
    if sys.stdout:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, handlers=handlers)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def _background(target: Callable[[], object]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _serve(app: App, port: int) -> None:
    """Run the web server on this thread. It listens to the LAN only if the setting says so."""
    host = "0.0.0.0" if app.settings["lan"] else "127.0.0.1"  # noqa: S104 - the LAN option is meant to be reachable by phones
    log.info("UI on http://127.0.0.1:%s/ (host %s)", port, host)
    try:
        make_server(app).run(host=host, port=port, threaded=True, use_reloader=False)
    except BaseException:
        log.exception("web server crashed")


def _show_window(app: App, url: str) -> None:
    """Open the app window, unless a window from an earlier run is still polling us."""
    listening = time.monotonic()
    while time.monotonic() - listening < REUSE_WAIT and app.last_seen <= listening:
        time.sleep(0.1)
    if app.last_seen > listening:
        log.info("a window from an earlier run is still open: using it")
    else:
        open_window(url)


def ask_to_show(port: int) -> bool:
    """Ask the app already running on `port` to bring its own window up. False if it can't.

    An app shown in Edge (or an older version) has no window of its own to show: then
    the caller opens one onto it, as before.
    """
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/window/show", data=b"", method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=UPDATE_ASK_TIMEOUT) as r:  # noqa: S310 - our own local server
            return bool(json.loads(r.read(4096)).get("ok"))
    except (OSError, ValueError) as e:
        log.info("the running app could not show its window: %s", e)
        return False


def ask_for_update_check(port: int) -> None:
    """Ask the app already running on `port` to look for a newer release now.

    It checks at start and then once a day, so a release that came out while it runs
    would otherwise wait for the next day. Any failure is only logged: the window opens
    all the same.
    """
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/updates/check", data=b"", method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=UPDATE_ASK_TIMEOUT):  # noqa: S310 - our own local server
            pass
    except OSError as e:
        log.info("could not ask the running app to check for updates: %s", e)


def exit_reason(app: App, now: float) -> str | None:
    """Why the app should quit now, or None.

    msedge.exe hands the window to another process and exits at once, so its handle says
    nothing. The page tells us when it closes (a beacon) and polls every second: quit when
    it said goodbye and did not come back, or when nobody has looked for a long time
    while no hunt is running. A stop waiting for the user's check (a possible shiny)
    keeps the app open, so its live view is still there when they come to look.
    """
    if app.selfupdate.restart_now:
        return "restarting into the new version"
    if app.bye_at and app.last_seen < app.bye_at and now - app.bye_at > BYE_GRACE:
        return "window closed"
    idle = now - app.last_seen > IDLE_QUIT
    if idle and not app.running and not app.awaiting_review:
        return "no window for 15 min and no hunt running"
    return None


def _native_window(app: App, url: str) -> str | None:
    """Show the app in its own window until it closes; None if there can't be one.

    Closing the window ends the app, as closing the Edge window did. An update ends it
    too (the window closes and the new version opens a new one).
    """
    window = NativeWindow()
    app.bring_window_up = window.bring_to_front
    try:
        return window.run(
            url,
            lambda: (
                "restarting into the new version"
                if app.selfupdate.restart_now
                else None
            ),
        )
    finally:
        app.bring_window_up = None


def _run_app(port: int, *, no_window: bool) -> None:
    url = f"http://127.0.0.1:{port}/"
    app = App(port)
    app.selfupdate.read_result()
    _background(app.ensure_capture)
    _background(app.watch_pad)
    _background(app.updates.run)
    _background(lambda: _serve(app, port))
    try:
        if not wait_listening(port, LISTEN_TIMEOUT):
            log.error("server did not start listening on %s", port)
            return
        reason: str | None
        if no_window:  # no window to lose: only an update ends it
            while not app.selfupdate.restart_now:
                time.sleep(LOOP_PAUSE)
            reason = "restarting into the new version"
        elif reason := _native_window(app, url):
            pass
        else:  # no window of its own: an Edge window, alive while the page polls
            _show_window(app, url)
            while not (reason := exit_reason(app, time.monotonic())):
                time.sleep(LOOP_PAUSE)
        log.info(reason)
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()
        log.info("app exit")


def main() -> None:
    """Entry point of `python -m sojhunter` and of the portable .exe."""
    if sys.stdout is None:  # pythonw: no console; give libraries somewhere to print
        sys.stdout = sys.stderr = pathlib.Path(os.devnull).open("w", encoding="utf-8")  # noqa: SIM115 - kept open for the life of the process
    args = _parse_args()
    _setup_logging()
    log.info("%s %s, data in %s", APP_NAME, __version__, HOME)
    if not above_normal_priority():
        log.warning("could not raise the process priority")
    if args.self_test:
        sys.exit(self_test())
    i18n.set_language(cfg.load()["language"])
    if port_in_use(args.port):  # already running: just show it
        ask_for_update_check(args.port)
        if not args.no_window and not ask_to_show(args.port):
            open_window(f"http://127.0.0.1:{args.port}/")
        return
    _run_app(args.port, no_window=args.no_window)
