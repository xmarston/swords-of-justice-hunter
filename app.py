"""
Cobalion Hunter - desktop app.

A small local web server (the UI in ui/) shown in its own Edge app window:
live view from the capture card, Start/Stop, settings, encounter history and
Discord notifications.

    pythonw app.py              # normal use (the shortcut does this)
    python app.py --no-window   # server only, open http://127.0.0.1:8765 yourself
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import logging
import os
import pathlib
import socket
import statistics
import subprocess
import sys
import threading
import time
import winsound

import cv2
import numpy as np
import serial.tools.list_ports
from flask import Flask, Response, jsonify, request, send_from_directory

from hunter import notify
from hunter import settings as cfg
from hunter.capture import Capture
from hunter import controller as c
from hunter.detectors import classify
from hunter.pabotbase import PABotBase
from hunter.runner import Hunter as _H, above_normal_priority
from hunter.runner import DATA, LOGS, Hunter, Stats

ROOT = pathlib.Path(__file__).resolve().parent
UI = ROOT / "ui"
HISTORY = DATA / "encounters.jsonl"
PORT = 8765
EDGE = pathlib.Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

log = logging.getLogger("app")


def list_capture_devices() -> list[str]:
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-f", "dshow", "-list_devices", "true", "-i", "dummy"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                             creationflags=subprocess.CREATE_NO_WINDOW).stderr
    except Exception:  # noqa: BLE001
        return []
    names = []
    for line in out.splitlines():
        if "(video)" in line and '"' in line:
            names.append(line.split('"')[1])
    return names


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def probe_pad(port: str, fix: bool = False) -> dict:
    """Read-only check of the controller port: identify the ESP32 and ask whether the Switch
    sees it. Never presses anything and never changes controller mode or pairing."""
    def res(level, text):
        return {"level": level, "text": text, "port": port, "time": time.time()}
    if port not in {p.device for p in serial.tools.list_ports.comports()}:
        return res("bad", f"{port} no está conectado. ¿Está enchufado el ESP32 al PC?")
    # Right after plugging in, Windows lists the port a moment before it can be opened.
    for attempt in range(4):
        dev = PABotBase(port)
        try:
            dev.open()
            break
        except Exception:  # noqa: BLE001
            if attempt == 3:
                return res("bad", f"No puedo abrir {port}: lo está usando otro programa (¿SerialPrograms?).")
            time.sleep(1)
    try:
        try:
            info = dev.handshake()
        except Exception:  # noqa: BLE001
            return res("bad", f"{port} no responde como el mando (ESP32 con PABotBase). ¿Es otro puerto?")
        # After plugging in, the console takes ~3 s to accept the controller.
        deadline = time.monotonic() + 6
        while True:
            try:
                st = dev.status()
            except Exception:  # noqa: BLE001
                st = 0
            if st & 2:
                return res("ok", f"{info['board']} en {port}, conectado a la Switch.")
            if time.monotonic() > deadline:
                break
            time.sleep(0.3)
    finally:
        dev.close()
    if not fix:
        return res("warn", f"El ESP32 responde en {port}, pero la Switch no lo ve. "
                           "Pulsa Comprobar para reiniciarlo desde el PC.")
    log.info("controller not seen by the console: resetting the ESP32 on %s", port)
    try:
        c.hard_reset(port)
    except Exception:  # noqa: BLE001
        log.exception("reset failed")
    again = probe_pad(port)
    if again["level"] == "ok":
        return res("ok", f"Reiniciado desde el PC: {info['board']} en {port}, conectado a la Switch.")
    return res("warn", f"El ESP32 responde en {port}, pero la Switch no lo ve ni tras reiniciarlo. "
                       "¿Está encendida? Si lo está, desenchufa el ESP32 del PC y vuelve a enchufarlo.")


class App:
    def __init__(self):
        self.settings = cfg.load()
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()   # last /api/state poll from a window
        self.bye_at: float | None = None    # a window said it was closing
        self.pad = {"level": "checking", "text": "Comprobando el mando…", "port": None, "time": None}
        self.pad_lock = threading.Lock()    # a probe, the manual pad and the hunt never share the port
        self.manual: c.Controller | None = None    # manual pad connection, closed when idle
        self.manual_used = 0.0
        self.fresh_reset = False            # ESP32 just restarted: the console swallows the next press
        self.cap: Capture | None = None
        self.cap_error: str | None = None
        self.hunter: Hunter | None = None
        self.thread: threading.Thread | None = None
        self.stop_evt: threading.Event | None = None
        self.status = {"phase": None, "state": None}
        self.last_stop: dict | None = None
        self.encounters = collections.deque(maxlen=50)
        self.session_times: list[float] = []
        if HISTORY.exists():
            for line in HISTORY.read_text(encoding="utf-8").splitlines()[-50:]:
                try:
                    self.encounters.append(json.loads(line))
                except ValueError:
                    pass

    # ------------------------------------------------------------------ capture
    def ensure_capture(self) -> bool:
        with self.lock:
            if self.cap and self.cap.alive:
                return True
            try:
                self.cap = Capture(self.settings["capture"]).start()
                self.cap_error = None
                return True
            except Exception as e:  # noqa: BLE001
                self.cap = None
                self.cap_error = str(e)
                return False

    def restart_capture(self):
        with self.lock:
            if self.cap:
                self.cap.stop()
            self.cap = None
        self.ensure_capture()

    # ------------------------------------------------------------------ controller check
    def check_pad(self, fix: bool = False):
        """Read-only check. With fix=True (only from the user's Comprobar / Iniciar), an ESP32 the
        console no longer sees is restarted from the PC, which sends no input to the game."""
        with self.pad_lock:
            if self.running:
                return
            self._close_manual()
            port = self.settings["port"]
            self.pad = {"level": "checking", "text": f"Comprobando {port}…", "port": port, "time": None}
            self.pad = probe_pad(port, fix)
            if self.pad["text"].startswith("Reiniciado"):
                self.fresh_reset = True
            log.info("controller check: %s", self.pad["text"])

    # ------------------------------------------------------------------ manual pad (design option 1)
    MANUAL_KEYS = set(c.BUTTON_NAMES) | set(c.DPAD_NAMES)

    def _close_manual(self):
        if self.manual:
            try:
                self.manual.close()
            except Exception:  # noqa: BLE001
                pass
            self.manual = None

    def _manual_pad(self) -> c.Controller:
        if self.manual is None:
            self.manual = c.Controller(self.settings["port"]).connect(ready_timeout=3)
        self.manual_used = time.monotonic()
        return self.manual

    def _screen(self, after: float = 0.0) -> str | None:
        """Classified newest frame captured after the monotonic time `after`."""
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            _, stamp, jpg = self.cap.latest_jpeg() if self.cap else (0, 0, None)
            if jpg and stamp > after:
                img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
                return str(classify(img))
            time.sleep(0.03)
        return None

    def manual_press(self, key: str) -> tuple[bool, str]:
        """One short press, or a shortcut (FLEE, CLOSE), from the manual pad. Hunt must be stopped."""
        if key not in self.MANUAL_KEYS and key not in ("FLEE", "CLOSE"):
            return False, "Botón desconocido."
        with self.pad_lock:
            if self.running:
                return False, "Para la caza antes de usar el mando manual."
            try:
                pad = self._manual_pad()
            except Exception as e:  # noqa: BLE001
                self._close_manual()
                log.warning("manual pad connect failed: %s", e)
                return False, "La Switch no ve el mando. Pulsa Comprobar (arriba, en Ajustes) y prueba otra vez."
            note = ""
            if self.fresh_reset:
                self.fresh_reset = False
                note = " Es la primera tras reiniciar el mando: si la Switch no reacciona, pulsa otra vez."
            try:
                if key == "FLEE":
                    ok, msg = self._flee(pad)
                    return ok, msg
                if key == "CLOSE":
                    for _ in range(3):
                        _H._press(pad, "B")
                        time.sleep(0.5)
                    return True, "Enviado: B ×3." + note
                _H._press(pad, key)
                log.info("manual press %s", key)
                return True, f"Enviado: {key}." + note
            except Exception as e:  # noqa: BLE001
                self._close_manual()
                log.exception("manual press failed")
                return False, f"Error del mando: {e}"
            finally:
                self.manual_used = time.monotonic()

    def _flee(self, pad: c.Controller) -> tuple[bool, str]:
        """Cursor to HUIR and A, checking the screen after every press (like the hunter does)."""
        if not (self.cap and self.cap.alive):
            return False, "Sin imagen de la capturadora no puedo huir con seguridad."
        for _ in range(7):
            s = self._screen() or ""
            if not s.startswith("battle_menu:"):
                return False, "No veo el menú de combate (LUCHAR / POKÉMON / BOLSA / HUIR)."
            if s == "battle_menu:huir":
                _H._press(pad, "A")
                log.info("manual flee: A on HUIR")
                return True, "Huyendo del combate."
            _H._press(pad, "UP" if s == "battle_menu:luchar" else "DOWN")
            time.sleep(0.35)        # let the cursor move before looking again
        return False, "No consigo llevar el cursor a HUIR."

    def watch_pad(self):
        """Re-check when the port setting changes, the port appears or disappears, or a hunt ends.
        Not on a timer: opening the port every few seconds is pointless."""
        last = None
        while True:
            port = self.settings["port"]
            key = (port, port in {p.device for p in serial.tools.list_ports.comports()})
            if self.manual and time.monotonic() - self.manual_used > 15:
                with self.pad_lock:
                    if self.manual and time.monotonic() - self.manual_used > 15:
                        self._close_manual()
            if self.running:
                last = None
            elif key != last:
                last = key
                self.check_pad()
            time.sleep(2)

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    # ------------------------------------------------------------------ hunt
    def start(self) -> tuple[bool, str]:
        if self.running:
            return False, "Ya está cazando."
        if not self.ensure_capture():
            return False, f"No puedo abrir la capturadora: {self.cap_error}"
        s = self.settings
        self.check_pad(fix=True)        # fresh check (restarts an ignored ESP32): a clear reason beats a crash
        if self.pad["level"] != "ok":
            return False, self.pad["text"]
        self.last_stop = None
        self.session_times = []
        self.stop_evt = threading.Event()
        self.hunter = Hunter(s["port"], self.on_event, max_encounters=s["max_encounters"] or None,
                             save_clip=s["save_clip"], switch_capture=s["switch_capture"])

        def run():
            try:
                self.hunter.run(self.stop_evt, cap=self.cap)
            except Exception as e:  # noqa: BLE001
                log.exception("hunt crashed")
                self.on_event("stop", {"kind": "error", "reason": f"No se pudo iniciar: {e}", "clip": None,
                                       "snapshot": None})

        with self.pad_lock:             # wait for a check in progress to let go of the port
            self.thread = threading.Thread(target=run, daemon=True)
            self.thread.start()
        notify.send(s["discord_webhook"], "Caza iniciada",
                    f"Cobalion por el método del campamento. Encuentros hasta ahora: {Stats().data['encounters']}.")
        return True, "ok"

    def stop(self):
        if self.stop_evt:
            self.stop_evt.set()

    def on_event(self, kind, data):
        s = self.settings
        if kind == "status":
            self.status = {"phase": data["phase"], "state": data["state"]}
        elif kind == "encounter":
            r = data["result"]
            now = time.time()
            self.session_times.append(now)
            rec = {"n": data["n"], "time": dt.datetime.now().strftime("%H:%M:%S"),
                   "date": dt.date.today().isoformat(), "flee": r.flee,
                   "sparkle": round(r.max_sparkle, 2), "pa_alpha": round(r.verdict.alpha, 2),
                   "gap": round(r.timings["gap"], 3) if "gap" in r.timings else None,
                   "reasons": r.reasons}
            self.encounters.append(rec)
            DATA.mkdir(exist_ok=True)
            with HISTORY.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            every = s.get("discord_every") or 0
            if r.flee and every and data["n"] % every == 0:
                notify.send(s["discord_webhook"], f"{data['n']} encuentros",
                            f"Todo normal hasta ahora. Ritmo: {self.rate_text()}.")
        elif kind == "stop":
            self.last_stop = {"kind": data["kind"], "reason": data["reason"], "clip": data["clip"],
                              "time": dt.datetime.now().strftime("%H:%M:%S")}
            total = Stats().data["encounters"]
            snap = data.get("snapshot")
            small = None
            if snap:
                img = cv2.imdecode(np.frombuffer(snap, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85]) if img is not None else (False, None)
                small = buf.tobytes() if ok else None
            k = data["kind"]
            if k == "shiny":
                notify.send(s["discord_webhook"], "¡POSIBLE SHINY!", f"{data['reason']}\n\nEncuentros: {total}. "
                            "El programa está parado y no toca nada.", "shiny", small, mention=True,
                            video=data["clip"])
            elif k == "check":
                notify.send(s["discord_webhook"], "Parado: encuentro raro, revísalo",
                            f"{data['reason']}\n\nEncuentros: {total}.", "check", small, mention=True,
                            video=data["clip"])
            elif k == "error":
                notify.send(s["discord_webhook"], "Caza parada por un error",
                            f"{data['reason']}\n\nEncuentros: {total}.", "error", small, video=data["clip"])
            else:
                notify.send(s["discord_webhook"], "Caza parada", f"{data['reason']} Encuentros: {total}.", "user")
            if s["beep"] and k in ("shiny", "check"):
                threading.Thread(target=lambda: [winsound.Beep(f, 300) for f in (1200, 900) * 5],
                                 daemon=True).start()

    def rate_text(self) -> str:
        t = self.session_times
        if len(t) < 2:
            return "—"
        cycle = statistics.median(b - a for a, b in zip(t, t[1:]))
        return f"{cycle:.1f} s".replace(".", ",")

    # ------------------------------------------------------------------ API views
    def state(self) -> dict:
        s = self.settings
        ports = {p.device for p in serial.tools.list_ports.comports()}
        wh = s.get("discord_webhook") or ""
        return {
            "running": self.running,
            "phase": self.status["phase"] if self.running else None,
            "screen": self.status["state"] if self.running else None,
            "encounters": Stats().data["encounters"],
            "session": len(self.session_times),
            "rate": self.rate_text(),
            "last_stop": self.last_stop,
            "controller_ok": s["port"] in ports,
            "pad": ({"level": "ok", "text": f"En uso por la caza ({s['port']}).", "port": s["port"]}
                    if self.running else self.pad),
            "capture_ok": bool(self.cap and self.cap.alive),
            "capture_error": self.cap_error,
            "recent": list(self.encounters)[-12:][::-1],
            "settings": {**{k: v for k, v in s.items() if k != "discord_webhook"},
                         "discord_set": bool(wh), "discord_hint": ("…" + wh[-6:]) if wh else ""},
            "lan_url": f"http://{lan_ip()}:{PORT}" if s["lan"] else None,
        }

    def frame_jpeg(self, width=960) -> bytes | None:
        cap = self.cap
        if not cap or not cap.alive:
            return None
        jpg = cap.latest_jpeg()[2]
        if not jpg:
            return None
        img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
        if img is None:
            return None
        if img.shape[1] != width:
            img = cv2.resize(img, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
        return buf.tobytes() if ok else None


def make_server(app: App) -> Flask:
    web = Flask(__name__, static_folder=None)
    web.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0   # always revalidate the UI files

    @web.get("/")
    def index():
        return send_from_directory(UI, "index.html")

    @web.get("/ui/<path:name>")
    def static_files(name):
        return send_from_directory(UI, name)

    @web.get("/favicon.ico")
    def favicon():
        return send_from_directory(UI, "icon.ico")

    @web.get("/api/state")
    def api_state():
        app.last_seen = time.monotonic()
        return jsonify(app.state())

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
        return jsonify({
            "ports": [{"device": p.device, "label": f"{p.device} · {p.description}"}
                      for p in serial.tools.list_ports.comports()],
            "captures": list_capture_devices() if not app.running else [app.settings["capture"]],
        })

    @web.post("/api/settings")
    def api_settings():
        body = request.get_json(force=True) or {}
        new = dict(app.settings)
        for k in ("port", "capture"):
            if k in body and not app.running:
                new[k] = str(body[k])
        for k in ("beep", "save_clip", "switch_capture", "lan"):
            if k in body:
                new[k] = bool(body[k])
        for k in ("max_encounters", "discord_every"):
            if k in body:
                try:
                    v = int(body[k]) if body[k] not in (None, "") else None
                except (TypeError, ValueError):
                    v = None
                new[k] = v if v and v > 0 else (None if k == "max_encounters" else 0)
        if "discord_webhook" in body:
            wh = str(body["discord_webhook"]).strip()
            if wh and not wh.startswith("https://discord.com/api/webhooks/"):
                return jsonify({"ok": False, "message": "Eso no parece un webhook de Discord."}), 400
            new["discord_webhook"] = wh
        capture_changed = new["capture"] != app.settings["capture"]
        app.settings = cfg.save(new)
        if app.hunter:
            app.hunter.save_clip = app.settings["save_clip"]
            app.hunter.switch_capture = app.settings["switch_capture"]
            app.hunter.max_encounters = app.settings["max_encounters"] or None
        if capture_changed:
            threading.Thread(target=app.restart_capture, daemon=True).start()
        return jsonify({"ok": True})

    @web.post("/api/press")
    def api_press():
        key = str((request.get_json(force=True) or {}).get("key", ""))
        ok, msg = app.manual_press(key)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)

    @web.post("/api/check-pad")
    def api_check_pad():
        threading.Thread(target=app.check_pad, kwargs={"fix": True}, daemon=True).start()
        return jsonify({"ok": True})

    @web.post("/api/test-discord")
    def api_test_discord():
        ok, info = notify.send(app.settings["discord_webhook"], "Prueba de Cobalion Hunter",
                               "Si ves esto, los avisos funcionan.", wait=True)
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
        return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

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
                        yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                               + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                time.sleep(1 / 15)
        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame",
                        headers={"Cache-Control": "no-store"})

    return web


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def open_window(url: str) -> subprocess.Popen | None:
    if not EDGE.exists():
        import webbrowser
        webbrowser.open(url)
        return None
    profile = DATA / "window-profile"
    return subprocess.Popen([str(EDGE), f"--app={url}", f"--user-data-dir={profile}", "--window-size=1296,860",
                             "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])


def wait_listening(port: int, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if port_in_use(port):
            return True
        time.sleep(0.2)
    return False


def main():
    if sys.stdout is None:          # pythonw: no console; give libraries somewhere to print
        sys.stdout = sys.stderr = open(os.devnull, "w")
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-window", action="store_true", help="only run the server")
    args = ap.parse_args()

    LOGS.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(LOGS / f"app-{dt.date.today():%Y%m%d}.log", encoding="utf-8")]
                        + ([logging.StreamHandler()] if sys.stdout else []))
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    # The judge analyses ~540 full-HD frames per encounter on a thread pool. With other heavy
    # programs running (2026-11-30: a Unity batch run + WSL, 89 % CPU) it fell 4-7 s behind
    # and the hunter sat on the battle menu. Above normal keeps it ahead; it is mostly idle.
    if not above_normal_priority():
        log.warning("could not raise the process priority")
    url = f"http://127.0.0.1:{PORT}/"

    if port_in_use(PORT):          # already running: just show it
        if not args.no_window:
            open_window(url)
        return

    app = App()
    threading.Thread(target=app.ensure_capture, daemon=True).start()
    threading.Thread(target=app.watch_pad, daemon=True).start()
    host = "0.0.0.0" if app.settings["lan"] else "127.0.0.1"
    web = make_server(app)
    def serve():
        try:
            web.run(host=host, port=PORT, threaded=True, use_reloader=False)
        except BaseException:
            log.exception("web server crashed")
    threading.Thread(target=serve, daemon=True).start()
    log.info("UI on %s (host %s)", url, host)

    try:
        if not wait_listening(PORT, 15):
            log.error("server did not start listening on %s", PORT)
            return
        if args.no_window:
            while True:
                time.sleep(1)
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

if __name__ == "__main__":
    main()
