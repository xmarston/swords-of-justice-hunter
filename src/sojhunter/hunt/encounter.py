"""
Judges one wild encounter, from the white flash that starts the battle until the
battle menu appears.

Every frame is used (stamped by the capture thread), so the timings don't depend
on how fast we process. Sparkle search runs on a thread pool in parallel.

The verdict is deliberately one-sided: "flee" only when the encounter matches a
normal Cobalion intro in every measured way. Anything else is "stop", and the
hunter then sends no more input so the user can check it.
"""

from __future__ import annotations

import concurrent.futures as cf
from dataclasses import dataclass

import cv2
import numpy as np

from ..vision import detectors as d
from ..vision import shiny

# Normal Cobalion intro, measured on 60 fps captures (seconds). See tools_shiny.py.
BASELINE = {
    "to_dialog1": 1.50,   # white flash -> "¡Un Cobalion salvaje te corta el paso!"
    "dialog1": 2.22,
    "gap": 0.42,          # PA's "wild animation" window ends here; a shiny makes it longer
    "dialog2": 2.48,      # "¡Adelante, Tornadus!"
    "to_menu": 1.18,      # end of dialog 2 -> battle menu
    # (identical to 10 ms in all 5 encounters of recordings/20261129-214201-manual.mkv)
}
# In a hailstorm the game adds "Está granizando..." after Tornadus is sent out, i.e. after the window
# where a shiny would show. Medians of 5 live encounters, 2026-11-30 00:04-00:06 (60 fps).
HAIL = {
    "to_dialog1": 1.62,   # ~0.12 s later than without hail
    "dialog1": 2.22, "gap": 0.42, "dialog2": 2.47,   # unchanged
    "weather_gap": 0.75,  # end of dialog 2 -> hail message (hail animation)
    "weather": 0.61,      # "Está granizando..."
    "to_menu": 0.72,      # end of the hail message -> battle menu
}
TOLERANCE = 0.30          # seconds, per interval
SPARKLE_STOP = 1.0        # normal encounters peak at 0.4 in clear weather
# Hail flakes look like PA's square sparkles: in 165 hail encounters (2026-11-30) the peak was
# 0.3-0.7 and once 1.10, a normal Cobalion that stopped the hunt. Under hail we only stop on
# sparkles at PA's own shiny threshold. A real shiny is still caught by the timing: its
# animation delays dialog 2 by ~2.3 s, far outside TOLERANCE.
SPARKLE_STOP_HAIL = shiny.ALPHA_THRESHOLD
MAX_FRAME_GAP = 0.25      # a longer hole in the capture means we may have missed something
TIMEOUT = 30.0
MENU_CONFIRM = 0.15


@dataclass
class Result:
    flee: bool
    reasons: list[str]
    verdict: shiny.Verdict
    timings: dict[str, float]
    max_sparkle: float
    frames: int
    sparkle_frames: int
    max_gap: float
    best_sparkle_t: float | None = None
    sparkle_at: float | None = None   # seconds after the white flash

    def summary(self) -> str:
        t = " ".join(f"{k}={v:.2f}" for k, v in self.timings.items())
        head = "FLEE" if self.flee else "STOP: " + "; ".join(self.reasons)
        at = f" at {self.sparkle_at:.2f}s" if self.sparkle_at is not None and self.max_sparkle >= 0.5 else ""
        return (f"{head} | {self.verdict} | max sparkle {self.max_sparkle:.2f}{at} | {t} | "
                f"frames {self.frames}")


def merge_segments(samples, min_gap=0.12, min_len=0.15):
    """(t, on) samples -> list of [start, end] 'on' segments, small blips removed."""
    segs = []
    start = None
    last_t = None
    for t, on in samples:
        if on and start is None:
            start = t
        elif not on and start is not None:
            segs.append([start, last_t])
            start = None
        last_t = t
    if start is not None:
        segs.append([start, last_t])
    merged = []
    for s in segs:
        if merged and s[0] - merged[-1][1] < min_gap:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    return [s for s in merged if s[1] - s[0] >= min_len]


def _sparkle_job(t, jpg):
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    return t, shiny.sparkles(img)


