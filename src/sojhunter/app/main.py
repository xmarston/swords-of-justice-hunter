"""Start-up: logging, priority, the web server and the app window, and the app's lifetime.

python -m sojhunter               # normal use
python -m sojhunter --no-window   # server only, open http://127.0.0.1:8765 yourself
python -m sojhunter --self-test   # check this install can run a hunt (exit code 0 = fine)
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import subprocess
import sys
import threading
import time

from sojhunter import APP_NAME, __version__, i18n
from sojhunter import settings as cfg
from sojhunter.paths import HOME, LOGS, UI, ffmpeg
from sojhunter.winutil import NO_WINDOW, above_normal_priority
from sojhunter.app.server import make_server
from sojhunter.app.state import DEFAULT_PORT, App
from sojhunter.app.window import open_window, port_in_use, wait_listening

log = logging.getLogger("app")
REUSE_WAIT = 2.5  # seconds to listen for an open window (it polls every second) before opening one


def self_test() -> int:
    """What the portable build needs to hunt, without any hardware. Logs each problem."""
    problems = []
    try:
        from sojhunter.hunt.runner import _sparkle_pool

        _sparkle_pool().shutdown()
    except Exception as e:
        problems.append(f"sparkle worker processes: {e!r}")
    for name in ("index.html", "app.js", "app.css", "icon.svg"):
        if not (UI / name).exists():
            problems.append(f"missing ui/{name}")
    for code in i18n.LANGUAGES:
        i18n.set_language(code)
        if i18n.t("ui.start") == "ui.start":
            problems.append(f"missing translations: {code}")
    try:
        ff = ffmpeg()
        devices = subprocess.run(
            [ff, "-hide_banner", "-devices"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=NO_WINDOW,
        ).stdout
        build = subprocess.run(
            [ff, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=NO_WINDOW,
        ).stdout
        if "dshow" not in devices:
            problems.append(f"{ff} cannot read capture cards (no dshow)")
        if "--enable-libx264" not in build:
            problems.append(f"{ff} cannot write clips (no libx264)")
    except (OSError, subprocess.SubprocessError) as e:
        problems.append(f"ffmpeg: {e!r}")
    for p in problems:
        log.error("self-test: %s", p)
    log.info("self-test %s", "FAILED" if problems else "passed")
    return 1 if problems else 0


def main():
    if sys.stdout is None:  # pythonw: no console; give libraries somewhere to print
        sys.stdout = sys.stderr = open(os.devnull, "w")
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
    args = ap.parse_args()

    LOGS.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(
                LOGS / f"app-{dt.date.today():%Y%m%d}.log", encoding="utf-8"
            )
        ]
        + ([logging.StreamHandler()] if sys.stdout else []),
    )
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    log.info("%s %s, data in %s", APP_NAME, __version__, HOME)
    if not above_normal_priority():
        log.warning("could not raise the process priority")
    if args.self_test:
        sys.exit(self_test())
    i18n.set_language(cfg.load()["language"])
    port = args.port
    url = f"http://127.0.0.1:{port}/"

    if port_in_use(port):  # already running: just show it
        if not args.no_window:
            open_window(url)
        return

    app = App(port)
    threading.Thread(target=app.ensure_capture, daemon=True).start()
    threading.Thread(target=app.watch_pad, daemon=True).start()
    host = "0.0.0.0" if app.settings["lan"] else "127.0.0.1"
    web = make_server(app)

    def serve():
        try:
            web.run(host=host, port=port, threaded=True, use_reloader=False)
        except BaseException:
            log.exception("web server crashed")

    threading.Thread(target=serve, daemon=True).start()
    log.info("UI on %s (host %s)", url, host)

    try:
        if not wait_listening(port, 15):
            log.error("server did not start listening on %s", port)
            return
        if args.no_window:
            while True:
                time.sleep(1)
        # A window left open by an earlier run keeps polling this port: reuse it instead of
        # stacking a new window on top every time the app starts.
        listening = time.monotonic()
        while time.monotonic() - listening < REUSE_WAIT and app.last_seen <= listening:
            time.sleep(0.1)
        if app.last_seen > listening:
            log.info("a window from an earlier run is still open: using it")
        else:
            open_window(url)
        # msedge.exe hands the window to another process and exits at once, so its handle
        # says nothing.  The page tells us when it closes (beacon) and polls every second;
        # quit when it said goodbye and did not come back (a reload polls again at once),
        # or when nobody has looked for a long time while no hunt is running.
        while True:
            time.sleep(1)
            now = time.monotonic()
            if app.bye_at and app.last_seen < app.bye_at and now - app.bye_at > 8:
                log.info("window closed")
                break
            if not app.running and now - app.last_seen > 900:
                log.info("no window for 15 min and no hunt running")
                break
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        if app.thread:
            app.thread.join(15)
        with app.pad_lock:
            app._close_manual()
        if app.cap:
            app.cap.stop()
        log.info("app exit")
