"""
Encounter judge verdicts from synthetic timelines (dialog on/off per frame + sparkle scores).

    python tests/test_encounter.py
"""

import concurrent.futures as cf
import pathlib
import sys
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from sojhunter.hunt import encounter as e  # noqa: E402

FPS = 60


@dataclass
class FakeSparkles:
    alpha: float
    alpha_star: float = 0.0

    @property
    def alpha_square(self):
        return self.alpha


def judge(base, sparkle_at=None, sparkle=0.3, delay_dialog2=0.0):
    """Encounter whose dialogs follow base (BASELINE or HAIL); one frame gets the given sparkle."""
    t0 = 100.0
    segs, t = [], t0 + base["to_dialog1"]
    segs.append((t, t + base["dialog1"]))
    t += base["dialog1"] + base["gap"] + delay_dialog2
    segs.append((t, t + base["dialog2"]))
    t += base["dialog2"]
    if "weather" in base:
        t += base["weather_gap"]
        segs.append((t, t + base["weather"]))
        t += base["weather"]
    menu = t + base["to_menu"]

    enc = e.Encounter(t0)
    n = int((menu - t0) * FPS) + 1
    for i in range(n):
        ft = t0 + i / FPS
        enc.samples.append((ft, any(a <= ft < b for a, b in segs)))
        alpha = sparkle if sparkle_at is not None and abs(ft - (t0 + sparkle_at)) < 0.5 / FPS else 0.3
        f = cf.Future()
        f.set_result((ft, FakeSparkles(alpha)))
        enc.jobs.append(f)
    enc.menu_t = menu
    enc.last_t = menu
    enc.n = n
    return enc.result()


# Inside the wild-animation window: after dialog 1, before dialog 2.
def window(base):
    return base["to_dialog1"] + base["dialog1"] + base["gap"] / 2


def test_normal_flees():
    r = judge(e.BASELINE)
    assert r.flee, r.reasons


def test_hail_flees():
    r = judge(e.HAIL)
    assert r.flee, r.reasons


def test_clear_weather_sparkle_stops():
    r = judge(e.BASELINE, window(e.BASELINE), 1.1)
    assert not r.flee and any("sparkles" in x for x in r.reasons), r.reasons


def test_hail_flake_sparkle_flees():
    # 2026-11-30 00:55, encounter 210: hail flakes scored 1.10 on a normal Cobalion.
    r = judge(e.HAIL, window(e.HAIL), 1.1)
    assert r.flee, r.reasons
    assert abs(r.sparkle_at - window(e.HAIL)) < 0.02 and "at " in r.summary()


def test_hail_strong_sparkle_stops():
    r = judge(e.HAIL, window(e.HAIL), 2.5)
    assert not r.flee, r.reasons


def test_hail_shiny_delay_stops():
    # A shiny's animation pushes dialog 2 back ~2.3 s, sparkles or not.
    r = judge(e.HAIL, delay_dialog2=1.9)
    assert not r.flee, r.reasons


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as err:
                fails += 1
                print("FAIL", name, err)
    sys.exit(1 if fails else 0)
