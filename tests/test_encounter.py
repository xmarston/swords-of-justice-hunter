"""Encounter judge verdicts from synthetic timelines (dialog on/off per frame + sparkle scores).

Also the pure helpers (segments, timings) and profile calibration.
"""

import concurrent.futures as cf
from dataclasses import dataclass

import cv2
import numpy as np
import pytest

from sojhunter.hunt import encounter as e
from sojhunter.hunt import profiles

FPS = 60

# A real intro: Cobalion against Tornadus, Spanish game, measured at 60 fps (2026-11-29/30).
CLEAR = {
    "to_dialog1": 1.50,
    "dialog1": 2.22,
    "gap": 0.42,
    "dialog2": 2.48,
    "to_menu": 1.18,
}
PROFILE = dict(CLEAR)  # what calibration stored for it
# Hail adds "Está granizando..." after dialog 2 (medians of 5 live encounters).
HAIL = {
    "to_dialog1": 1.62,
    "dialog1": 2.22,
    "gap": 0.42,
    "dialog2": 2.47,
    "extras": [(0.75, 0.61)],
    "to_menu": 0.72,
}


@dataclass
class FakeSparkles:
    alpha: float
    alpha_star: float = 0.0

    @property
    def alpha_square(self):
        return self.alpha


def judge(
    timeline,
    baseline=PROFILE,
    sparkle_at=None,
    sparkle=0.3,
    delay_dialog2=0.0,
    **changes,
):
    """Encounter whose dialogs follow `timeline` (+ `changes`); one frame gets the given sparkle."""
    tl = {**timeline, **changes}
    t0 = 100.0
    t = t0 + tl["to_dialog1"]
    segs = [(t, t + tl["dialog1"])]
    t += tl["dialog1"] + tl["gap"] + delay_dialog2
    segs.append((t, t + tl["dialog2"]))
    t += tl["dialog2"]
    for gap, length in tl.get("extras", []):
        t += gap
        segs.append((t, t + length))
        t += length
    menu = t + tl["to_menu"]

    enc = e.Encounter(t0, baseline=baseline)
    n = int((menu - t0) * FPS) + 1
    for i in range(n):
        ft = t0 + i / FPS
        enc.samples.append((ft, any(a <= ft < b for a, b in segs)))
        alpha = (
            sparkle
            if sparkle_at is not None and abs(ft - (t0 + sparkle_at)) < 0.5 / FPS
            else 0.3
        )
        f = cf.Future()
        f.set_result((ft, FakeSparkles(alpha)))
        enc.jobs.append(f)
    enc.menu_t = menu
    enc.last_t = menu
    enc.n = n
    return enc.result()


def window(tl):
    """Inside the wild-animation window: after dialog 1, before dialog 2."""
    return tl["to_dialog1"] + tl["dialog1"] + tl["gap"] / 2


# ----------------------------------------------------------------------------- calibrated profile
def test_normal_flees():
    r = judge(CLEAR)
    assert r.flee, r.reasons


def test_hail_flees():
    r = judge(HAIL)
    assert r.flee, r.reasons
    assert r.extra_dialogs == 1


def test_other_weather_flees():
    # Rain, snow, fog, an ability: any message after dialog 2 within loose bounds.
    for extras in ([(1.2, 1.0)], [(0.4, 2.5)], [(0.75, 0.61), (0.3, 1.8)]):
        r = judge(CLEAR, extras=extras, to_menu=0.9)
        assert r.flee, (extras, r.reasons)


def test_too_many_extra_dialogs_stop():
    r = judge(CLEAR, extras=[(0.5, 1.0)] * 3)
    assert not r.flee
    assert any("dialogs" in x for x in r.reasons), r.reasons


def test_long_extra_dialog_stops():
    r = judge(CLEAR, extras=[(0.5, 5.0)])
    assert not r.flee
    assert any("extra dialog" in x for x in r.reasons), r.reasons


