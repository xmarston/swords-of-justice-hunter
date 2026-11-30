"""Judges one wild encounter.

It covers the time from the white flash that starts the battle until the battle menu
appears.

Every frame is used (stamped by the capture thread), so the timings don't depend
on how fast we process. Sparkle search runs on a thread pool in parallel.

The verdict is deliberately one-sided: "flee" only when the encounter matches the
profile's normal intro (see profiles.py) in every measured way. Anything else is
"stop", and the hunter then sends no more input so the user can check it.

What is measured (seconds, from the white flash that starts the battle):

    to_dialog1  flash -> first dialog ("A wild X appeared!")
    dialog1     first dialog on screen
    gap         first dialog -> second one. PA's "wild animation" window: a shiny's
                sparkle animation plays here and makes it ~2.3 s instead of ~0.4 s
    dialog2     second dialog ("Go! <your Pokémon>!")
    to_menu     last dialog -> battle menu

These depend on the target Pokémon, the lead Pokémon and the game language, so each
profile calibrates them. Weather ("It's hailing.") or abilities add dialogs after
dialog 2, after the window where a shiny shows; they are accepted within loose bounds
and never need calibrating.
"""

from __future__ import annotations

import concurrent.futures as cf
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import cv2
import numpy as np

from sojhunter.vision import detectors as d
from sojhunter.vision import shiny

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from numpy.typing import NDArray

    type Image = NDArray[np.uint8]

__all__ = [
    "CORE",
    "SPARKLE_STOP",
    "TIMEOUT",
    "TOLERANCE",
    "Baseline",
    "Encounter",
    "Result",
    "Timings",
    "check_timings",
    "merge_segments",
    "timings_of",
]

# Measured interval lengths of one encounter, in seconds.
Timings = dict[str, float]
# What a profile stores: the same intervals, but "to_menu" is None when every calibration
# encounter had weather (see Calibration.baseline()).
Baseline = dict[str, float | None]

CORE = ("to_dialog1", "dialog1", "gap", "dialog2")  # compared with the profile
TOLERANCE = 0.30  # seconds, per interval. Measured spread of normal encounters: ~0.05 s
# Without a calibrated profile the wild-animation gap must still look normal (~0.4 s measured;
# a shiny makes it ~2.3 s).
UNCALIBRATED_MAX_GAP = 1.0
# Extra dialogs after dialog 2 (weather, abilities). Measured hail: 0.75 s of animation, then
# a 0.6 s message, then 0.72 s to the menu.
MAX_EXTRA_DIALOGS = 2
EXTRA_GAP_MAX = 2.0
EXTRA_DIALOG_MAX = 4.0
DEFAULT_TO_MENU = 1.5  # bound for the time to the menu when the profile has none
SPARKLE_STOP = 1.0  # normal encounters peak at 0.4 in clear weather
# Weather particles look like PA's square sparkles: in 165 hail encounters the peak was 0.3-0.7
# and once 1.10, a normal encounter that stopped the hunt. With weather we only stop on sparkles
# at PA's own shiny threshold. A real shiny is still caught by the timing: its animation delays
# dialog 2 by ~2.3 s, far outside TOLERANCE.
SPARKLE_STOP_WEATHER = shiny.ALPHA_THRESHOLD
MAX_FRAME_GAP = 0.25  # a longer hole in the capture means we may have missed something
TIMEOUT = 30.0  # seconds without a battle menu before the judge gives up
MENU_CONFIRM = 0.15  # seconds the battle menu must hold before it counts
# The capture card delivers 60 frames per second (the app asks for it). The judge expects about
# that many sparkle results per second of battle, and flags the encounter when too few arrive.
ASSUMED_FPS = 60
MIN_SPARKLE_FRAME_RATIO = 0.8  # of the expected frames
SEGMENT_MIN_GAP = 0.12  # dialog blips closer than this are one dialog
SEGMENT_MIN_LEN = 0.15  # shorter "dialogs" are noise
SPARKLE_POOL_THREADS = 3  # when no pool is given


@dataclass
class Result:
    """The judge's verdict on one encounter."""

    flee: bool
    reasons: list[str]
    verdict: shiny.Verdict
    timings: Timings
    max_sparkle: float
    frames: int
    sparkle_frames: int
    max_gap: float
    best_sparkle_t: float | None = None
    sparkle_at: float | None = None  # seconds after the white flash
    extra_dialogs: int = 0  # dialogs after dialog 2 (weather, abilities)
    # Only the dialog lengths are off, and nothing points at a shiny: most likely the lead
    # Pokémon changed since the profile was calibrated (a save's game language is fixed).
    recalibrate: bool = False

    def summary(self) -> str:
        """One log line: verdict, reasons, sparkle score and the measured intervals."""
        t = " ".join(f"{k}={v:.2f}" for k, v in self.timings.items())
        head = "FLEE" if self.flee else "STOP: " + "; ".join(self.reasons)
        at = (
            f" at {self.sparkle_at:.2f}s"
            if self.sparkle_at is not None and self.max_sparkle >= 0.5
            else ""
        )
        return (
            f"{head} | {self.verdict} | max sparkle {self.max_sparkle:.2f}{at} | {t} | "
            f"frames {self.frames}"
        )


