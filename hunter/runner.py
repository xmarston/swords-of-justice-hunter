"""
Runs the hunt: capture card -> screen state -> Brain -> controller.

    hunter = Hunter(on_event=print)
    hunter.run(stop_event)          # blocks until stopped, a shiny, or an error

Events passed to on_event(kind, data):
    "status"    {"phase", "encounters", "state"}
    "encounter" {"n", "result"}             every judged battle
    "stop"      {"kind", "reason", "clip"}  the hunt has ended
"""

from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import logging
import os
import pathlib
import queue
import threading
import time

import cv2
import numpy as np

from . import brain as b
from . import controller as c
from .capture import Capture
from .detectors import classify
from .encounter import Encounter, _sparkle_job

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CLIPS = ROOT / "clips"
LOGS = ROOT / "logs"

# Sparkle search on every 1080p frame (JPEG decode + 4 threshold passes) costs ~22 ms of CPU per
# frame, more with hail and daylight. With 3 threads it fell behind from 06:00 on 2026-11-30 and
# the verdict came 4-7 s after the battle menu. Worker processes don't share Python's lock:
# ~150 frames/s with 8 vs ~50-90 with threads on this PC, well above the capture's 60.
SPARKLE_WORKERS = max(2, min(8, (os.cpu_count() or 4) - 4))


def above_normal_priority() -> bool:
    """Run this process above normal priority, so other busy programs can't starve the hunt."""
    if os.name != "nt":
        return False
    import ctypes
    k = ctypes.windll.kernel32
    k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    # -1 is the current-process handle; as a plain int ctypes would cut it to 32 bits.
    return bool(k.SetPriorityClass(ctypes.c_void_p(-1), 0x8000))     # ABOVE_NORMAL_PRIORITY_CLASS


def _worker_init():
    above_normal_priority()


def _sparkle_pool() -> cf.Executor:
    pool = cf.ProcessPoolExecutor(SPARKLE_WORKERS, initializer=_worker_init)
    # Start the workers and load OpenCV in them now, not during the first battle.
    blank = cv2.imencode(".jpg", np.zeros((1080, 1920, 3), np.uint8))[1].tobytes()
    list(pool.map(_sparkle_job, range(SPARKLE_WORKERS * 2), [blank] * (SPARKLE_WORKERS * 2)))
    return pool

log = logging.getLogger("hunter")


def _decode_small(jpg: bytes):
    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)


class Stats:
    def __init__(self, path=DATA / "stats.json"):
        self.path = path
        self.data = {"encounters": 0, "sessions": []}
        if path.exists():
            self.data.update(json.loads(path.read_text(encoding="utf-8")))

    def save(self):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")


