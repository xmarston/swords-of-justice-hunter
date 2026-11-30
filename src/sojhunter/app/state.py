"""
The app's state: capture card, controller checks, the manual pad, the running hunt and
what the UI shows. The web routes (server.py) only call into this.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import socket
import statistics
import threading
import time

import cv2
import numpy as np
import serial.tools.list_ports

from .. import notify
from .. import settings as cfg
from ..device import controller as c
from ..device.pabotbase import PABotBase
from ..hunt import profiles
from ..hunt.runner import Hunter
from ..i18n import language, t
from ..paths import DATA
from ..vision.capture import Capture
from ..vision.detectors import classify
from ..winutil import beep

HISTORY = DATA / "encounters.jsonl"
DEFAULT_PORT = 8765
RESUME_WAIT = 15.0  # seconds from the A on HUIR until the map must be back

log = logging.getLogger("app")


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

    def res(level, key, **kw):
        # key and kw are kept so state() can show the text again if the language changes
        return {
            "level": level,
            "key": key,
            "kw": kw,
            "text": t(key, **kw),
            "port": port,
            "time": time.time(),
        }

    if not port:
        return res("bad", "pad.port_missing")
    if port not in {p.device for p in serial.tools.list_ports.comports()}:
        return res("bad", "pad.not_connected", port=port)
    # Right after plugging in, Windows lists the port a moment before it can be opened.
    for attempt in range(4):
        dev = PABotBase(port)
        try:
            dev.open()
            break
        except Exception:  # noqa: BLE001
            if attempt == 3:
                return res("bad", "pad.cannot_open", port=port)
            time.sleep(1)
    try:
        try:
            info = dev.handshake()
        except Exception:  # noqa: BLE001
            return res("bad", "pad.no_response", port=port)
        # After plugging in, the console takes ~3 s to accept the controller.
        deadline = time.monotonic() + 6
        while True:
            try:
                st = dev.status()
            except Exception:  # noqa: BLE001
                st = 0
            if st & 2:
                return res("ok", "pad.ok", board=info["board"], port=port)
            if time.monotonic() > deadline:
                break
            time.sleep(0.3)
    finally:
        dev.close()
    if not fix:
        return res("warn", "pad.not_seen", port=port)
    log.info("controller not seen by the console: resetting the ESP32 on %s", port)
    try:
        c.hard_reset(port)
    except Exception:  # noqa: BLE001
        log.exception("reset failed")
    again = probe_pad(port)
    if again["level"] == "ok":
        res_ok = res("ok", "pad.reset_ok", board=info["board"], port=port)
        res_ok["reset"] = True  # the ESP32 was just restarted
        return res_ok
    return res("warn", "pad.reset_failed", port=port)


class App:
    def __init__(self, http_port: int = DEFAULT_PORT):
        self.http_port = http_port
        self.settings = cfg.load()
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()  # last /api/state poll from a window
        self.bye_at: float | None = None  # a window said it was closing
        self.pad = {
            "level": "checking",
            "key": "pad.checking",
            "kw": {},
            "text": t("pad.checking"),
            "port": None,
            "time": None,
        }
        self.pad_lock = (
            threading.Lock()
        )  # a probe, the manual pad and the hunt never share the port
        self.manual: c.Controller | None = (
            None  # manual pad connection, closed when idle
        )
        self.manual_used = 0.0
        self.fresh_reset = (
            False  # ESP32 just restarted: the console swallows the next press
        )
        self.cap: Capture | None = None
        self.cap_error: str | None = None
        self.hunter: Hunter | None = None
        self.thread: threading.Thread | None = None
        self.stop_evt: threading.Event | None = None
        self.status = {"phase": None, "state": None, "calibration": None}
        self.profile = profiles.current(self.settings.get("profile"))
        if self.settings.get("profile") != self.profile.id:
            self.settings = cfg.save({**self.settings, "profile": self.profile.id})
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
            if not self.settings["capture"]:
                self.cap, self.cap_error = None, t("capture.choose")
                return False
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
            self.pad = {
                "level": "checking",
                "key": "pad.checking_port",
                "kw": {"port": port},
                "text": t("pad.checking_port", port=port),
                "port": port,
                "time": None,
            }
            self.pad = probe_pad(port, fix)
            if self.pad.get("reset"):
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
                img = cv2.imdecode(
                    np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2
                )
                return str(classify(img))
            time.sleep(0.03)
        return None

    def manual_press(self, key: str) -> tuple[bool, str]:
        """One short press, or a shortcut (FLEE, CLOSE), from the manual pad. Hunt must be stopped."""
        if key not in self.MANUAL_KEYS and key not in ("FLEE", "CLOSE"):
            return False, t("manual.unknown_key")
        with self.pad_lock:
            if self.running:
                return False, t("manual.stop_first")
            try:
                pad = self._manual_pad()
            except Exception as e:  # noqa: BLE001
                self._close_manual()
                log.warning("manual pad connect failed: %s", e)
                return False, t("manual.not_seen")
            note = ""
            if self.fresh_reset:
                self.fresh_reset = False
                note = " " + t("manual.first_press")
            try:
                if key == "FLEE":
                    ok, msg = self._flee(pad)
                    return ok, msg
                if key == "CLOSE":
                    for _ in range(3):
                        Hunter._press(pad, "B")
                        time.sleep(0.5)
                    return True, t("manual.sent_close") + note
                Hunter._press(pad, key)
                log.info("manual press %s", key)
                return True, t("manual.sent", button=key) + note
            except Exception as e:  # noqa: BLE001
                self._close_manual()
                log.exception("manual press failed")
                return False, t("manual.error", error=e)
            finally:
                self.manual_used = time.monotonic()

    def resume(self) -> tuple[bool, str]:
        """After a "check" stop the user judged not shiny: flee, wait for the map, hunt again."""
        if self.running:
            return False, t("start.already")
        if self.last_stop and self.last_stop["kind"] == "shiny":
            return False, t("resume.shiny")
        ok, msg = self.manual_press("FLEE")
        if not ok:
            return False, msg
        deadline = time.monotonic() + RESUME_WAIT
        while (self._screen() or "") != "overworld":
            if time.monotonic() > deadline:
                return False, t("resume.no_map")
            time.sleep(0.25)
        return self.start()

    def _flee(self, pad: c.Controller) -> tuple[bool, str]:
        """Cursor to HUIR and A, checking the screen after every press (like the hunter does)."""
        if not (self.cap and self.cap.alive):
            return False, t("manual.flee_no_capture")
        for _ in range(7):
            s = self._screen() or ""
            if not s.startswith("battle_menu:"):
                return False, t("manual.flee_no_menu")
            if s == "battle_menu:run":
                Hunter._press(pad, "A")
                log.info("manual flee: A on HUIR")
                return True, t("manual.fleeing")
            Hunter._press(pad, "UP" if s == "battle_menu:fight" else "DOWN")
            time.sleep(0.35)  # let the cursor move before looking again
        return False, t("manual.flee_cursor")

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
            return False, t("start.already")
        if not self.ensure_capture():
            return False, t("start.capture_failed", error=self.cap_error)
        s = self.settings
        self.check_pad(
            fix=True
        )  # fresh check (restarts an ignored ESP32): a clear reason beats a crash
        if self.pad["level"] != "ok":
            return False, self.pad["text"]
        self.last_stop = None
        self.session_times = []
        self.stop_evt = threading.Event()
        self.profile = profiles.current(
            self.profile.id
        )  # pick up edits made while stopped
        self.hunter = Hunter(
            s["port"],
            self.profile,
            s["camp_slot"],
            self.on_event,
            max_encounters=s["max_encounters"] or None,
            save_clip=s["save_clip"],
            switch_capture=s["switch_capture"],
            near_miss_at=cfg.near_miss_at(s),
        )

        def run():
            try:
                self.hunter.run(self.stop_evt, cap=self.cap)
            except Exception as e:  # noqa: BLE001
                log.exception("hunt crashed")
                self.on_event(
                    "stop",
                    {
                        "kind": "error",
                        "reason": t("start.crashed", error=e),
                        "clip": None,
                        "snapshot": None,
                    },
                )

        with self.pad_lock:  # wait for a check in progress to let go of the port
            self.thread = threading.Thread(target=run, daemon=True)
            self.thread.start()
        notify.send(
            s["discord_webhook"],
            t("discord.started_title"),
            t("discord.started_text", name=self.profile.name, n=self.profile.encounters)
            + ("" if self.profile.timings else " " + t("discord.calibrate_first")),
        )
        return True, "ok"

    # ------------------------------------------------------------------ profiles
    def profile_list(self) -> list[dict]:
        return [p.summary() for p in profiles.all_profiles()]

    def select_profile(self, profile_id: str) -> tuple[bool, str]:
        if self.running:
            return False, t("profile.stop_first_switch")
        try:
            self.profile = profiles.Profile.load(profile_id)
        except (ValueError, OSError, TypeError):
            return False, t("profile.missing")
        self.settings = cfg.save({**self.settings, "profile": self.profile.id})
        return True, "ok"

    def new_profile(self, name: str, target: str) -> tuple[bool, str]:
        if self.running:
            return False, t("profile.stop_first_create")
        old = self.profile
        prof = profiles.create(name, target)
        ok, msg = self.select_profile(prof.id)
        if ok and old.id != prof.id and old.unused:
            old.path.unlink(
                missing_ok=True
            )  # the placeholder of a fresh install, never hunted with
        return ok, msg

    def recalibrate(self) -> tuple[bool, str]:
        """Forget the profile's timings: the next 5 normal encounters measure them again."""
        if self.running:
            return False, t("profile.stop_first_recalibrate")
        self.profile.timings = None
        self.profile.calibrated = None
        self.profile.save()
        log.info("profile %s: calibration cleared", self.profile.id)
        return True, "ok"

    def stop(self):
        if self.stop_evt:
            self.stop_evt.set()

    def on_event(self, kind, data):
        s = self.settings
        if kind == "status":
            self.status = {
                "phase": data["phase"],
                "state": data["state"],
                "calibration": data.get("calibration"),
            }
        elif kind == "calibrated":
            notify.send(
                s["discord_webhook"],
                t("discord.calibrated_title"),
                t("discord.calibrated_text", name=self.profile.name),
            )
        elif kind == "encounter":
            r = data["result"]
            now = time.time()
            self.session_times.append(now)
            rec = {
                "n": data["n"],
                "profile": self.profile.id,
                "time": dt.datetime.now().strftime("%H:%M:%S"),
                "date": dt.date.today().isoformat(),
                "flee": r.flee,
                "sparkle": round(r.max_sparkle, 2),
                "pa_alpha": round(r.verdict.alpha, 2),
                "gap": round(r.timings["gap"], 3) if "gap" in r.timings else None,
                "reasons": r.reasons,
            }
            if data.get("clip"):
                rec["clip"] = data["clip"]
            self.encounters.append(rec)
            DATA.mkdir(parents=True, exist_ok=True)
            with HISTORY.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            every = s.get("discord_every") or 0
            if r.flee and every and data["n"] % every == 0:
                notify.send(
                    s["discord_webhook"],
                    t("discord.count_title", n=data["n"]),
                    t("discord.count_text", rate=self.rate_text()),
                )
        elif kind == "stop":
            self.last_stop = {
                "kind": data["kind"],
                "reason": data["reason"],
                "clip": data["clip"],
                "recalibrate": bool(data.get("recalibrate")),
                "time": dt.datetime.now().strftime("%H:%M:%S"),
            }
            total = self.profile.encounters
            snap = data.get("snapshot")
            small = None
            if snap:
                img = cv2.imdecode(
                    np.frombuffer(snap, np.uint8), cv2.IMREAD_REDUCED_COLOR_2
                )
                ok, buf = (
                    cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    if img is not None
                    else (False, None)
                )
                small = buf.tobytes() if ok else None
            k = data["kind"]
            if k == "shiny":
                notify.send(
                    s["discord_webhook"],
                    t("discord.shiny_title"),
                    t("discord.shiny_text", reason=data["reason"], total=total),
                    "shiny",
                    small,
                    mention=True,
                    video=data["clip"],
                )
            elif k == "check":
                notify.send(
                    s["discord_webhook"],
                    t("discord.check_title"),
                    t("discord.check_text", reason=data["reason"], total=total),
                    "check",
                    small,
                    mention=True,
                    video=data["clip"],
                )
            elif k == "error":
                notify.send(
                    s["discord_webhook"],
                    t("discord.error_title"),
                    t("discord.error_text", reason=data["reason"], total=total),
                    "error",
                    small,
                    video=data["clip"],
                )
            else:
                notify.send(
                    s["discord_webhook"],
                    t("discord.stopped_title"),
                    t("discord.stopped_text", reason=data["reason"], total=total),
                    "user",
                )
            if s["beep"] and k in ("shiny", "check"):
                threading.Thread(target=beep, daemon=True).start()

    def rate_text(self) -> str:
        t = self.session_times
        if len(t) < 2:
            return "—"
        cycle = statistics.median(b - a for a, b in zip(t, t[1:], strict=False))
        text = f"{cycle:.1f}"
        return (text.replace(".", ",") if language() == "es" else text) + " s"

    # ------------------------------------------------------------------ API views
    def state(self) -> dict:
        s = self.settings
        ports = {p.device for p in serial.tools.list_ports.comports()}
        wh = s.get("discord_webhook") or ""
        return {
            "running": self.running,
            "phase": self.status["phase"] if self.running else None,
            "screen": self.status["state"] if self.running else None,
            "encounters": self.profile.encounters,
            "profile": self.profile.summary(),
            "calibration": self.status["calibration"] if self.running else None,
            "session": len(self.session_times),
            "rate": self.rate_text(),
            "last_stop": self.last_stop,
            "controller_ok": s["port"] in ports,
            "pad": (
                {
                    "level": "ok",
                    "text": t("pad.in_use", port=s["port"]),
                    "port": s["port"],
                }
                if self.running
                else {**self.pad, "text": t(self.pad["key"], **self.pad["kw"])}
            ),
            "capture_ok": bool(self.cap and self.cap.alive),
            "capture_error": self.cap_error,
            "recent": list(self.encounters)[-12:][::-1],
            "settings": {
                **{k: v for k, v in s.items() if k != "discord_webhook"},
                "discord_set": bool(wh),
                "discord_hint": ("…" + wh[-6:]) if wh else "",
            },
            "lan_url": f"http://{lan_ip()}:{self.http_port}" if s["lan"] else None,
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
            img = cv2.resize(
                img, (width, width * 9 // 16), interpolation=cv2.INTER_AREA
            )
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
        return buf.tobytes() if ok else None