def merge_segments(
    samples: Iterable[tuple[float, bool]],
    min_gap: float = SEGMENT_MIN_GAP,
    min_len: float = SEGMENT_MIN_LEN,
) -> list[list[float]]:
    """(t, on) samples -> list of [start, end] 'on' segments, small blips removed."""
    segs: list[list[float]] = []
    start: float | None = None
    last_t = 0.0
    for t, on in samples:
        if on and start is None:
            start = t
        elif not on and start is not None:
            segs.append([start, last_t])
            start = None
        last_t = t
    if start is not None:
        segs.append([start, last_t])
    merged: list[list[float]] = []
    for s in segs:
        if merged and s[0] - merged[-1][1] < min_gap:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    return [s for s in merged if s[1] - s[0] >= min_len]


def _sparkle_job(t: float, jpg: bytes) -> tuple[float, shiny.SparkleSet]:
    """Sparkle search on one JPEG frame. Runs in a worker process or thread."""
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("frame is not a decodable JPEG")
    return t, shiny.sparkles(cast("Image", img))


def _sparkle_of(t: float, img: Image) -> tuple[float, shiny.SparkleSet]:
    return t, shiny.sparkles(img)


class Encounter:
    """Collects every frame of one battle intro and judges it with `result()`.

    Feed each frame to `feed()` until it returns True, then call `result()`.
    """

    def __init__(
        self,
        t0: float,
        pool: cf.Executor | None = None,
        baseline: Baseline | None = None,
        sparkle_every: int = 1,
    ) -> None:
        """Start judging a battle.

        Args:
            t0: Monotonic time of the white flash that starts the battle.
            pool: Where the sparkle search runs. Without one, a small thread pool is
                created on first use and released when the battle ends.
            baseline: The profile's calibrated timings, or None while calibrating.
            sparkle_every: Search every n-th frame for sparkles.
        """
        self.t0 = t0
        self.baseline = baseline
        self.pool = pool
        self._own_pool = pool is None
        self.sparkle_every = sparkle_every
        self.samples: list[tuple[float, bool]] = []
        self.jobs: list[cf.Future[tuple[float, shiny.SparkleSet]]] = []
        self.menu_since: float | None = None
        self.menu_t: float | None = None
        self.done = False
        self.timed_out = False
        self.last_t = t0
        self.max_gap = 0.0
        self.n = 0

    def _executor(self) -> cf.Executor:
        if self.pool is None:
            self.pool = cf.ThreadPoolExecutor(
                SPARKLE_POOL_THREADS, thread_name_prefix="sparkle"
            )
        return self.pool

    def close(self) -> None:
        """Release the thread pool this encounter created itself (no-op for a given pool)."""
        if self._own_pool and self.pool is not None:
            self.pool.shutdown(wait=False)

    def feed(
        self,
        t: float,
        small_bgr: Image,
        jpg: bytes | None = None,
        full_bgr: Image | None = None,
    ) -> bool:
        """Take one frame: a small image for dialog/menu, a JPEG or full image for sparkles.

        Returns:
            True when the encounter is finished (battle menu up, or timed out).
        """
        if self.done:
            return True
        self.max_gap = max(self.max_gap, t - self.last_t)
        self.last_t = t
        if t - self.t0 > TIMEOUT:
            self.done = self.timed_out = True
            self.close()
            return True
        if self.n % self.sparkle_every == 0:
            if full_bgr is not None:
                self.jobs.append(self._executor().submit(_sparkle_of, t, full_bgr))
            elif jpg is not None:
                self.jobs.append(self._executor().submit(_sparkle_job, t, jpg))
        self.n += 1
        if d.battle_menu_cursor(small_bgr):
            if self.menu_since is None:
                self.menu_since = t
            if t - self.menu_since >= MENU_CONFIRM:
                self.menu_t = self.menu_since
                self.done = True
                self.close()
                return True
        else:
            self.menu_since = None
        self.samples.append((t, d.battle_dialog(small_bgr)))
        return False

    def _replay(
        self, sparks: Sequence[tuple[float, shiny.SparkleSet]]
    ) -> shiny.Verdict:
        """PA's own score, replayed from the timestamped samples."""
        trk = shiny.EncounterTracker(self.t0)
        si = 0
        for t, on in self.samples:
            trk.dialog(on, t)
            while si < len(sparks) and sparks[si][0] <= t:
                if trk.in_wild_animation:
                    # The frame's timestamp doubles as its id.
                    trk.add_sparkles(sparks[si][1], sparks[si][0])
                si += 1
        if self.menu_t is not None:
            trk.battle_menu(self.menu_t)
        return trk.verdict()

    def result(self) -> Result:
        """Judge the encounter. Waits for the sparkle search of the frames fed so far."""
        sparks = sorted((f.result() for f in self.jobs), key=lambda x: x[0])
        self.close()
        reasons: list[str] = []
        verdict = self._replay(sparks)

        best_t, max_alpha = None, 0.0
        for t, s in sparks:
            if s.alpha > max_alpha:
                best_t, max_alpha = t, s.alpha

        segs = merge_segments(
            s for s in self.samples if self.menu_t is None or s[0] < self.menu_t
        )
        if self.timed_out or self.menu_t is None:
            reasons.append("no battle menu")
        timings = timings_of(segs, self.t0, self.menu_t)
        extras = max(0, len(segs) - 2)
        off_core: list[str] = []
        if len(segs) < 2 or extras > MAX_EXTRA_DIALOGS:
            reasons.append(
                f"{len(segs)} dialogs instead of 2"
                + (
                    f" (+ up to {MAX_EXTRA_DIALOGS} after the 2nd)"
                    if len(segs) > 2
                    else ""
                )
            )
        else:
            off_core, off_other = check_timings(timings, extras, self.baseline)
            reasons.extend(off_core + off_other)
        if verdict.shiny:
            reasons.append(f"PA detector: {verdict.kind}")
        sparkle_hit = max_alpha >= (SPARKLE_STOP_WEATHER if extras else SPARKLE_STOP)
        if sparkle_hit:
            reasons.append(f"sparkles alpha {max_alpha:.2f}")
        if self.max_gap > MAX_FRAME_GAP:
            reasons.append(f"capture stalled {self.max_gap:.2f}s")
        span = (self.menu_t or self.last_t) - self.t0
        expected = span * ASSUMED_FPS / self.sparkle_every
        if len(sparks) < MIN_SPARKLE_FRAME_RATIO * expected:
            reasons.append(f"only {len(sparks)} sparkle frames of ~{expected:.0f}")
        recalibrate = (
            bool(off_core)
            and not any(r.startswith("gap ") for r in off_core)
            and not verdict.shiny
            and not sparkle_hit
        )
        return Result(
            flee=not reasons,
            reasons=reasons,
            verdict=verdict,
            timings=timings,
            max_sparkle=max_alpha,
            frames=self.n,
            sparkle_frames=len(sparks),
            max_gap=self.max_gap,
            best_sparkle_t=best_t,
            sparkle_at=None if best_t is None else best_t - self.t0,
            extra_dialogs=extras,
            recalibrate=recalibrate,
        )


def timings_of(
    segs: Sequence[Sequence[float]], t0: float, menu_t: float | None
) -> Timings:
    """Interval lengths from the dialog segments (see the module docstring)."""
    if len(segs) < 2:
        return {}
    (a1, b1), (a2, b2) = segs[:2]
    timings = {
        "to_dialog1": a1 - t0,
        "dialog1": b1 - a1,
        "gap": a2 - b1,
        "dialog2": b2 - a2,
    }
    end = b2
    for i, (a, b) in enumerate(segs[2:], 1):
        timings[f"extra_gap{i}"] = a - end
        timings[f"extra{i}"] = b - a
        end = b
    timings["to_menu"] = (menu_t or end) - end
    return timings


def check_timings(
    timings: Timings, extras: int, baseline: Baseline | None
) -> tuple[list[str], list[str]]:
    """(problems with the calibrated dialog timings, other problems) as readable strings."""
    core: list[str] = []
    other: list[str] = []
    if baseline:
        for k in CORE:
            normal = baseline[k]
            if normal is not None and abs(timings[k] - normal) > TOLERANCE:
                core.append(f"{k} {timings[k]:.2f}s (normal {normal:.2f}s)")
    elif timings["gap"] > UNCALIBRATED_MAX_GAP:
        core.append(f"gap {timings['gap']:.2f}s (normal ~0.4s, a shiny ~2.3s)")
    base_menu = (baseline or {}).get("to_menu")
    menu_limit = base_menu or DEFAULT_TO_MENU
    if extras == 0 and base_menu is not None:
        if abs(timings["to_menu"] - base_menu) > TOLERANCE:
            other.append(f"to_menu {timings['to_menu']:.2f}s (normal {base_menu:.2f}s)")
    elif timings["to_menu"] > menu_limit + TOLERANCE:
        other.append(
            f"to_menu {timings['to_menu']:.2f}s (normal up to {menu_limit:.2f}s)"
        )
    other.extend(
        f"extra dialog {i}: {timings[f'extra_gap{i}']:.2f}s + {timings[f'extra{i}']:.2f}s"
        for i in range(1, extras + 1)
        if timings[f"extra_gap{i}"] > EXTRA_GAP_MAX
        or timings[f"extra{i}"] > EXTRA_DIALOG_MAX
    )
    return core, other
