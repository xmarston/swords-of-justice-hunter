"""Runs the hunt: capture card -> screen state -> Brain -> controller.

    hunter = Hunter(on_event=print)
    hunter.run(stop_event)          # blocks until stopped, a shiny, or an error

Events passed to on_event(kind, data):
    "status"     {"phase", "encounters", "state", "calibration"}
    "encounter"  {"n", "result", "clip"}     every judged battle (clip: near-miss video name)
    "calibrated" {"timings"}                 the profile has just been calibrated
    "stop"       {"kind", "reason", "clip", "recalibrate"}  the hunt has ended
"""

from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import logging
import os
import queue
import re
import threading
import time

import cv2
import numpy as np

from sojhunter import i18n
from sojhunter.device import controller as c
from sojhunter.paths import CLIPS, LOGS
from sojhunter.vision.capture import Capture, encode_clip
from sojhunter.vision.detectors import classify
from sojhunter.winutil import above_normal_priority
from sojhunter.hunt import brain as b
from sojhunter.hunt.encounter import Encounter, _sparkle_job
from sojhunter.hunt.profiles import Calibration, Profile

# Sparkle search on every 1080p frame (JPEG decode + 4 threshold passes) costs ~22 ms of CPU per
# frame, more with hail and daylight. With 3 threads it fell behind from 06:00 on 2026-11-30 and
# the verdict came 4-7 s after the battle menu. Worker processes don't share Python's lock:
# ~150 frames/s with 8 vs ~50-90 with threads on this PC, well above the capture's 60.
SPARKLE_WORKERS = max(2, min(8, (os.cpu_count() or 4) - 4))


def _worker_init():
    above_normal_priority()


def _sparkle_pool() -> cf.Executor:
    pool = cf.ProcessPoolExecutor(SPARKLE_WORKERS, initializer=_worker_init)
    # Start the workers and load OpenCV in them now, not during the first battle.
    blank = cv2.imencode(".jpg", np.zeros((1080, 1920, 3), np.uint8))[1].tobytes()
    list(
        pool.map(
            _sparkle_job, range(SPARKLE_WORKERS * 2), [blank] * (SPARKLE_WORKERS * 2)
        )
    )
    return pool


log = logging.getLogger("hunter")

# Near misses: normal encounters whose sparkle score came close to the stop threshold. Their
# battle intro is kept as a clip to see what raised the score (snow, the lead's own effects...).
NEAR_MISS_KEEP = 30  # newest clips kept; older ones are deleted
NEAR_MISS_LEAD = 1.0  # seconds of video before the white flash


NEAR_MISS_RE = re.compile(r"^(\d{8})-(\d{6})-near-miss-(\d+)-(\d+\.\d+)\.mp4$")


def near_miss_name(n: int, alpha: float) -> str:
    return f"{dt.datetime.now():%Y%m%d-%H%M%S}-near-miss-{n}-{alpha:.2f}.mp4"


def list_near_misses(folder) -> list[dict]:
    """The finished near-miss clips, newest first: name, encounter number, score and time."""
    out = []
    for f in folder.glob("*-near-miss-*.mp4"):
        m = NEAR_MISS_RE.match(f.name)
        if not m:
            continue  # e.g. one still being written (.partial.mp4)
        d, t, n, score = m.groups()
        out.append(
            {
                "name": f.name,
                "n": int(n),
                "score": float(score),
                "time": f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:{t[2:4]}:{t[4:]}",
            }
        )
    return sorted(out, key=lambda c: c["name"], reverse=True)


def prune_near_misses(folder, keep: int = NEAR_MISS_KEEP) -> list:
    """Delete all but the newest `keep` near-miss clips (names start with their time)."""
    done = sorted(
        f for f in folder.glob("*-near-miss-*.mp4") if NEAR_MISS_RE.match(f.name)
    )
    old = done[:-keep] if keep else []
    for f in old:
        try:
            f.unlink()
        except OSError:
            pass
    return old


