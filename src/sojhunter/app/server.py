"""Web routes for the UI (ui/) and its JSON API. All logic lives in state.App.

The server only talks to this PC's own browser (and to phones on the LAN when that is
switched on), so every request is checked first: see `make_server`.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import serial.tools.list_ports
from flask import Flask, Response, jsonify, request, send_from_directory

from sojhunter import APP_NAME, __version__, i18n, notify
from sojhunter.app.state import lan_ip
from sojhunter.hunt.runner import NEAR_MISS_KEEP, list_near_misses
from sojhunter.i18n import t
from sojhunter.paths import CLIPS, UI
from sojhunter.vision.capture import list_capture_devices

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sojhunter.app.state import App

log = logging.getLogger(__name__)

STREAM_FPS = 15
VERSION_MARK = "__VERSION__"  # in ui/index.html, replaced by the app version
HTTP_DEFAULT_PORT = 80
LOCAL_NAMES = frozenset({"127.0.0.1", "localhost"})
HOST_RE = re.compile(r"^(?P<name>[a-z0-9.-]+)(?::(?P<port>\d{1,5}))?$")

Reply = Response | tuple[Response, int] | tuple[str, int]


class BadBodyError(Exception):
    """The request body is not the JSON object the route needs."""


def _json_body() -> dict[str, Any]:
    """The JSON object the request carries, else BadBodyError (a 400).

    The Content-Type is not checked: the UI's other POSTs (start, stop, bye) have no body.
    """
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        raise BadBodyError
    return body


def _answer(result: tuple[bool, str], *, status_bad: int = 409) -> Reply:
    """The JSON reply for an action's (ok, message): 200, or `status_bad` if it failed."""
    ok, message = result
    return jsonify({"ok": ok, "message": message}), (200 if ok else status_bad)


def host_allowed(app: object, host: str) -> bool:
    """Whether `host` (a Host header) names this server.

    127.0.0.1 and localhost on the app's port, and the PC's LAN address when the LAN
    option is on. A bare fake without `http_port` is not held to a port.
    """
    m = HOST_RE.match(host.lower())
    if not m:
        return False
    expected = getattr(app, "http_port", None)
    port = int(m["port"]) if m["port"] else HTTP_DEFAULT_PORT
    if expected is not None and port != expected:
        return False
    if m["name"] in LOCAL_NAMES:
        return True
    settings = getattr(app, "settings", None) or {}
    return bool(settings.get("lan")) and m["name"] == lan_ip()


def origin_matches(origin: str, host: str) -> bool:
    """Whether an Origin header is this very server (same scheme://host:port as Host)."""
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.netloc.lower() == host.lower()


def make_server(app: App) -> Flask:
    """The Flask app serving the UI and the API for `app`.

    Every request must carry a Host naming this server and, if it has an Origin, one
    that matches the Host. That keeps other web pages (cross-site requests) and DNS
    rebinding from driving the hunt. No Content-Type is required.
    """
    web = Flask(__name__, static_folder=None)
    web.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # always revalidate the UI files

    @web.before_request
    def guard() -> Response | None:
        host = request.headers.get("Host", "")
        origin = request.headers.get("Origin")
        if not host_allowed(app, host) or (
            origin is not None and not origin_matches(origin, host)
        ):
            log.warning(
                "refused %s %s (Host %r, Origin %r)",
                request.method,
                request.path,
                host,
                origin,
            )
            return Response("forbidden", status=403, mimetype="text/plain")
        return None

    @web.errorhandler(BadBodyError)
    def bad_body(_: BadBodyError) -> Reply:
        return jsonify({"ok": False, "message": t("settings.bad_body")}), 400

    _pages(web)
    _state_routes(web, app)
    _hunt_actions(web, app)
    _config_actions(web, app)
    _app_actions(web, app)
    _video(web, app)
    return web


def _pages(web: Flask) -> None:
    """The UI's files and the near-miss clips."""

    @web.get("/")
    def index() -> Response:
        # The page asks for its icon, script and style with the version in the URL, so an
        # update is never served from an old cache: the app window (Edge) kept showing the
        # previous icon in the taskbar after an update otherwise.
        page = (UI / "index.html").read_text(encoding="utf-8")
        return Response(
            page.replace(VERSION_MARK, __version__),
            mimetype="text/html",
            headers={"Cache-Control": "no-cache"},
        )

    @web.get("/ui/<path:name>")
    def static_files(name: str) -> Response:
        return send_from_directory(UI, name)

    @web.get("/clips/<name>")
    def clip(name: str) -> Response:
        # Only the app's own clips: a plain file name, no folders.
        if (
            not name.endswith(".mp4")
            or "/" in name
            or "\\" in name
            or not (CLIPS / name).is_file()
        ):
            return Response(status=404)
        return send_from_directory(CLIPS, name, mimetype="video/mp4")

    @web.get("/api/near-misses")
    def api_near_misses() -> Response:
        return jsonify(
            {
                "clips": list_near_misses(CLIPS) if CLIPS.is_dir() else [],
                "keep": NEAR_MISS_KEEP,
            }
        )

    @web.get("/favicon.ico")
    def favicon() -> Response:
        return send_from_directory(UI, "icon.ico")