def test_clear_weather_sparkle_stops():
    r = judge(CLEAR, sparkle_at=window(CLEAR), sparkle=1.1)
    assert not r.flee
    assert any("sparkles" in x for x in r.reasons), r.reasons


def test_hail_flake_sparkle_flees():
    # 2026-11-30 00:55, encounter 210: hail flakes scored 1.10 on a normal Cobalion.
    r = judge(HAIL, sparkle_at=window(HAIL), sparkle=1.1)
    assert r.flee, r.reasons
    assert abs(r.sparkle_at - window(HAIL)) < 0.02
    assert "at " in r.summary()


def test_hail_strong_sparkle_stops():
    r = judge(HAIL, sparkle_at=window(HAIL), sparkle=2.5)
    assert not r.flee, r.reasons


def test_shiny_delay_stops():
    # A shiny's animation pushes dialog 2 back ~2.3 s, sparkles or not, weather or not.
    for tl in (CLEAR, HAIL):
        r = judge(tl, delay_dialog2=1.9)
        assert not r.flee, r.reasons
        assert not r.recalibrate, r.reasons


def test_other_lead_pokemon_asks_to_recalibrate():
    # "Go! <lead>!" takes longer with another lead: stop, and say why it may be.
    r = judge(CLEAR, dialog2=3.1)
    assert not r.flee, r.reasons
    assert r.recalibrate, r.reasons


# ----------------------------------------------------------------------------- uncalibrated profile
def test_uncalibrated_normal_flees():
    r = judge(CLEAR, baseline=None)
    assert r.flee, r.reasons


def test_uncalibrated_shiny_delay_stops():
    r = judge(CLEAR, baseline=None, delay_dialog2=1.9)
    assert not r.flee
    assert any(x.startswith("gap ") for x in r.reasons), r.reasons


def test_uncalibrated_slow_menu_stops():
    r = judge(CLEAR, baseline=None, to_menu=2.5)
    assert not r.flee, r.reasons


# ----------------------------------------------------------------------------- calibration
def test_calibration_takes_medians():
    cal = profiles.Calibration()
    for i, d in enumerate((0.0, 0.02, -0.01, 0.03, 0.01)):
        tl = judge(HAIL if i == 2 else CLEAR, baseline=None, dialog1=2.22 + d).timings
        assert cal.add(tl) is None
    assert cal.done
    base = cal.baseline()
    assert abs(base["dialog1"] - 2.23) < 0.02, base
    assert abs(base["to_menu"] - 1.18) < 0.02, base
    # And the result judges like the hand-measured profile.
    assert judge(CLEAR, baseline=base).flee
    assert judge(HAIL, baseline=base).flee
    assert not judge(CLEAR, baseline=base, delay_dialog2=1.9).flee


def test_calibration_outlier_stops():
    cal = profiles.Calibration()
    for d2 in (2.48, 2.47, 2.49):
        assert cal.add(judge(CLEAR, baseline=None, dialog2=d2).timings) is None
    assert cal.add(judge(CLEAR, baseline=None, dialog2=3.2).timings), (
        "an outlier must stop the calibration"
    )


def test_calibration_only_hail_has_no_menu_time():
    cal = profiles.Calibration()
    for _ in range(5):
        cal.add(judge(HAIL, baseline=None).timings)
    base = cal.baseline()
    assert base["to_menu"] is None
    assert judge(CLEAR, baseline=base).flee
    assert judge(HAIL, baseline=base).flee


# ----------------------------------------------------------------------------- pure helpers
def segments(on_times, step=0.05):
    """(t, on) samples: `on_times` are (start, end) spans that are on, everything else off."""
    end = max(b for _, b in on_times) + 0.5
    n = int(end / step)
    return [(i * step, any(a <= i * step < b for a, b in on_times)) for i in range(n)]


def test_merge_segments_joins_close_spans_and_drops_blips():
    samples = segments([(1.0, 2.0), (2.05, 3.0), (5.0, 5.05), (6.0, 6.5)])
    segs = e.merge_segments(samples)
    assert (
        len(segs) == 2
    )  # the 0.05 s blip at 5.0 is dropped, the 0.05 s hole is bridged
    assert segs[0][0] == pytest.approx(1.0)
    assert segs[0][1] == pytest.approx(2.95)
    assert segs[1][0] == pytest.approx(6.0)


def test_merge_segments_keeps_distinct_spans_apart():
    segs = e.merge_segments(segments([(1.0, 2.0), (2.5, 3.5)]))
    assert len(segs) == 2


def test_merge_segments_keeps_a_span_that_is_still_open():
    samples = [(0.0, False), (1.0, True), (1.5, True), (2.0, True)]
    assert e.merge_segments(samples) == [[1.0, 2.0]]


def test_merge_segments_of_nothing():
    assert e.merge_segments([]) == []
    assert e.merge_segments([(0.0, False), (1.0, False)]) == []


def test_merge_segments_thresholds_are_parameters():
    samples = segments([(1.0, 1.1), (1.3, 2.0)])
    assert len(e.merge_segments(samples, min_gap=0.1, min_len=0.05)) == 2
    assert len(e.merge_segments(samples, min_gap=0.3, min_len=0.05)) == 1


def test_timings_of_needs_two_dialogs():
    assert e.timings_of([], 0.0, 5.0) == {}
    assert e.timings_of([[1.0, 2.0]], 0.0, 5.0) == {}


def test_timings_of_names_every_interval():
    t = e.timings_of([[1.5, 3.7], [4.1, 6.6], [7.3, 7.9]], 0.0, 8.6)
    assert t == pytest.approx(
        {
            "to_dialog1": 1.5,
            "dialog1": 2.2,
            "gap": 0.4,
            "dialog2": 2.5,
            "extra_gap1": 0.7,
            "extra1": 0.6,
            "to_menu": 0.7,
        }
    )


def test_check_timings_without_menu_baseline_uses_the_default_bound():
    base = {k: PROFILE[k] for k in e.CORE} | {"to_menu": None}
    t = {**PROFILE, "to_menu": e.DEFAULT_TO_MENU + e.TOLERANCE - 0.01}
    assert e.check_timings(t, 0, base) == ([], [])
    t["to_menu"] = e.DEFAULT_TO_MENU + e.TOLERANCE + 0.1
    core, other = e.check_timings(t, 0, base)
    assert core == []
    assert len(other) == 1
    assert other[0].startswith("to_menu")


def test_check_timings_reports_each_core_interval_that_is_off():
    t = {**PROFILE, "dialog1": 3.5, "gap": 1.0}
    core, _ = e.check_timings(t, 0, PROFILE)
    assert [c.split()[0] for c in core] == ["dialog1", "gap"]


def test_check_timings_extra_dialog_bounds():
    t = {**PROFILE, "extra_gap1": e.EXTRA_GAP_MAX + 0.1, "extra1": 1.0}
    _, other = e.check_timings(t, 1, PROFILE)
    assert any(o.startswith("extra dialog 1") for o in other)


def test_result_summary_names_the_verdict_and_the_sparkle_time():
    r = judge(HAIL, sparkle_at=window(HAIL), sparkle=1.1)
    assert r.summary().startswith("FLEE |")
    assert "max sparkle 1.10 at " in r.summary()
    r = judge(CLEAR, delay_dialog2=1.9)
    assert r.summary().startswith("STOP: ")


# ----------------------------------------------------------------------------- frame by frame
class InlinePool(cf.Executor):
    """Runs jobs immediately, in the calling thread."""

    def submit(self, fn, /, *args, **kwargs):
        f = cf.Future()
        f.set_result(fn(*args, **kwargs))
        return f


@pytest.fixture
def screen(monkeypatch):
    """Fake detectors: `screen.menu` / `screen.dialog` say what the next frame shows."""
    state = type("Screen", (), {"menu": False, "dialog": False})()
    monkeypatch.setattr(e.d, "battle_menu_cursor", lambda *_: state.menu)
    monkeypatch.setattr(e.d, "battle_dialog", lambda *_: state.dialog)
    monkeypatch.setattr(e.shiny, "sparkles", lambda *_: FakeSparkles(0.1))
    return state


def test_battle_menu_must_hold_before_it_counts(screen):
    enc = e.Encounter(0.0, InlinePool(), PROFILE)
    screen.menu = True
    assert not enc.feed(10.0, None, full_bgr="img")
    assert not enc.feed(10.0 + e.MENU_CONFIRM / 2, None, full_bgr="img")
    assert enc.feed(10.0 + e.MENU_CONFIRM, None, full_bgr="img")
    assert enc.done
    assert enc.menu_t == 10.0  # the menu counts from when it first appeared


def test_a_flickering_menu_restarts_the_confirmation(screen):
    enc = e.Encounter(0.0, InlinePool(), PROFILE)
    screen.menu = True
    enc.feed(10.0, None)
    screen.menu = False
    enc.feed(10.1, None)
    screen.menu = True
    assert not enc.feed(10.1 + e.MENU_CONFIRM / 2, None)
    assert enc.menu_since == pytest.approx(10.1 + e.MENU_CONFIRM / 2)


@pytest.mark.usefixtures("screen")
def test_timing_out_without_a_menu_stops_the_hunt():
    enc = e.Encounter(100.0, InlinePool(), PROFILE)
    assert not enc.feed(100.5, None, full_bgr="img")
    assert enc.feed(100.0 + e.TIMEOUT + 0.1, None, full_bgr="img")
    assert enc.timed_out
    assert enc.feed(200.0, None)  # finished: later frames change nothing
    n = enc.n
    r = enc.result()
    assert not r.flee
    assert "no battle menu" in r.reasons
    assert r.frames == n == 1


@pytest.mark.usefixtures("screen")
def test_a_hole_in_the_capture_is_reported():
    enc = e.Encounter(100.0, InlinePool(), PROFILE)
    enc.feed(100.0 + 1 / 60, None, full_bgr="img")
    enc.feed(100.0 + 1 / 60 + 0.5, None, full_bgr="img")
    r = enc.result()
    assert any(x.startswith("capture stalled 0.50s") for x in r.reasons), r.reasons
    assert r.max_gap == pytest.approx(0.5)


def test_too_few_sparkle_frames_is_reported(screen):
    enc = e.Encounter(0.0, InlinePool(), PROFILE)
    for i in range(1, 11):
        screen.menu = i >= 9
        enc.feed(i * 0.1, None, full_bgr="img")  # 10 frames over a second, not 60
    r = enc.result()
    assert any(x.startswith("only ") and "sparkle frames" in x for x in r.reasons)


def test_sparkle_job_decodes_a_jpeg():
    ok, jpg = cv2.imencode(".jpg", np.zeros((108, 192, 3), np.uint8))
    assert ok
    t, sparkles = e._sparkle_job(1.5, jpg.tobytes())
    assert t == 1.5
    assert sparkles.alpha == 0.0


def test_sparkle_job_rejects_garbage():
    with pytest.raises(ValueError, match="JPEG"):
        e._sparkle_job(0.0, b"not a jpeg")


def test_own_thread_pool_is_created_lazily_and_released(screen):
    enc = e.Encounter(0.0)
    assert enc.pool is None
    enc.feed(0.1, None, full_bgr="img")
    pool = enc.pool
    assert pool is not None
    screen.menu = True
    enc.feed(0.2, None)
    assert enc.feed(0.2 + 2 * e.MENU_CONFIRM, None)
    enc.result()
    with pytest.raises(RuntimeError, match="shutdown"):
        pool.submit(print)


def test_a_given_pool_is_left_alone(screen):
    pool = InlinePool()
    enc = e.Encounter(0.0, pool)
    screen.menu = True
    enc.feed(0.1, None)
    enc.feed(0.1 + e.MENU_CONFIRM, None)
    enc.result()
    enc.close()
    assert pool.submit(int).result() == 0
    assert enc.pool is pool