class Encounter:
    def __init__(self, t0: float, pool: cf.Executor | None = None, sparkle_every: int = 1):
        self.t0 = t0
        self.pool = pool or cf.ThreadPoolExecutor(3)
        self._own_pool = pool is None
        self.sparkle_every = sparkle_every
        self.samples: list[tuple[float, bool]] = []
        self.jobs: list[cf.Future] = []
        self.menu_since = None
        self.menu_t = None
        self.done = False
        self.timed_out = False
        self.last_t = t0
        self.max_gap = 0.0
        self.n = 0

    def feed(self, t: float, small_bgr, jpg: bytes | None = None, full_bgr=None) -> bool:
        """One frame (small image for dialog/menu, JPEG or full image for sparkles). True when finished."""
        if self.done:
            return True
        self.max_gap = max(self.max_gap, t - self.last_t)
        self.last_t = t
        if t - self.t0 > TIMEOUT:
            self.done = self.timed_out = True
            return True
        if self.n % self.sparkle_every == 0:
            if full_bgr is not None:
                self.jobs.append(self.pool.submit(lambda a, b: (a, shiny.sparkles(b)), t, full_bgr))
            elif jpg is not None:
                self.jobs.append(self.pool.submit(_sparkle_job, t, jpg))
        self.n += 1
        if d.battle_menu_cursor(small_bgr):
            if self.menu_since is None:
                self.menu_since = t
            if t - self.menu_since >= MENU_CONFIRM:
                self.menu_t = self.menu_since
                self.done = True
                return True
        else:
            self.menu_since = None
        self.samples.append((t, d.battle_dialog(small_bgr)))
        return False

    def result(self) -> Result:
        sparks = sorted((f.result() for f in self.jobs), key=lambda x: x[0])
        if self._own_pool:
            self.pool.shutdown(wait=False)
        reasons = []

        # PA's own score, replayed from the timestamped samples.
        trk = shiny.EncounterTracker(self.t0)
        si = 0
        for t, on in self.samples:
            trk.dialog(on, t)
            while si < len(sparks) and sparks[si][0] <= t:
                if trk.in_wild_animation:
                    trk.add_sparkles(sparks[si][1], sparks[si][0])
                si += 1
        if self.menu_t is not None:
            trk.battle_menu(self.menu_t)
        verdict = trk.verdict()

        best_t, max_alpha = None, 0.0
        for t, s in sparks:
            if s.alpha > max_alpha:
                best_t, max_alpha = t, s.alpha

        timings = {}
        segs = merge_segments([s for s in self.samples if self.menu_t is None or s[0] < self.menu_t])
        if self.timed_out or self.menu_t is None:
            reasons.append("no battle menu")
        if len(segs) == 2:
            (a1, b1), (a2, b2) = segs
            timings = {"to_dialog1": a1 - self.t0, "dialog1": b1 - a1, "gap": a2 - b1,
                       "dialog2": b2 - a2, "to_menu": (self.menu_t or b2) - b2}
            base = BASELINE
        elif len(segs) == 3:
            # Only the hail pattern is accepted; any other third dialog stops the hunt.
            (a1, b1), (a2, b2), (a3, b3) = segs
            timings = {"to_dialog1": a1 - self.t0, "dialog1": b1 - a1, "gap": a2 - b1,
                       "dialog2": b2 - a2, "weather_gap": a3 - b2, "weather": b3 - a3,
                       "to_menu": (self.menu_t or b3) - b3}
            base = HAIL
        else:
            reasons.append(f"{len(segs)} dialogs instead of 2")
            base = None
        if base:
            off = [f"{k} {v:.2f}s (normal {base[k]:.2f}s)" for k, v in timings.items()
                   if abs(v - base[k]) > TOLERANCE]
            if off and len(segs) == 3:
                reasons.append("3 dialogs and not the hail pattern: " + "; ".join(off))
            else:
                reasons.extend(off)
        if verdict.shiny:
            reasons.append(f"PA detector: {verdict.kind}")
        if max_alpha >= (SPARKLE_STOP_HAIL if base is HAIL else SPARKLE_STOP):
            reasons.append(f"sparkles alpha {max_alpha:.2f}")
        if self.max_gap > MAX_FRAME_GAP:
            reasons.append(f"capture stalled {self.max_gap:.2f}s")
        span = (self.menu_t or self.last_t) - self.t0
        expected = span * 60 / self.sparkle_every
        if len(sparks) < 0.8 * expected:
            reasons.append(f"only {len(sparks)} sparkle frames of ~{expected:.0f}")
        return Result(not reasons, reasons, verdict, timings, max_alpha, self.n, len(sparks),
                      self.max_gap, best_t, None if best_t is None else best_t - self.t0)