class Hunter:
    def __init__(self, port: str = "COM5", on_event=None, max_encounters: int | None = None,
                 save_clip: bool = True, switch_capture: bool = True):
        self.port = port
        self.switch_capture = switch_capture
        self.on_event = on_event or (lambda kind, data: None)
        self.max_encounters = max_encounters
        self.save_clip = save_clip
        self.stats = Stats()
        self.session = 0
        self.brain = b.Brain()
        self.latest_jpg: bytes | None = None   # for a live view
        self.state = None

    def _emit(self, event, **data):
        try:
            self.on_event(event, data)
        except Exception:
            log.exception("event handler failed")

    # ------------------------------------------------------------------ main loop
    def run(self, stop: threading.Event, cap: Capture | None = None):
        """Blocks until stopped. Pass an already-running Capture to share it (the app's live view)."""
        LOGS.mkdir(exist_ok=True)
        CLIPS.mkdir(exist_ok=True)
        pool = _sparkle_pool()
        stop_kind, stop_reason = "user", "Parado por el usuario."
        own_cap = cap is None
        if own_cap:
            cap = Capture().start()
        try:
            pad = c.Controller(self.port).connect()
        except Exception:
            if own_cap:
                cap.stop()
            raise
        q = cap.subscribe()
        log.info("hunt started: %s", pad.info)
        resets_left = 1     # automatic ESP32 restarts; refilled by every counted encounter
        seen = None         # last screen logged during flee
        try:
            enc: Encounter | None = None
            while not stop.is_set():
                if not cap.alive:
                    stop_kind, stop_reason = "error", "La capturadora se ha cerrado (¿la ha cogido OBS u otro programa?)."
                    break
                if pad.dev.fatal:
                    stop_kind, stop_reason = "error", f"Error del ESP32: {pad.dev.fatal}"
                    break
                try:
                    items = [q.get(timeout=1.0)]
                except queue.Empty:
                    stop_kind, stop_reason = "error", "La capturadora no manda imágenes desde hace 1 s."
                    break
                while True:
                    try:
                        items.append(q.get_nowait())
                    except queue.Empty:
                        break
                self.latest_jpg = items[-1][2]

                # During the leaving/encounter phases every frame matters; otherwise only the newest.
                every = self.brain.phase in ("leaving", "encounter")
                actions = []
                for _, t, jpg in (items if every else items[-1:]):
                    small = _decode_small(jpg)
                    if enc is not None:
                        if enc.feed(t, small, jpg=jpg):
                            res = enc.result()
                            enc = None
                            self.session += 1
                            log.info("encounter %d: %s", self.stats.data["encounters"] + 1, res.summary())
                            self._emit("encounter", n=self.stats.data["encounters"] + 1, result=res)
                            actions = self.brain.encounter_result(res, t, classify(small))
                            if actions:
                                break
                        continue
                    self.state = classify(small)
                    phase_before = self.brain.phase
                    acts = self.brain.observe(t, self.state)
                    if self.brain.phase in ("flee", "fleeing") and str(self.state) != seen:
                        seen = str(self.state)      # trace for diagnosing flee problems
                        log.info("%s: screen %s", self.brain.phase, seen)
                    if self.brain.phase != phase_before:
                        log.info("phase %s -> %s (screen %s)", phase_before, self.brain.phase, self.state)
                    for a in acts:
                        if isinstance(a, b.StartEncounter):
                            # The rest of this batch (and everything after) goes to the judge.
                            log.info("battle started")
                            enc = Encounter(a.t0, pool)
                    actions = [a for a in acts if not isinstance(a, b.StartEncounter)]
                    if actions:
                        break

                for act in actions:
                    if isinstance(act, b.Counted):
                        resets_left = 1
                        self.stats.data["encounters"] += 1
                        self.stats.save()
                        if self.max_encounters and self.session >= self.max_encounters:
                            stop_kind, stop_reason = "user", f"Hecho: {self.session} encuentros."
                            stop.set()
                            break
                    elif isinstance(act, b.Press):
                        self._press(pad, act.key)
                        t_done = time.monotonic()
                        self.brain.after_press(t_done)
                        _drain_older(q, t_done)
                    elif isinstance(act, b.Stop) and act.reason == b.CONTROLLER_HELP and resets_left:
                        # The console ignores our presses on a calm, non-battle screen. Restart the
                        # ESP32 from the PC (same as replugging it; sends no input) and start over
                        # from whatever is on screen. The first press after it gets swallowed, and
                        # the brain re-presses anything that had no effect.
                        resets_left -= 1
                        log.warning("console ignores the controller: restarting the ESP32")
                        self._emit("status", phase="resetting", encounters=self.stats.data["encounters"],
                                   state=str(self.state) if self.state else None)
                        pad.close()
                        try:
                            c.hard_reset(self.port)
                            pad = c.Controller(self.port).connect()
                        except Exception as e:  # noqa: BLE001
                            log.warning("controller restart failed: %s", e)
                            stop_kind, stop_reason = "error", b.CONTROLLER_HELP
                            stop.set()
                            break
                        log.info("controller restarted: %s", pad.info)
                        self.brain = b.Brain()
                        _drain_older(q, time.monotonic())
                        break
                    elif isinstance(act, b.Stop):
                        stop_kind, stop_reason = act.kind, act.reason
                        stop.set()
                        break
                self._emit("status", phase=self.brain.phase, encounters=self.stats.data["encounters"],
                           state=str(self.state) if self.state else None)
        finally:
            if self.switch_capture and stop_kind in ("shiny", "check"):
                # Holding Capture makes the console save its last 30 s of video. It is handled by
                # the console, not the game, so the battle is untouched (a short press would only
                # take a screenshot). The sparkles are ~8 s before the verdict, well inside 30 s.
                try:
                    pad.press(c.CAPTURE, hold_ms=1500, release_ms=100)
                    pad.wait(5)
                    log.info("held Capture: the Switch saves its last 30 s")
                except Exception:  # noqa: BLE001
                    log.exception("could not hold Capture")
            # Only stop the queue: no further presses of any kind.
            pad.close()
            cap.unsubscribe(q)
            clip = None
            snapshot = cap.latest_jpeg()[2] or self.latest_jpg
            if self.save_clip and stop_kind in ("shiny", "check", "error"):
                stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                clip = CLIPS / f"{stamp}-{stop_kind}.mp4"
                if not cap.save_clip(clip):
                    clip = None
            if own_cap:
                cap.stop()
            pool.shutdown(wait=False, cancel_futures=True)
            self.stats.data["sessions"].append({
                "end": dt.datetime.now().isoformat(timespec="seconds"),
                "encounters": self.session, "stop": stop_kind, "reason": stop_reason})
            self.stats.save()
            log.info("hunt stopped (%s): %s", stop_kind, stop_reason)
            self._emit("stop", kind=stop_kind, reason=stop_reason, clip=str(clip) if clip else None,
                       snapshot=snapshot)

    @staticmethod
    def _press(pad: c.Controller, key: str):
        log.debug("press %s", key)
        if key in c.DPAD_NAMES:
            pad.dpad(c.DPAD_NAMES[key], 80, 120)
        else:
            pad.press(c.BUTTON_NAMES[key], 80, 120)
        pad.wait()


def _drain_older(q: queue.Queue, t: float):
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
