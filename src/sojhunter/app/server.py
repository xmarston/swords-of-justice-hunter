"""Web routes for the UI (ui/) and its JSON API. All logic lives in state.App."""

from __future__ import annotations

import threading
import time

import serial.tools.list_ports
from flask import Flask, Response, jsonify, request, send_from_directory

from sojhunter import APP_NAME, i18n, notify
from sojhunter import settings as cfg
from sojhunter.hunt.runner import NEAR_MISS_KEEP, list_near_misses
from sojhunter.i18n import t
from sojhunter.paths import CLIPS, UI
from sojhunter.vision.capture import list_capture_devices
from sojhunter.app.state import App


def make_server(app: App) -> Flask:
    web = Flask(__name__, static_folder=None)
    web.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # always revalidate the UI files

    @web.get("/")
    def index():
        return send_from_directory(UI, "index.html")

    @web.get("/ui/<path:name>")
    def static_files(name):
        return send_from_directory(UI, name)

    @web.get("/clips/<name>")
    def clip(name):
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
    def api_near_misses():
        return jsonify(
            {
                "clips": list_near_misses(CLIPS) if CLIPS.is_dir() else [],
                "keep": NEAR_MISS_KEEP,
            }
        )

    @web.get("/favicon.ico")
    def favicon():
        return send_from_directory(UI, "icon.ico")

    @web.get("/api/state")
    def api_state():
        app.last_seen = time.monotonic()
        return jsonify(app.state())

    @web.get("/api/i18n")
    def api_i18n():
        return jsonify(
            {
                "lang": i18n.language(),
                "languages": i18n.LANGUAGES,
                "strings": i18n.strings(),
            }
        )

    @web.post("/api/bye")
    def api_bye():
        app.bye_at = time.monotonic()
        return ("", 204)

    @web.post("/api/start")
    def api_start():
        ok, msg = app.start()
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/stop")
    def api_stop():
        app.stop()
        return jsonify({"ok": True})

    @web.get("/api/options")
    def api_options():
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

    @web.post("/api/settings")
    def api_settings():
        body = request.get_json(force=True) or {}
        new = dict(app.settings)
        for k in ("port", "capture"):
            if k in body and not app.running:
                new[k] = str(body[k])
        for k in (
            "beep",
            "save_clip",
            "switch_capture",
            "lan",
            "setup_done",
            "near_miss_clips",
        ):
            if k in body:
                new[k] = bool(body[k])
        if "camp_slot" in body and not app.running:
            try:
                slot = int(body["camp_slot"])
            except (TypeError, ValueError):
                slot = -1
            if not 0 <= slot <= 9:
                return jsonify({"ok": False, "message": t("settings.camp_range")}), 400
            new["camp_slot"] = slot
        for k in ("max_encounters", "discord_every"):
            if k in body:
                try:
                    v = int(body[k]) if body[k] not in (None, "") else None
                except (TypeError, ValueError):
                    v = None
                new[k] = v if v and v > 0 else (None if k == "max_encounters" else 0)
        if "near_miss_at" in body:
            lo, hi = cfg.NEAR_MISS_RANGE
            try:
                v = round(float(body["near_miss_at"]), 2)
            except (TypeError, ValueError):
                v = -1.0
            if not lo <= v <= hi:
                comma = (
                    (lambda x: str(x).replace(".", ","))
                    if i18n.language() == "es"
                    else str
                )
                msg = t("settings.near_miss_range", low=comma(lo), high=comma(hi))
                return jsonify({"ok": False, "message": msg}), 400
            new["near_miss_at"] = v
        if "discord_webhook" in body:
            wh = str(body["discord_webhook"]).strip()
            if wh and not wh.startswith("https://discord.com/api/webhooks/"):
                return jsonify({"ok": False, "message": t("settings.bad_webhook")}), 400
            new["discord_webhook"] = wh
        if "language" in body:
            lang = body["language"]
            if lang not in ("", *i18n.LANGUAGES):
                return jsonify(
                    {"ok": False, "message": t("settings.bad_language")}
                ), 400
            new["language"] = lang
        capture_changed = new["capture"] != app.settings["capture"]
        app.settings = cfg.save(new)
        i18n.set_language(app.settings["language"])
        if app.hunter:
            app.hunter.save_clip = app.settings["save_clip"]
            app.hunter.switch_capture = app.settings["switch_capture"]
            app.hunter.max_encounters = app.settings["max_encounters"] or None
            app.hunter.near_miss_at = cfg.near_miss_at(app.settings)
        if capture_changed:
            threading.Thread(target=app.restart_capture, daemon=True).start()
        return jsonify({"ok": True})

    @web.get("/api/profiles")
    def api_profiles():
        return jsonify({"current": app.profile.id, "profiles": app.profile_list()})

    @web.post("/api/profiles")
    def api_new_profile():
        body = request.get_json(force=True) or {}
        ok, msg = app.new_profile(
            str(body.get("name", "")), str(body.get("target", ""))
        )
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/profiles/select")
    def api_select_profile():
        ok, msg = app.select_profile(
            str((request.get_json(force=True) or {}).get("id", ""))
        )
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/profiles/recalibrate")
    def api_recalibrate():
        ok, msg = app.recalibrate()
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/press")
    def api_press():
        key = str((request.get_json(force=True) or {}).get("key", ""))
        ok, msg = app.manual_press(key)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/resume")
    def api_resume():
        ok, msg = app.resume()
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/check-pad")
    def api_check_pad():
        threading.Thread(
            target=app.check_pad, kwargs={"fix": True}, daemon=True
        ).start()
        return jsonify({"ok": True})

    @web.post("/api/test-discord")
    def api_test_discord():
        ok, info = notify.send(
            app.settings["discord_webhook"],
            t("discord.test_title", app=APP_NAME),
            t("discord.test_text"),
            wait=True,
        )
        return jsonify({"ok": ok, "message": info}), (200 if ok else 502)

    @web.post("/api/retry-capture")
    def api_retry_capture():
        app.restart_capture()
        return jsonify({"ok": app.cap is not None, "message": app.cap_error})

    @web.get("/snapshot.jpg")
    def snapshot():
        data = app.frame_jpeg()
        if not data:
            return Response(status=503)
        return Response(
            data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"}
        )

    @web.get("/stream.mjpg")
    def stream():
        def gen():
            last = None
            while True:
                cap = app.cap
                idx = cap.latest_jpeg()[0] if cap and cap.alive else None
                if idx is not None and idx != last:
                    last = idx
                    data = app.frame_jpeg()
                    if data:
                        yield (
                            b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            + str(len(data)).encode()
                            + b"\r\n\r\n"
                            + data
                            + b"\r\n"
                        )
                time.sleep(1 / 15)

        return Response(
            gen(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )

    return web
