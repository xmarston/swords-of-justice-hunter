"""The app's state: capture card, controller, manual pad, the running hunt, what the UI shows.

The web routes (server.py) only call into `App`.

Threads: the web server runs one thread per request, the hunt has its own thread, and
`watch_pad` a third. Three locks keep them apart, always taken in this order:

* `_hunt_lock` (re-entrant): check-and-act on "is a hunt running": start, resume and
  the profile changes. Held for as long as a start takes (tens of seconds at worst).
* `_pad_lock`: the serial port, shared by a probe, the manual pad and the hunt.
* `_lock` (re-entrant): short sections only, for the settings and the lists the hunt
  thread appends to while the web threads read them.

`_capture_lock` guards opening the capture card and is never held with the others.
"""

from __future__ import annotations

import datetime as dt
import itertools
import logging
import os
import socket
import statistics
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, TypedDict

from sojhunter import __version__, i18n
from sojhunter import settings as cfg
from sojhunter.app import pad as padcheck
from sojhunter.app.alerts import DiscordAlerts, Summary
from sojhunter.app.frames import VIEW_WIDTH, decode_half, view_frame
from sojhunter.app.history import RECENT_SHOWN, EncounterHistory, make_record
from sojhunter.device import controller as c
from sojhunter.hunt import profiles
from sojhunter.hunt.runner import Hunter
from sojhunter.i18n import language, t
from sojhunter.paths import CLIPS, DATA
from sojhunter.selfupdate import SelfUpdater
from sojhunter.updates import UpdateChecker
from sojhunter.vision.capture import Capture
from sojhunter.vision.detectors import classify
from sojhunter.winutil import beep

if TYPE_CHECKING:
    from collections.abc import Callable

    from sojhunter.app.history import EncounterRecord
    from sojhunter.app.pad import PadStatus

HISTORY = DATA / "encounters.jsonl"
DEFAULT_PORT = 8765
RESUME_WAIT = 15.0  # seconds from the A on HUIR until the map must be back
RESUME_POLL = 0.25
REVIEW_STOP_KINDS = frozenset({"shiny", "check"})  # stops left on screen for the user
MANUAL_IDLE_CLOSE = 15.0  # seconds without a manual press before the port is released
MANUAL_READY_TIMEOUT = 3.0  # seconds the console may take to accept the manual pad
WATCH_INTERVAL = 2.0  # seconds between looks at the controller's port
SCREEN_WAIT = 2.0  # seconds to wait for a fresh frame
SCREEN_POLL = 0.03
FLEE_STEPS = 7  # cursor moves allowed to get from the battle menu's first entry to HUIR
FLEE_CURSOR_WAIT = 0.35  # let the cursor move before looking again
CLOSE_PRESSES = 3  # B presses of the CLOSE shortcut
CLOSE_PAUSE = 0.5
SHUTDOWN_JOIN = 15.0  # seconds to let a stopping hunt finish
LAN_PROBE = (
    "10.255.255.255",
    1,
)  # nothing is sent: it only picks the outgoing interface
RATE_UNKNOWN = "—"  # rate text while fewer than two encounters have been timed
ASLEEP_PROBE_EVERY = 60.0  # seconds between console checks while a shiny waits
# Catching from the app (design option 2): X opens the Poké Balls, "find" steps RIGHT
# until the Master Ball is selected (LEFT/RIGHT by hand too), A throws it, B closes the
# list. Each press is checked against the screen first.
CATCH_KEYS = {
    "open": "X",
    "find": "RIGHT",
    "left": "LEFT",
    "right": "RIGHT",
    "throw": "A",
    "cancel": "B",
}
CATCH_SETTLE = 0.8  # seconds for the screen to change after a catch press
FIND_SETTLE = 0.5  # seconds per ball while looking for the Master Ball
FIND_MAX = 27  # Sword/Shield has 27 kinds of ball: one full turn of the list
CATCH_FRAMES = DATA / "debug" / "catch"  # what each press led to, to teach it the balls
CATCH_FRAMES_KEPT = 60

log = logging.getLogger(__name__)


class LastStop(TypedDict):
    """Why the last hunt stopped, as the UI's banner shows it."""

    kind: str  # "shiny", "check", "error" or "user"
    reason: str
    clip: str | None
    recalibrate: bool
    time: str


class HuntStatus(TypedDict):
    """What the running hunt last reported."""

    phase: str | None
    state: str | None
    calibration: list[int] | None  # [samples taken, samples needed] while calibrating


def lan_ip() -> str:
    """This PC's address on the local network (127.0.0.1 when there is none)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(LAN_PROBE)
            return str(s.getsockname()[0])
    except OSError:
        return "127.0.0.1"


def _press(pad: c.Controller, key: str) -> None:
    """One press exactly as the hunter makes it (hold, release, wait for the pad)."""
    Hunter._press(pad, key)  # noqa: SLF001 - the manual pad must press like the hunt does


class App:
    """The running application: owns the capture, the hunt and the settings."""

    MANUAL_KEYS = frozenset(c.BUTTON_NAMES) | frozenset(c.DPAD_NAMES)

    def __init__(self, http_port: int = DEFAULT_PORT) -> None:
        self.http_port = http_port
        self.settings = cfg.load()
        self._lock = threading.RLock()
        self._hunt_lock = threading.RLock()
        self._pad_lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self.last_seen = time.monotonic()  # last /api/state poll from a window
        self.bye_at: float | None = None  # a window said it was closing
        # Brings the app's own window up (set while it is open; see main).
        self.bring_window_up: Callable[[], bool] | None = None
        self.pad: PadStatus = padcheck.checking()
        self.manual: c.Controller | None = (
            None  # manual pad connection, closed when idle
        )
        self.manual_used = 0.0
        self.fresh_reset = False  # ESP32 just restarted: the console swallows a press
        self.cap: Capture | None = None
        self.cap_error: str | None = None
        self.hunter: Hunter | None = None
        self.thread: threading.Thread | None = None
        self.stop_evt: threading.Event | None = None
        self.status: HuntStatus = {"phase": None, "state": None, "calibration": None}
        self.profile = profiles.current(self.settings["profile"])
        if self.settings["profile"] != self.profile.id:
            self._patch_settings(profile=self.profile.id)
        self.last_stop: LastStop | None = None
        self.history = EncounterHistory(HISTORY)
        self.session_times: list[float] = []
        self.alerts = DiscordAlerts(lambda: self.settings)
        self.summary_from: tuple[float, int] | None = (
            None  # (time, encounter n) of the period
        )
        self.summary_near = 0  # near misses in the period
        self.asleep_alerted = False  # the console-asleep alert went out for this stop
        self.asleep_probe_at = 0.0
        self.catch_phase: str | None = None  # None (battle menu), "balls" or "thrown"
        self.catch_ball: str | None = None  # last ball seen selected: "master"/"other"
        # The checker only runs when started (see main); tests never reach GitHub.
        self.updates = UpdateChecker(lambda: self.settings["check_updates"])
        self.selfupdate = SelfUpdater()

    # ------------------------------------------------------------------ settings
    def _patch_settings(self, **changes: Any) -> None:  # noqa: ANN401 - any setting
        """Change settings and save them, as one step (no other change slips in between)."""
        with self._lock:
            self.settings = cfg.save({**self.settings, **changes})

    def update_settings(self, patch: object) -> tuple[bool, str]:
        """Apply a settings change from the UI (see `settings.apply_patch`).

        Returns:
            (True, "ok"), or (False, the message to show) when `patch` is not valid.
        """
        with self._lock:
            new, error = cfg.apply_patch(self.settings, patch, running=self.running)
            if error:
                return False, error
            capture_changed = new["capture"] != self.settings["capture"]
            updates_on = new["check_updates"] and not self.settings["check_updates"]
            try:
                self.settings = cfg.save(new)
            except OSError:
                log.exception("cannot save the settings")
                return False, t("ui.save_failed")
            i18n.set_language(self.settings["language"])
            self._tune_hunter()
        if capture_changed:
            threading.Thread(target=self.restart_capture, daemon=True).start()
        if updates_on:
            self.updates.poke()
        return True, "ok"

    def _tune_hunter(self) -> None:
        """Hand the settings that may change mid-hunt to the running hunter."""
        s = self.settings
        if self.hunter:
            self.hunter.save_clip = s["save_clip"]
            self.hunter.switch_capture = s["switch_capture"]
            self.hunter.max_encounters = s["max_encounters"] or None
            self.hunter.near_miss_at = cfg.near_miss_at(s)

    # ------------------------------------------------------------------ window
    def window_polled(self) -> None:
        """A window asked for the state: it is still open."""
        self.last_seen = time.monotonic()

    def window_said_bye(self) -> None:
        """A window said it is closing."""
        self.bye_at = time.monotonic()

    # ------------------------------------------------------------------ capture
    def ensure_capture(self) -> bool:
        """Open the capture card if it is not open. False (see `cap_error`) if it cannot."""
        with self._capture_lock:
            if self.cap and self.cap.alive:
                return True
            device = self.settings["capture"]
            if not device:
                self.cap, self.cap_error = None, t("capture.choose")
                return False
            try:
                self.cap = Capture(device).start()
            except Exception as e:  # noqa: BLE001 - ffmpeg/DirectShow can fail in many ways; the UI shows why
                log.warning("capture card %r did not open: %s", device, e)
                self.cap = None
                self.cap_error = str(e)
                return False
            self.cap_error = None
            return True

    def restart_capture(self) -> None:
        with self._capture_lock:
            if self.cap:
                try:
                    self.cap.stop()
                except Exception:
                    log.exception("the old capture did not stop cleanly")
            self.cap = None
        self.ensure_capture()

    # ------------------------------------------------------------------ controller check
    def check_pad(self, *, fix: bool = False) -> None:
        """Check the controller, read-only.

        With fix=True (only from the user's Comprobar / Iniciar), an ESP32 the console
        no longer sees is restarted from the PC, which sends no input to the game.
        """
        with self._pad_lock:
            if self.running:
                return
            self._close_manual()
            port = self.settings["port"]
            self.pad = padcheck.checking(port)
            self.pad = padcheck.probe_pad(port, fix=fix)
            if self.pad.get("reset"):
                self.fresh_reset = True
            log.info("controller check: %s", self.pad["text"])

    def watch_pad(self) -> None:
        """Re-check when the port setting changes, the port appears or disappears, or a hunt ends.

        Not on a timer: opening the port every few seconds is pointless. Never returns,
        and one failed round does not end it.
        """
        last: tuple[str, bool] | None = None
        while True:
            try:
                last = self._watch_step(last)
            except Exception:
                log.exception("controller watch failed")
            time.sleep(WATCH_INTERVAL)

    def _watch_step(self, last: tuple[str, bool] | None) -> tuple[str, bool] | None:
        port = self.settings["port"]
        key = (port, padcheck.port_listed(port))
        self._release_idle_manual()
        if self.running:
            return None
        if key != last:
            self.check_pad()
        self._watch_asleep()
        return key

    def _watch_asleep(self) -> None:
        """While a possible shiny waits, alert once if the Switch stops seeing the controller.

        That is what happens when it falls asleep, and unlike the screen it is not fooled
        by the user catching the Pokémon by hand. Read-only: never resets the ESP32.
        """
        due = time.monotonic() - self.asleep_probe_at >= ASLEEP_PROBE_EVERY
        if self.asleep_alerted or not self.awaiting_review or not due:
            return
        if (
            self._screen() == "overworld"
        ):  # the battle is over (caught or run from by hand)
            self.asleep_alerted = True
            return
        with self._pad_lock:
            if self.running or self.manual is not None:  # the manual pad holds the port
                return
            self.asleep_probe_at = time.monotonic()
            pad = padcheck.probe_pad(self.settings["port"])
            self.pad = pad
        if pad["key"] == "pad.not_seen":
            log.info("the console no longer sees the controller while a stop waits")
            self.asleep_alerted = True
            self.alerts.console_asleep(self.profile.encounters)

    def _manual_idle(self) -> bool:
        idle = time.monotonic() - self.manual_used > MANUAL_IDLE_CLOSE
        return self.manual is not None and idle

    def _release_idle_manual(self) -> None:
        if self._manual_idle():
            with self._pad_lock:
                if self._manual_idle():
                    self._close_manual()

    # ------------------------------------------------------------------ manual pad
    def _close_manual(self) -> None:
        if self.manual is not None:
            try:
                self.manual.close()
            except Exception:
                log.warning("manual pad did not close cleanly", exc_info=True)
            self.manual = None

    def _manual_pad(self) -> c.Controller:
        if self.manual is None:
            self.manual = c.Controller(self.settings["port"]).connect(
                ready_timeout=MANUAL_READY_TIMEOUT
            )
        self.manual_used = time.monotonic()
        return self.manual

    def _screen(self, after: float = 0.0) -> str | None:
        """Classified newest frame captured after the monotonic time `after`."""
        deadline = time.monotonic() + SCREEN_WAIT
        while time.monotonic() < deadline:
            cap = self.cap
            _, stamp, jpg = cap.latest_jpeg() if cap else (0, 0.0, None)
            if jpg and stamp > after:
                img = decode_half(jpg)
                return str(classify(img)) if img is not None else None
            time.sleep(SCREEN_POLL)
        return None

    def manual_press(self, key: str) -> tuple[bool, str]:
        """One short press, or a shortcut (FLEE, CLOSE), from the manual pad.

        The hunt must be stopped: the pad's port cannot be shared.
        """
        if key not in self.MANUAL_KEYS and key not in ("FLEE", "CLOSE"):
            return False, t("manual.unknown_key")
        with self._pad_lock:
            if self.running:
                return False, t("manual.stop_first")
            return self._with_manual_pad(
                lambda pad, note: self._send_manual(pad, key, note)
            )

    def _with_manual_pad(
        self, send: Callable[[c.Controller, str], tuple[bool, str]]
    ) -> tuple[bool, str]:
        """Run `send(pad, note)` on the manual pad. Call with _pad_lock held.

        `note` is the warning to append when this is the first press after a reset.
        """
        try:
            pad = self._manual_pad()
        except Exception as e:  # noqa: BLE001 - any failure to connect means "the Switch does not see it"
            self._close_manual()
            log.warning("manual pad connect failed: %s", e)
            return False, t("manual.not_seen")
        note = ""
        if self.fresh_reset:
            self.fresh_reset = False
            note = " " + t("manual.first_press")
        try:
            return send(pad, note)
        except Exception as e:
            self._close_manual()
            log.exception("manual press failed")
            return False, t("manual.error", error=e)
        finally:
            self.manual_used = time.monotonic()

    def _send_manual(self, pad: c.Controller, key: str, note: str) -> tuple[bool, str]:
        if key == "FLEE":
            return self._flee(pad)
        if key == "CLOSE":
            for _ in range(CLOSE_PRESSES):
                _press(pad, "B")
                time.sleep(CLOSE_PAUSE)
            return True, t("manual.sent_close") + note
        _press(pad, key)
        log.info("manual press %s", key)
        return True, t("manual.sent", button=key) + note

    def _flee(self, pad: c.Controller) -> tuple[bool, str]:
        """Cursor to HUIR and A, checking the screen after every press (like the hunter does)."""
        if not (self.cap and self.cap.alive):
            return False, t("manual.flee_no_capture")
        for _ in range(FLEE_STEPS):
            s = self._screen() or ""
            if not s.startswith("battle_menu:"):
                return False, t("manual.flee_no_menu")
            if s == "battle_menu:run":
                _press(pad, "A")
                log.info("manual flee: A on HUIR")
                return True, t("manual.fleeing")
            _press(pad, "UP" if s == "battle_menu:fight" else "DOWN")
            time.sleep(FLEE_CURSOR_WAIT)
        return False, t("manual.flee_cursor")

    # ------------------------------------------------------------------ catching
    def catch(self, action: str) -> tuple[bool, str]:
        """One step of catching the Pokémon of a review stop from the app.

        "open" presses X on the battle menu; "left"/"right" move through the balls; "throw"
        presses A and "cancel" presses B, both only while the ball list is open. The
        screen is read before every press: A or B on the battle menu would pick
        FIGHT/RUN or move the cursor, so they are refused there.
        """
        key = CATCH_KEYS.get(action)
        if key is None:
            return False, t("manual.unknown_key")
        with (
            self._hunt_lock,
            self._pad_lock,
        ):  # no start, resume or other press meanwhile
            if self.running:
                return False, t("manual.stop_first")
            if not self.awaiting_review:
                return False, t("catch.no_stop")
            if not (self.cap and self.cap.alive):
                return False, t("catch.no_capture")
            screen = self._catch_screen()
            answer = self._catch_refusal(action, screen)
            if action == "find" and screen == "ball_list:master":
                answer = True, t("catch.found")  # already picked: nothing to press
            if answer:
                return answer
            return self._with_manual_pad(
                lambda pad, note: self._catch_press(pad, action, key, note)
            )

    def _catch_screen(self, after: float = 0.0) -> str:
        """The classified screen ("" if unreadable), noting which ball is selected."""
        screen = self._screen(after) or ""
        on_list = screen.startswith("ball_list:")
        self.catch_ball = screen.removeprefix("ball_list:") if on_list else None
        return screen

    def _catch_refusal(self, action: str, screen: str) -> tuple[bool, str] | None:
        """Why `action` must not be pressed on `screen`, or None when it is safe."""
        on_menu = screen.startswith("battle_menu:")
        if action == "open":
            return None if on_menu else (False, t("catch.no_menu"))
        if self.catch_phase != "balls":
            return False, t("catch.open_first")
        if not screen:  # no fresh frame, or one that can't be read: never press blind
            return False, t("catch.no_picture")
        if (
            screen == "overworld" or on_menu
        ):  # battle over, or the list closed by itself
            self.catch_phase = None
            over = screen == "overworld"
            return False, t("catch.battle_over") if over else t("catch.list_closed")
        if not screen.startswith("ball_list:"):  # something else is on screen
            return False, t("catch.no_list")
        return None

    def _catch_press(
        self, pad: c.Controller, action: str, key: str, note: str
    ) -> tuple[bool, str]:
        if action == "find":
            ok, message = self._find_master(pad)
        else:
            ok, message = self._catch_result(pad, action, key)
        return ok, message + note

    def _catch_result(
        self, pad: c.Controller, action: str, key: str
    ) -> tuple[bool, str]:
        _press(pad, key)
        log.info("catch: %s (%s)", action, key)
        time.sleep(CATCH_SETTLE)
        screen = self._catch_screen(time.monotonic())
        self._keep_catch_frame(action)
        if action == "open":
            if not screen.startswith("ball_list:"):
                return False, t("catch.not_opened")
            self.catch_phase = "balls"
            return True, t("catch.opened")
        if action == "throw":
            self.catch_phase = "thrown"
            return True, t("catch.thrown")
        if action == "cancel":
            self.catch_phase = None
            return True, t("catch.cancelled")
        return True, t("manual.sent", button=key)

    def _find_master(self, pad: c.Controller) -> tuple[bool, str]:
        """Step RIGHT through the ball list until the Master Ball is selected."""
        for step in range(1, FIND_MAX + 1):
            _press(pad, "RIGHT")
            time.sleep(FIND_SETTLE)
            screen = self._catch_screen(time.monotonic())
            if screen == "ball_list:master":
                log.info("catch: Master Ball found after %d presses", step)
                self._keep_catch_frame("found")
                return True, t("catch.found")
            if not screen.startswith("ball_list:"):  # never press on blind
                self._keep_catch_frame("lost")
                if screen.startswith("battle_menu:"):
                    self.catch_phase = None
                return False, t("catch.lost_list")
        log.info("catch: no Master Ball after %d presses", FIND_MAX)
        return False, t("catch.no_master")

    def _keep_catch_frame(self, action: str) -> None:
        """Save the frame a catch press led to (the ball list), to learn its look later."""
        cap = self.cap
        jpg = cap.latest_jpeg()[2] if cap else None
        if not jpg:
            return
        try:
            CATCH_FRAMES.mkdir(parents=True, exist_ok=True)
            name = f"{dt.datetime.now():%Y%m%d-%H%M%S-%f}-{action}.jpg"
            (CATCH_FRAMES / name).write_bytes(jpg)
            for old in sorted(CATCH_FRAMES.glob("*.jpg"))[:-CATCH_FRAMES_KEPT]:
                old.unlink(missing_ok=True)
        except OSError:
            log.warning("could not keep the catch frame", exc_info=True)

    def resume(self) -> tuple[bool, str]:
        """After a "check" stop the user judged not shiny: flee, wait for the map, hunt again."""
        with self._hunt_lock:  # a second click waits here, then finds the hunt running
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
                time.sleep(RESUME_POLL)
            return self.start()

    # ------------------------------------------------------------------ hunt
    @property
    def running(self) -> bool:
        thread = self.thread
        return bool(thread and thread.is_alive())

    @property
    def awaiting_review(self) -> bool:
        """A possible shiny (or an odd encounter) is on screen for the user to check."""
        stop = self.last_stop
        return bool(stop and stop["kind"] in REVIEW_STOP_KINDS)

    def start(self) -> tuple[bool, str]:
        """Start hunting. Only one hunt ever runs: a second call finds the first one."""
        with self._hunt_lock:
            if self.running:
                return False, t("start.already")
            if self.selfupdate.busy:
                return False, t("start.updating")
            if not self.ensure_capture() or self.cap is None:
                return False, t("start.capture_failed", error=self.cap_error)
            # A fresh check (restarts an ignored ESP32): a clear reason beats a crash.
            self.check_pad(fix=True)
            if self.pad["level"] != "ok":
                return False, self.pad["text"]
            with self._lock:
                self.last_stop = None
                self.session_times = []
                self.summary_from, self.summary_near = None, 0
                self.catch_phase = None
                self.profile = profiles.current(
                    self.profile.id
                )  # edits made while stopped
            stop_evt = threading.Event()
            hunter = self._new_hunter()
            thread = threading.Thread(
                target=self._run_hunt, args=(hunter, stop_evt, self.cap), daemon=True
            )
            self.stop_evt, self.hunter = stop_evt, hunter
            with self._pad_lock:  # wait for a check in progress to let go of the port
                self.thread = thread
                thread.start()
            self.alerts.started(
                self.profile.name,
                self.profile.encounters,
                calibrated=bool(self.profile.timings),
            )
            return True, "ok"

    def _new_hunter(self) -> Hunter:
        s = self.settings
        return Hunter(
            s["port"],
            self.profile,
            s["camp_slot"],
            self.on_event,
            max_encounters=s["max_encounters"] or None,
            save_clip=s["save_clip"],
            switch_capture=s["switch_capture"],
            near_miss_at=cfg.near_miss_at(s),
        )

    def _run_hunt(
        self, hunter: Hunter, stop_evt: threading.Event, cap: Capture
    ) -> None:
        """Body of the hunt thread: a crash becomes a "stop" event, never a silent death.

        Crashes during the hunt are reported by the hunter itself; what reaches this
        handler failed before the hunt began (connecting to the controller).
        """
        try:
            hunter.run(stop_evt, cap=cap)
        except Exception as e:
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

    def stop(self) -> None:
        evt = self.stop_evt
        if evt:
            evt.set()

    def shutdown(self, join_timeout: float = SHUTDOWN_JOIN) -> None:
        """Stop the hunt and release the controller and the capture card (app exit)."""
        self.stop()
        thread = self.thread
        if thread:
            thread.join(join_timeout)
        with self._pad_lock:
            self._close_manual()
        if self.cap:
            try:
                self.cap.stop()
            except Exception:
                log.exception("the capture did not stop cleanly")

    # ------------------------------------------------------------------ profiles
    def profile_list(self) -> list[profiles.ProfileSummary]:
        return [p.summary() for p in profiles.all_profiles()]

    def select_profile(self, profile_id: str) -> tuple[bool, str]:
        with self._hunt_lock:
            if self.running:
                return False, t("profile.stop_first_switch")
            try:
                self.profile = profiles.Profile.load(profile_id)
            except (ValueError, OSError, TypeError):
                return False, t("profile.missing")
            self._patch_settings(profile=self.profile.id)
            return True, "ok"

    def new_profile(self, name: str, target: str) -> tuple[bool, str]:
        with self._hunt_lock:
            if self.running:
                return False, t("profile.stop_first_create")
            old = self.profile
            prof = profiles.create(name, target)
            ok, msg = self.select_profile(prof.id)
            if ok and old.id != prof.id and old.unused:
                # the placeholder of a fresh install, never hunted with
                old.path.unlink(missing_ok=True)
            return ok, msg

    def recalibrate(self) -> tuple[bool, str]:
        """Forget the profile's timings: the next 5 normal encounters measure them again."""
        with self._hunt_lock:
            if self.running:
                return False, t("profile.stop_first_recalibrate")
            self.profile.timings = None
            self.profile.calibrated = None
            self.profile.save()
            log.info("profile %s: calibration cleared", self.profile.id)
            return True, "ok"

    # ------------------------------------------------------------------ self-update
    def update_blocked(self) -> str | None:
        """Why the app can't restart for an update right now, or None."""
        if self.running:
            return t("update.blocked_hunt")
        if self.awaiting_review:
            return t("update.blocked_review")
        if self.catch_phase is not None:
            return t("update.blocked_catch")
        if self.manual is not None:
            return t("update.blocked_pad")
        return None

    def install_update(self) -> tuple[bool, str]:
        """Download the newer release and restart into it (the strip's button)."""
        if reason := self.update_blocked():
            return False, reason
        latest = self.updates.latest if self.settings["check_updates"] else None
        return self.selfupdate.begin(latest, self._hand_over_update)

    def _hand_over_update(self) -> tuple[bool, str]:
        """The new version is unpacked: start the swap and let the app exit.

        Checked again under the hunt lock: a hunt can't start during the download, but
        a stop to review or the manual pad can appear meanwhile.
        """
        with self._hunt_lock:
            if reason := self.update_blocked():
                return False, reason
            return self.selfupdate.hand_over(os.getpid(), sys.argv[1:])

    # ------------------------------------------------------------------ events from the hunt
    def on_event(self, kind: str, data: dict[str, Any]) -> None:
        """Handle an event of the hunt thread. A failure here is logged, never raised."""
        handlers: dict[str, Callable[[dict[str, Any]], None]] = {
            "status": self._on_status,
            "calibrated": self._on_calibrated,
            "encounter": self._on_encounter,
            "stop": self._on_stop,
        }
        handler = handlers.get(kind)
        if handler is None:
            return
        try:
            handler(data)
        except Exception:
            log.exception("handling the %r event failed", kind)

    def _on_status(self, data: dict[str, Any]) -> None:
        self.status = {
            "phase": data["phase"],
            "state": data["state"],
            "calibration": data.get("calibration"),
        }

    def _on_calibrated(self, data: dict[str, Any]) -> None:  # noqa: ARG002 - one signature per event
        self.alerts.calibrated(self.profile.name)

    def _on_encounter(self, data: dict[str, Any]) -> None:
        result = data["result"]
        with self._lock:
            self.session_times.append(time.time())
        rec = make_record(data["n"], self.profile.id, result, data.get("clip"))
        self.history.append(rec)
        n = data["n"]
        clip = data.get("clip")
        at = cfg.near_miss_at(self.settings)
        if clip and at is not None:
            self.summary_near += 1
            self.alerts.near_miss(n, result.max_sparkle, at, CLIPS / clip)
        self._maybe_summary(n)

    def _maybe_summary(self, n: int) -> None:
        """Send the periodic summary when its interval has passed (checked per encounter)."""
        now = time.monotonic()
        if self.summary_from is None:
            self.summary_from = (now, n - 1)
            return
        since, first = self.summary_from
        hours = self.settings["discord_summary_hours"]
        if now - since < hours * 3600:
            return
        self.alerts.summary(
            Summary(hours, first, n, self.rate_text(), self.summary_near)
        )
        self.summary_from, self.summary_near = (now, n), 0

    def _on_stop(self, data: dict[str, Any]) -> None:
        kind = data["kind"]
        self.asleep_alerted = False
        self.asleep_probe_at = time.monotonic()
        self.catch_phase = None
        self.last_stop = {
            "kind": kind,
            "reason": data["reason"],
            "clip": data["clip"],
            "recalibrate": bool(data.get("recalibrate")),
            "time": dt.datetime.now().strftime("%H:%M:%S"),
        }
        if self.settings["beep"] and kind in ("shiny", "check"):
            threading.Thread(target=beep, daemon=True).start()
        self.alerts.stopped(
            kind,
            data["reason"],
            self.profile.encounters,
            data.get("snapshot"),
            data["clip"],
        )

    # ------------------------------------------------------------------ API views
    def rate_text(self) -> str:
        """Median seconds per encounter this session, in the active language ("—" if unknown)."""
        with self._lock:
            times = list(self.session_times)
        if len(times) < 2:
            return RATE_UNKNOWN
        cycle = statistics.median(b - a for a, b in itertools.pairwise(times))
        text = f"{cycle:.1f}"
        return (text.replace(".", ",") if language() == "es" else text) + " s"

    def recent(self) -> list[EncounterRecord]:
        """The latest encounters, newest first."""
        return self.history.recent(RECENT_SHOWN)

    def state(self) -> dict[str, Any]:
        """Everything the UI shows, as the JSON of /api/state (never the webhook)."""
        s = self.settings
        running = self.running
        status = self.status
        webhook = s["discord_webhook"]
        pad = self.pad
        return {
            "running": running,
            "phase": status["phase"] if running else None,
            "screen": status["state"] if running else None,
            "encounters": self.profile.encounters,
            "profile": self.profile.summary(),
            "calibration": status["calibration"] if running else None,
            "session": len(self.session_times),
            "rate": self.rate_text(),
            "last_stop": self.last_stop,
            "controller_ok": padcheck.port_listed(s["port"]),
            "pad": (
                {
                    "level": "ok",
                    "text": t("pad.in_use", port=s["port"]),
                    "port": s["port"],
                }
                if running
                else {**pad, "text": t(pad["key"], **pad["kw"])}
            ),
            "capture_ok": bool(self.cap and self.cap.alive),
            "capture_error": self.cap_error,
            "recent": self.recent(),
            "settings": {
                **{k: v for k, v in s.items() if k != "discord_webhook"},
                "discord_set": bool(webhook),
                "discord_hint": ("…" + webhook[-6:]) if webhook else "",
            },
            "lan_url": f"http://{lan_ip()}:{self.http_port}" if s["lan"] else None,
            "update": self.updates.latest if s["check_updates"] else None,
            "version": __version__,
            "update_job": self.selfupdate.job,
            "self_update": self.selfupdate.portable,
            "update_blocked": self.update_blocked(),
            "catch": self.catch_phase,
            "catch_ball": self.catch_ball if self.catch_phase == "balls" else None,
        }

    def frame_jpeg(self, width: int = VIEW_WIDTH) -> bytes | None:
        """The newest frame as a JPEG for the browser, or None without video."""
        cap = self.cap
        if not cap or not cap.alive:
            return None
        jpg = cap.latest_jpeg()[2]
        return view_frame(jpg, width) if jpg else None