def _state_routes(web: Flask, app: App) -> None:
    """What the UI reads: state, texts, options."""

    @web.get("/api/state")
    def api_state() -> Response:
        app.window_polled()
        return jsonify(app.state())

    @web.get("/api/i18n")
    def api_i18n() -> Response:
        return jsonify(
            {
                "lang": i18n.language(),
                "languages": i18n.LANGUAGES,
                "strings": i18n.strings(),
            }
        )

    @web.post("/api/bye")
    def api_bye() -> Reply:
        app.window_said_bye()
        return "", 204


def _hunt_actions(web: Flask, app: App) -> None:
    """What the UI does to the hunt, the controller and the capture card."""

    @web.post("/api/start")
    def api_start() -> Reply:
        return _answer(app.start())

    @web.post("/api/stop")
    def api_stop() -> Response:
        app.stop()
        return jsonify({"ok": True})

    @web.get("/api/options")
    def api_options() -> Response:
        return jsonify(
            {
                "ports": [
                    {"device": p.device, "label": f"{p.device} · {p.description}"}
                    for p in serial.tools.list_ports.comports()
                ],
                "captures": list_capture_devices()
                if not app.running
                else [app.settings["capture"]],
            }
        )

    @web.post("/api/press")
    def api_press() -> Reply:
        return _answer(app.manual_press(str(_json_body().get("key", ""))))

    @web.post("/api/catch")
    def api_catch() -> Reply:
        return _answer(app.catch(str(_json_body().get("action", ""))))

    @web.post("/api/resume")
    def api_resume() -> Reply:
        return _answer(app.resume())

    @web.post("/api/check-pad")
    def api_check_pad() -> Response:
        threading.Thread(
            target=app.check_pad, kwargs={"fix": True}, daemon=True
        ).start()
        return jsonify({"ok": True})

    @web.post("/api/retry-capture")
    def api_retry_capture() -> Response:
        app.restart_capture()
        return jsonify({"ok": app.cap is not None, "message": app.cap_error})


def _config_actions(web: Flask, app: App) -> None:
    """Settings, profiles and the Discord test."""

    @web.post("/api/settings")
    def api_settings() -> Reply:
        ok, message = app.update_settings(_json_body())
        if not ok:
            return jsonify({"ok": False, "message": message}), 400
        return jsonify({"ok": True})

    @web.get("/api/profiles")
    def api_profiles() -> Response:
        return jsonify({"current": app.profile.id, "profiles": app.profile_list()})

    @web.post("/api/profiles")
    def api_new_profile() -> Reply:
        body = _json_body()
        return _answer(
            app.new_profile(str(body.get("name", "")), str(body.get("target", "")))
        )

    @web.post("/api/profiles/select")
    def api_select_profile() -> Reply:
        return _answer(app.select_profile(str(_json_body().get("id", ""))))

    @web.post("/api/profiles/recalibrate")
    def api_recalibrate() -> Reply:
        return _answer(app.recalibrate())

    @web.post("/api/test-discord")
    def api_test_discord() -> Reply:
        ok, info = notify.send(
            app.settings["discord_webhook"],
            t("discord.test_title", app=APP_NAME),
            t("discord.test_text"),
            wait=True,
        )
        return _answer((ok, info), status_bad=502)


def _app_actions(web: Flask, app: App) -> None:
    """Updates and the app's own window."""

    @web.post("/api/update/install")
    def api_install_update() -> Reply:
        return _answer(app.install_update())

    @web.post("/api/update/cancel")
    def api_cancel_update() -> Response:
        app.selfupdate.cancel()
        return jsonify({"ok": True})

    @web.post("/api/update/dismiss")
    def api_dismiss_update() -> Response:
        app.selfupdate.dismiss()
        return jsonify({"ok": True})

    @web.post("/api/window/show")
    def api_show_window() -> Response:
        # The .exe opened again while the app runs: bring the app's own window up.
        show = app.bring_window_up
        return jsonify({"ok": bool(show and show())})

    @web.post("/api/updates/check")
    def api_check_updates() -> Response:
        # The .exe opened again while the app runs asks for this before showing the window.
        return jsonify({"ok": True, "checking": app.updates.recheck()})


def _frame_or_none(app: App) -> bytes | None:
    """The newest frame; one that cannot be encoded is logged and skipped."""
    try:
        return app.frame_jpeg()
    except Exception:
        log.exception("could not encode a frame")
        time.sleep(1)
        return None


def _video(web: Flask, app: App) -> None:
    """The live view."""

    @web.get("/snapshot.jpg")
    def snapshot() -> Response:
        data = app.frame_jpeg()
        if not data:
            return Response(status=503)
        return Response(
            data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"}
        )

    @web.get("/stream.mjpg")
    def stream() -> Response:
        def gen() -> Iterator[bytes]:
            last = None
            while True:
                cap = app.cap
                idx = cap.latest_jpeg()[0] if cap and cap.alive else None
                if idx is not None and idx != last:
                    last = idx
                    data = _frame_or_none(app)
                    if data:
                        yield (
                            b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            + str(len(data)).encode()
                            + b"\r\n\r\n"
                            + data
                            + b"\r\n"
                        )
                time.sleep(1 / STREAM_FPS)

        return Response(
            gen(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )
