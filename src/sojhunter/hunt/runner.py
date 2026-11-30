"""Runs the hunt: capture card -> screen state -> Brain -> controller.

Typical use (the app does this on its own thread)::

    hunter = Hunter(port, profile, camp_slot, on_event=print)
    hunter.run(stop_event, cap)  # blocks until stopped, a shiny, or an error

Events passed to ``on_event(kind, data)``:
    "status"     {"phase", "encounters", "state", "calibration"}
    "encounter"  {"n", "result", "clip"}     every judged battle (clip: near-miss video name)
    "calibrated" {"timings"}                 the profile has just been calibrated
    "stop"       {"kind", "reason", "clip", "snapshot", "recalibrate"}
                                             the hunt has ended; sent exactly once per run
"""

from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import logging
import os
import queue
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import cv2
import numpy as np

from sojhunter import i18n
from sojhunter.device import controller as c
from sojhunter.hunt import brain as b
from sojhunter.hunt.encounter import Encounter, _sparkle_job
from sojhunter.hunt.near_miss import (
    NEAR_MISS_KEEP,
    NEAR_MISS_LEAD,
    list_near_misses,
    near_miss_name,
    prune_near_misses,
    remove_partials,
    start_save,
)
from sojhunter.hunt.near_miss import save_near_miss as _save_near_miss
from sojhunter.hunt.profiles import Calibration
from sojhunter.paths import CLIPS, LOGS
from sojhunter.vision.detectors import classify
from sojhunter.winutil import above_normal_priority

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from pathlib import Path

    from numpy.typing import NDArray

    from sojhunter.hunt.encounter import Result
    from sojhunter.hunt.profiles import Profile
    from sojhunter.vision.capture import Capture
    from sojhunter.vision.capture import FramePacket as Frame
    from sojhunter.vision.detectors import State

    type Image = NDArray[np.uint8]
    type EventHandler = Callable[[str, dict[str, Any]], None]

__all__ = [
    "NEAR_MISS_KEEP",
    "NEAR_MISS_LEAD",
    "Hunter",
    "StopInfo",
    "_save_near_miss",
    "_sparkle_pool",
    "list_near_misses",
    "near_miss_name",
    "prune_near_misses",
]

log = logging.getLogger(__name__)

# Sparkle search on every 1080p frame (JPEG decode + 4 threshold passes) costs ~22 ms of CPU per
# frame, more with hail and daylight. With 3 threads it fell behind from 06:00 on 2026-11-30 and
# the verdict came 4-7 s after the battle menu. Worker processes don't share Python's lock:
# ~150 frames/s with 8 vs ~50-90 with threads on this PC, well above the capture's 60.
SPARKLE_WORKERS = max(2, min(8, (os.cpu_count() or 4) - 4))

FRAME_TIMEOUT_S = (
    1.0  # no frame for this long means the capture card has stopped sending
)
PRESS_HOLD_MS = 80
PRESS_RELEASE_MS = 120
CAPTURE_HOLD_MS = 1500  # holding Capture makes the console save its last 30 s of video
CAPTURE_RELEASE_MS = 100
CAPTURE_WAIT_S = 5.0
AUTO_RESETS = 1  # automatic ESP32 restarts; refilled by every counted encounter
WARMUP_FRAME_SIZE = (1080, 1920, 3)  # a blank 1080p frame loads OpenCV in each worker
STOP_CLIP_KINDS = (
    "shiny",
    "check",
    "error",
)  # stops that keep the last seconds of video
CAPTURE_HOLD_KINDS = ("shiny", "check")
# While these phases last every frame matters; otherwise only the newest is looked at.
EVERY_FRAME_PHASES = (b.Phase.LEAVING, b.Phase.ENCOUNTER)


@dataclass(frozen=True, slots=True)
class StopInfo:
    """Why and how a hunt ended."""

    kind: b.StopKind
    reason: str  # shown to the user, in the active language
    recalibrate: bool = False  # offer to recalibrate the profile


@dataclass(slots=True)
class _Run:
    """What one call of `Hunter.run` owns and changes while it hunts."""

    stop: threading.Event
    cap: Capture
    pad: c.Controller
    info: StopInfo
    pool: cf.Executor | None = None
    q: queue.Queue[Frame] = field(default_factory=queue.Queue)
    subscribed: bool = False
    enc: Encounter | None = None  # the battle being judged, if any
    resets_left: int = AUTO_RESETS
    seen: str | None = None  # last screen logged during flee


def _worker_init() -> None:
    above_normal_priority()


def _sparkle_pool() -> cf.Executor:
    """Worker processes for the sparkle search, started and warmed up."""
    pool = cf.ProcessPoolExecutor(SPARKLE_WORKERS, initializer=_worker_init)
    # Start the workers and load OpenCV in them now, not during the first battle.
    blank = cv2.imencode(".jpg", np.zeros(WARMUP_FRAME_SIZE, np.uint8))[1].tobytes()
    n = SPARKLE_WORKERS * 2
    list(pool.map(_sparkle_job, range(n), [blank] * n))
    return pool


def _decode_small(jpg: bytes) -> Image:
    """Half-size BGR image of a frame: enough for the dialog, menu and screen detectors."""
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
    if img is None:
        raise ValueError("frame is not a decodable JPEG")
    return cast("Image", img)


def _drain_older(q: queue.Queue[Frame], t: float) -> None:
    """Drop frames captured before t (they show the screen before the press took effect)."""
    keep = []
    while True:
        try:
            item = q.get_nowait()
        except queue.Empty:
            break
        if item[1] > t:
            keep.append(item)
    for item in keep:
        q.put(item)


def _ignore_event(kind: str, data: dict[str, Any]) -> None:
    """Default event handler."""


def _attempt[T](what: str, fn: Callable[[], T], default: T) -> T:
    """Run one teardown step; a failure is logged and never stops the steps after it."""
    try:
        return fn()
    except Exception:
        log.exception("%s failed", what)
        return default


class Hunter:
    """Drives one hunt: reads frames, asks the Brain what to do, presses the buttons.

    Attributes:
        latest_jpg: The newest frame, for a live view.
        state: The last screen the detectors recognised.
        session: Encounters judged in the current run.
    """

    def __init__(
        self,
        port: str,
        profile: Profile,
        camp_slot: int = b.DEFAULT_CAMP_SLOT,
        on_event: EventHandler | None = None,
        *,
        max_encounters: int | None = None,
        save_clip: bool = True,
        switch_capture: bool = True,
        near_miss_at: float | None = None,
    ) -> None:
        """Prepare a hunt (nothing is opened until `run`).

        Args:
            port: Serial port of the ESP32 controller.
            profile: What is hunted; calibrated or not.
            camp_slot: Where Camp sits in the game's X menu.
            on_event: Called as ``on_event(kind, data)`` for status, encounters and the stop.
            max_encounters: Stop after this many encounters in one run; None for no limit.
            save_clip: Keep the last seconds of video when the hunt stops on something odd.
            switch_capture: On a shiny or odd stop, make the console save its last 30 s.
            near_miss_at: Sparkle score from which a normal encounter's intro is kept as a
                clip; None keeps none.
        """
        self.port = port
        self.profile = profile
        self.camp_slot = camp_slot
        self.calibration = Calibration() if profile.timings is None else None
        self.switch_capture = switch_capture
        self.on_event: EventHandler = on_event or _ignore_event
        self.max_encounters = max_encounters
        self.save_clip = save_clip
        self.near_miss_at = near_miss_at  # None = keep no near-miss clips
        self.session = 0
        self.brain = b.Brain(camp_slot)
        self.latest_jpg: bytes | None = None  # for a live view
        self.state: State | None = None

    # ------------------------------------------------------------------ events
    def _calibration_progress(self) -> list[int] | None:
        cal = self.calibration
        return [len(cal.samples), cal.needed] if cal else None

    def _status(self, phase: str) -> None:
        self._emit(
            "status",
            phase=phase,
            encounters=self.profile.encounters,
            state=str(self.state) if self.state else None,
            calibration=self._calibration_progress(),
        )

    def _emit(self, event: str, **data: Any) -> None:  # noqa: ANN401 - event payloads vary by event
        try:
            self.on_event(event, data)
        except Exception:
            log.exception("event handler failed")

    # ------------------------------------------------------------------ judging
    def _calibrate(self, res: Result) -> None:
        """While the profile is uncalibrated, every normal encounter is a calibration sample."""
        if self.calibration is None or not res.flee:
            return
        problem = self.calibration.add(res.timings)
        if problem:
            res.flee = False
            res.reasons.append(problem)
        elif self.calibration.done:
            self.calibration.finish(self.profile)
            log.info("profile %s calibrated: %s", self.profile.id, self.profile.timings)
            self._emit("calibrated", timings=self.profile.timings)
            self.calibration = None

    def _near_miss(
        self, cap: Capture, res: Result, n: int, flash_t: float
    ) -> str | None:
        """Start saving the intro of a normal encounter that scored near a shiny.

        Returns:
            The clip's file name, or None if this encounter isn't a near miss.
        """
        at = self.near_miss_at
        if not (at and res.flee and res.max_sparkle >= at):
            return None
        name = near_miss_name(n, res.max_sparkle)
        data = cap.frames_since(flash_t - NEAR_MISS_LEAD)
        start_save(data, CLIPS / name)
        return name

    # ------------------------------------------------------------------ main loop
    def run(self, stop: threading.Event, cap: Capture) -> None:
        """Hunt until stopped, a shiny, or an error. Blocks.

        Whatever happens, the controller is released, the profile saved and exactly one
        "stop" event sent. An unexpected exception is logged and reported as an error stop;
        only a failure to connect to the controller (before anything is acquired) is raised.

        Args:
            stop: Set it to end the hunt (the hunter sets it too when it stops by itself).
            cap: The app's running Capture (shared with the live view).
        """
        LOGS.mkdir(parents=True, exist_ok=True)
        CLIPS.mkdir(parents=True, exist_ok=True)
        remove_partials(CLIPS)
        # If connecting fails there is nothing to release and no hunt to report.
        pad = c.Controller(self.port).connect()
        run = _Run(stop, cap, pad, StopInfo("user", i18n.t("stop.by_user")))
        try:
            run.pool = _sparkle_pool()
            run.q = cap.subscribe()
            run.subscribed = True
            log.info(
                "hunt started: %s, profile %s (%s), camp slot %d",
                pad.info,
                self.profile.id,
                "calibrated" if self.calibration is None else "calibrating",
                self.camp_slot,
            )
            self._loop(run)
        except Exception as e:  # any crash must end as one error stop
            log.exception("hunt crashed")
            run.info = StopInfo("error", i18n.t("stop.crashed", error=e))
        finally:
            self._teardown(run)

    def _loop(self, run: _Run) -> None:
        while not run.stop.is_set():
            if not self._healthy(run):
                break
            items = self._next_frames(run)
            if items is None:
                break
            actions = self._read_frames(run, items)
            self._execute(run, actions)
            self._status(self.brain.phase)

    def _healthy(self, run: _Run) -> bool:
        """False (and the reason recorded) if the capture card or the ESP32 has failed."""
        if not run.cap.alive:
            run.info = StopInfo("error", i18n.t("stop.capture_closed"))
            return False
        if run.pad.dev.fatal:
            run.info = StopInfo(
                "error", i18n.t("stop.esp32_error", error=run.pad.dev.fatal)
            )
            return False
        return True

    def _next_frames(self, run: _Run) -> list[Frame] | None:
        """Wait for a frame, then take everything else that is already queued."""
        try:
            items = [run.q.get(timeout=FRAME_TIMEOUT_S)]
        except queue.Empty:
            run.info = StopInfo("error", i18n.t("stop.no_frames"))
            return None
        while True:
            try:
                items.append(run.q.get_nowait())
            except queue.Empty:
                break
        self.latest_jpg = items[-1][2]
        return items

    def _read_frames(self, run: _Run, items: list[Frame]) -> list[b.Action]:
        """Show the frames to the judge or the brain until one of them asks for action."""
        frames = items if self.brain.phase in EVERY_FRAME_PHASES else items[-1:]
        for _, t, jpg in frames:
            small = _decode_small(jpg)
            if run.enc is not None:
                if run.enc.feed(t, small, jpg=jpg):
                    actions = self._finish_encounter(run, t, small)
                    if actions:
                        return actions
                continue
            actions = self._observe(run, t, small)
            if actions:
                return actions
        return []

    def _finish_encounter(self, run: _Run, t: float, small: Image) -> list[b.Action]:
        """The battle menu is up: judge the encounter and tell the brain."""
        enc = run.enc
        if enc is None:
            return []
        res = enc.result()
        run.enc = None
        self.session += 1
        self._calibrate(res)
        n = self.profile.encounters + 1
        log.info("encounter %d: %s", n, res.summary())
        clip = self._near_miss(run.cap, res, n, enc.t0)
        self._emit("encounter", n=n, result=res, clip=clip)
        return self.brain.encounter_result(res, t, classify(small))

    def _observe(self, run: _Run, t: float, small: Image) -> list[b.Action]:
        """Let the brain look at one screen. A battle start is handled here, not returned."""
        self.state = classify(small)
        phase_before = self.brain.phase
        acts = self.brain.observe(t, self.state)
        self._trace(run, phase_before)
        for a in acts:
            if isinstance(a, b.StartEncounter):
                # The rest of this batch (and everything after) goes to the judge.
                log.info("battle started")
                run.enc = Encounter(a.t0, run.pool, self.profile.timings)
        return [a for a in acts if not isinstance(a, b.StartEncounter)]

    def _trace(self, run: _Run, phase_before: b.Phase) -> None:
        phase = self.brain.phase
        if phase in (b.Phase.FLEE, b.Phase.FLEEING) and str(self.state) != run.seen:
            run.seen = str(self.state)  # trace for diagnosing flee problems
            log.info("%s: screen %s", phase, run.seen)
        if phase != phase_before:
            log.info("phase %s -> %s (screen %s)", phase_before, phase, self.state)

    # ------------------------------------------------------------------ acting
    def _execute(self, run: _Run, actions: list[b.Action]) -> None:
        for act in actions:
            if self._act(run, act):
                break

    def _act(self, run: _Run, act: b.Action) -> bool:
        """Carry out one action. True if the rest of the actions must be dropped."""
        match act:
            case b.Counted():
                return self._on_counted(run)
            case b.Press(key=key):
                self.press(run.pad, key)
                t_done = time.monotonic()
                self.brain.after_press(t_done)
                _drain_older(run.q, t_done)
                return False
            case b.Stop(key=b.CONTROLLER_HELP) if run.resets_left:
                self._restart_controller(run, act)
                return True
            case b.Stop():
                run.info = StopInfo(act.kind, act.reason, act.recalibrate)
                run.stop.set()
                return True
            case _:
                return False

    def _on_counted(self, run: _Run) -> bool:
        run.resets_left = AUTO_RESETS
        self.profile.encounters += 1
        self.profile.save()
        if self.max_encounters and self.session >= self.max_encounters:
            run.info = StopInfo("user", i18n.t("stop.done", n=self.session))
            run.stop.set()
            return True
        return False

    def _restart_controller(self, run: _Run, act: b.Stop) -> None:
        """The console ignores our presses on a calm, non-battle screen.

        Restart the ESP32 from the PC (same as replugging it; sends no input) and start over
        from whatever is on screen. The first press after it gets swallowed, and the brain
        re-presses anything that had no effect.
        """
        run.resets_left -= 1
        log.warning("console ignores the controller: restarting the ESP32")
        self._status("resetting")
        run.pad.close()
        run.enc = None  # a battle in progress cannot survive the restart
        try:
            c.hard_reset(self.port)
            run.pad = c.Controller(self.port).connect()
        except Exception:
            log.exception("controller restart failed")
            run.info = StopInfo("error", act.reason)
            run.stop.set()
            return
        log.info("controller restarted: %s", run.pad.info)
        self.brain = b.Brain(self.camp_slot)
        _drain_older(run.q, time.monotonic())

    @staticmethod
    def press(pad: c.Controller, key: str) -> None:
        """Press a button or d-pad direction by name and wait until it has happened."""
        log.debug("press %s", key)
        if key in c.DPAD_NAMES:
            pad.dpad(c.DPAD_NAMES[key], PRESS_HOLD_MS, PRESS_RELEASE_MS)
        else:
            pad.press(c.BUTTON_NAMES[key], PRESS_HOLD_MS, PRESS_RELEASE_MS)
        pad.wait()

    _press = press  # the app's manual controller uses this name

    # ------------------------------------------------------------------ teardown
    def _teardown(self, run: _Run) -> None:
        """Release everything and send the one "stop" event. Every step is isolated."""
        info = run.info
        if self.switch_capture and info.kind in CAPTURE_HOLD_KINDS:
            _attempt("holding Capture", lambda: self._hold_capture(run.pad), None)
        # Only stop the queue: no further presses of any kind.
        _attempt("closing the controller", run.pad.close, None)
        if run.subscribed:
            _attempt("unsubscribing", lambda: run.cap.unsubscribe(run.q), None)
        snapshot = _attempt("snapshot", lambda: run.cap.latest_jpeg()[2], None)
        snapshot = snapshot or self.latest_jpg
        clip = _attempt(
            "saving the stop clip", lambda: self._save_stop_clip(run, info), None
        )
        if run.pool is not None:
            pool = run.pool
            _attempt(
                "shutting the sparkle pool down",
                lambda: pool.shutdown(wait=False, cancel_futures=True),
                None,
            )
        self._record_session(info)
        log.info("hunt stopped (%s): %s", info.kind, info.reason)
        self._emit(
            "stop",
            kind=info.kind,
            reason=info.reason,
            clip=clip,
            snapshot=snapshot,
            recalibrate=info.recalibrate,
        )

    @staticmethod
    def _hold_capture(pad: c.Controller) -> None:
        """Holding Capture makes the console save its last 30 s of video.

        It is handled by the console, not the game, so the battle is untouched (a short
        press would only take a screenshot). The sparkles are ~8 s before the verdict, well
        inside 30 s.
        """
        pad.press(c.CAPTURE, hold_ms=CAPTURE_HOLD_MS, release_ms=CAPTURE_RELEASE_MS)
        pad.wait(CAPTURE_WAIT_S)
        log.info("held Capture: the Switch saves its last 30 s")

    def _save_stop_clip(self, run: _Run, info: StopInfo) -> str | None:
        """Save the last seconds of video; returns its path, or None if there is none."""
        if not (self.save_clip and info.kind in STOP_CLIP_KINDS):
            return None
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        path: Path = CLIPS / f"{stamp}-{info.kind}.mp4"
        return str(path) if run.cap.save_clip(path) else None

    def _record_session(self, info: StopInfo) -> None:
        self.profile.sessions.append(
            {
                "end": dt.datetime.now().isoformat(timespec="seconds"),
                "encounters": self.session,
                "stop": info.kind,
                "reason": info.reason,
            }
        )
        _attempt("saving the profile", self.profile.save, None)
