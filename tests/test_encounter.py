"""
Encounter judge verdicts from synthetic timelines (dialog on/off per frame + sparkle scores),
and profile calibration.

    python -m pytest tests -q        or        python tests/test_encounter.py
"""

import concurrent.futures as cf
import pathlib
import sys
import tempfile
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from sojhunter.hunt import encounter as e  # noqa: E402
from sojhunter.hunt import profiles  # noqa: E402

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
    assert r.flee and r.extra_dialogs == 1, r.reasons


def test_other_weather_flees():
    # Rain, snow, fog, an ability: any message after dialog 2 within loose bounds.
    for extras in ([(1.2, 1.0)], [(0.4, 2.5)], [(0.75, 0.61), (0.3, 1.8)]):
        r = judge(CLEAR, extras=extras, to_menu=0.9)
        assert r.flee, (extras, r.reasons)


def test_too_many_extra_dialogs_stop():
    r = judge(CLEAR, extras=[(0.5, 1.0)] * 3)
    assert not r.flee and any("dialogs" in x for x in r.reasons), r.reasons


def test_long_extra_dialog_stops():
    r = judge(CLEAR, extras=[(0.5, 5.0)])
    assert not r.flee and any("extra dialog" in x for x in r.reasons), r.reasons


def test_clear_weather_sparkle_stops():
    r = judge(CLEAR, sparkle_at=window(CLEAR), sparkle=1.1)
    assert not r.flee and any("sparkles" in x for x in r.reasons), r.reasons


def test_hail_flake_sparkle_flees():
    # 2026-11-30 00:55, encounter 210: hail flakes scored 1.10 on a normal Cobalion.
    r = judge(HAIL, sparkle_at=window(HAIL), sparkle=1.1)
    assert r.flee, r.reasons
    assert abs(r.sparkle_at - window(HAIL)) < 0.02 and "at " in r.summary()


def test_hail_strong_sparkle_stops():
    r = judge(HAIL, sparkle_at=window(HAIL), sparkle=2.5)
    assert not r.flee, r.reasons


def test_shiny_delay_stops():
    # A shiny's animation pushes dialog 2 back ~2.3 s, sparkles or not, weather or not.
    for tl in (CLEAR, HAIL):
        r = judge(tl, delay_dialog2=1.9)
        assert not r.flee and not r.recalibrate, r.reasons


def test_other_lead_pokemon_asks_to_recalibrate():
    # "Go! <lead>!" takes longer with another lead: stop, and say why it may be.
    r = judge(CLEAR, dialog2=3.1)
    assert not r.flee and r.recalibrate, r.reasons


# ----------------------------------------------------------------------------- uncalibrated profile
def test_uncalibrated_normal_flees():
    r = judge(CLEAR, baseline=None)
    assert r.flee, r.reasons


def test_uncalibrated_shiny_delay_stops():
    r = judge(CLEAR, baseline=None, delay_dialog2=1.9)
    assert not r.flee and any(x.startswith("gap ") for x in r.reasons), r.reasons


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
    assert abs(base["dialog1"] - 2.23) < 0.02 and abs(base["to_menu"] - 1.18) < 0.02, (
        base
    )
    # And the result judges like the hand-measured profile.
    assert judge(CLEAR, baseline=base).flee and judge(HAIL, baseline=base).flee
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
    assert judge(CLEAR, baseline=base).flee and judge(HAIL, baseline=base).flee


def test_profiles_round_trip():
    old = profiles.DIR
    with tempfile.TemporaryDirectory() as tmp:
        profiles.DIR = pathlib.Path(tmp)
        try:
            a = profiles.create("Cobalion – Tornadus", "Cobalion")
            b = profiles.create("Cobalion – Tornadus", "Cobalion")
            assert a.unused
            assert (a.id, b.id) == ("cobalion-tornadus", "cobalion-tornadus-2")
            a.encounters, a.timings = 12, dict(PROFILE)
            a.save()
            assert not a.unused
            again = profiles.Profile.load(a.id)
            assert (
                again.encounters == 12
                and again.timings == PROFILE
                and again.target == "Cobalion"
            )
            assert (
                profiles.current(None).id == a.id
                and profiles.current("missing").id == a.id
            )
            assert [p.id for p in profiles.all_profiles()] == [a.id, b.id]
        finally:
            profiles.DIR = old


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