def _save_near_miss(data: bytes, path):
    # Written under another name first, so a half-written clip is never listed or played.
    part = path.with_name(path.stem + ".partial.mp4")
    try:
        if encode_clip(data, part, background=True):
            part.replace(path)
            log.info("near-miss clip saved: %s", path.name)
        else:
            log.warning("near-miss clip failed: %s", path.name)
    except OSError as e:
        log.warning("near-miss clip failed: %s: %s", path.name, e)
    finally:
        part.unlink(missing_ok=True)
    prune_near_misses(path.parent)


def _decode_small(jpg: bytes):
    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)


class Hunter:
    def __init__(
        self,
        port: str,
        profile: Profile,
        camp_slot: int = b.DEFAULT_CAMP_SLOT,
        on_event=None,
        max_encounters: int | None = None,
        save_clip: bool = True,
        switch_capture: bool = True,
        near_miss_at: float | None = None,
    ):
        self.port = port
        self.profile = profile
        self.camp_slot = camp_slot
        self.calibration = Calibration() if profile.timings is None else None
        self.switch_capture = switch_capture
        self.on_event = on_event or (lambda kind, data: None)
        self.max_encounters = max_encounters
        self.save_clip = save_clip
        self.near_miss_at = near_miss_at  # None = keep no near-miss clips
        self.session = 0
        self.brain = b.Brain(camp_slot)
        self.latest_jpg: bytes | None = None  # for a live view
        self.state = None

    def _calibration_progress(self):
        c_ = self.calibration
        return [len(c_.samples), c_.needed] if c_ else None

    def _status(self, phase: str):
        self._emit(
            "status",
            phase=phase,
            encounters=self.profile.encounters,
            state=str(self.state) if self.state else None,
            calibration=self._calibration_progress(),
        )

    def _calibrate(self, res):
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

    def _near_miss(self, cap: Capture, res, n: int, flash_t: float) -> str | None:
        """Start saving the intro of a normal encounter that scored near a shiny. Returns its name."""
        at = self.near_miss_at
        if not (at and res.flee and res.max_sparkle >= at):
            return None
        name = near_miss_name(n, res.max_sparkle)
        data = cap.frames_since(flash_t - NEAR_MISS_LEAD)
        threading.Thread(
            target=_save_near_miss, args=(data, CLIPS / name), daemon=True
        ).start()
        return name

    def _emit(self, event, **data):
        try:
            self.on_event(event, data)
        except Exception:
            log.exception("event handler failed")

    # ------------------------------------------------------------------ main loop
    def run(self, stop: threading.Event, cap: Capture):
        """Blocks until stopped. `cap` is the app's running Capture (shared with the live view)."""
        LOGS.mkdir(parents=True, exist_ok=True)
        CLIPS.mkdir(parents=True, exist_ok=True)
        pad = c.Controller(self.port).connect()
        try:
            pool = _sparkle_pool()
        except BaseException:
            pad.close()
            raise
        stop_kind, stop_reason = "user", i18n.t("stop.by_user")
        stop_recal = False
        q = cap.subscribe()
        log.info(
            "hunt started: %s, profile %s (%s), camp slot %d",
            pad.info,
            self.profile.id,
            "calibrated" if self.calibration is None else "calibrating",
            self.camp_slot,
        )
        resets_left = 1  # automatic ESP32 restarts; refilled by every counted encounter
        seen = None  # last screen logged during flee
        try:
            enc: Encounter | None = None
            while not stop.is_set():
                if not cap.alive:
                    stop_kind, stop_reason = "error", i18n.t("stop.capture_closed")
                    break
                if pad.dev.fatal:
                    stop_kind, stop_reason = (
                        "error",
                        i18n.t("stop.esp32_error", error=pad.dev.fatal),
                    )
                    break
                try:
                    items = [q.get(timeout=1.0)]
                except queue.Empty:
                    stop_kind, stop_reason = "error", i18n.t("stop.no_frames")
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
                for _, t, jpg in items if every else items[-1:]:
                    small = _decode_small(jpg)
                    if enc is not None:
                        if enc.feed(t, small, jpg=jpg):
                            res = enc.result()
                            flash_t, enc = enc.t0, None
                            self.session += 1
                            self._calibrate(res)
                            n = self.profile.encounters + 1
                            log.info("encounter %d: %s", n, res.summary())
                            clip = self._near_miss(cap, res, n, flash_t)
                            self._emit("encounter", n=n, result=res, clip=clip)
                            actions = self.brain.encounter_result(
                                res, t, classify(small)
                            )
                            if actions:
                                break
                        continue
                    self.state = classify(small)
                    phase_before = self.brain.phase
                    acts = self.brain.observe(t, self.state)
                    if (
                        self.brain.phase in ("flee", "fleeing")
                        and str(self.state) != seen
                    ):
                        seen = str(self.state)  # trace for diagnosing flee problems
                        log.info("%s: screen %s", self.brain.phase, seen)
                    if self.brain.phase != phase_before:
                        log.info(
                            "phase %s -> %s (screen %s)",
                            phase_before,
                            self.brain.phase,
                            self.state,
                        )
                    for a in acts:
                        if isinstance(a, b.StartEncounter):
                            # The rest of this batch (and everything after) goes to the judge.
                            log.info("battle started")
                            enc = Encounter(a.t0, pool, self.profile.timings)
                    actions = [a for a in acts if not isinstance(a, b.StartEncounter)]
                    if actions:
                        break

                for act in actions:
                    if isinstance(act, b.Counted):
                        resets_left = 1
                        self.profile.encounters += 1
                        self.profile.save()
                        if self.max_encounters and self.session >= self.max_encounters:
                            stop_kind, stop_reason = (
                                "user",
                                i18n.t("stop.done", n=self.session),
                            )
                            stop.set()
                            break
                    elif isinstance(act, b.Press):
                        self._press(pad, act.key)
                        t_done = time.monotonic()
                        self.brain.after_press(t_done)
                        _drain_older(q, t_done)
                    elif (
                        isinstance(act, b.Stop)
                        and act.key == b.CONTROLLER_HELP
                        and resets_left
                    ):
                        # The console ignores our presses on a calm, non-battle screen. Restart the
                        # ESP32 from the PC (same as replugging it; sends no input) and start over
                        # from whatever is on screen. The first press after it gets swallowed, and
                        # the brain re-presses anything that had no effect.
                        resets_left -= 1
                        log.warning(
                            "console ignores the controller: restarting the ESP32"
                        )
                        self._status("resetting")
                        pad.close()
                        try:
                            c.hard_reset(self.port)
                            pad = c.Controller(self.port).connect()
                        except Exception as e:
                            log.warning("controller restart failed: %s", e)
                            stop_kind, stop_reason = "error", act.reason
                            stop.set()
                            break
                        log.info("controller restarted: %s", pad.info)
                        self.brain = b.Brain(self.camp_slot)
                        _drain_older(q, time.monotonic())
                        break
                    elif isinstance(act, b.Stop):
                        stop_kind, stop_reason, stop_recal = (
                            act.kind,
                            act.reason,
                            act.recalibrate,
                        )
                        stop.set()
                        break
                self._status(self.brain.phase)
        finally:
            if self.switch_capture and stop_kind in ("shiny", "check"):
                # Holding Capture makes the console save its last 30 s of video. It is handled by
                # the console, not the game, so the battle is untouched (a short press would only
                # take a screenshot). The sparkles are ~8 s before the verdict, well inside 30 s.
                try:
                    pad.press(c.CAPTURE, hold_ms=1500, release_ms=100)
                    pad.wait(5)
                    log.info("held Capture: the Switch saves its last 30 s")
                except Exception:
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
            pool.shutdown(wait=False, cancel_futures=True)
            self.profile.sessions.append(
                {
                    "end": dt.datetime.now().isoformat(timespec="seconds"),
                    "encounters": self.session,
                    "stop": stop_kind,
                    "reason": stop_reason,
                }
            )
            self.profile.save()
            log.info("hunt stopped (%s): %s", stop_kind, stop_reason)
            self._emit(
                "stop",
                kind=stop_kind,
                reason=stop_reason,
                clip=str(clip) if clip else None,
                snapshot=snapshot,
                recalibrate=stop_recal,
            )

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
