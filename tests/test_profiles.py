"""Hunt profiles: storage, ids, legacy takeover and calibration bookkeeping."""

import json
import logging
import threading

import pytest

from sojhunter import i18n
from sojhunter.hunt import profiles
from sojhunter.hunt.profiles import Calibration, Profile

TIMINGS = {
    "to_dialog1": 1.5,
    "dialog1": 2.22,
    "gap": 0.42,
    "dialog2": 2.48,
    "to_menu": 1.18,
}
# The shape of a profile file written by the live app (data/profiles/cobalion-tornadus.json).
LIVE_FILE = {
    "id": "cobalion-tornadus",
    "name": "Cobalion - Tornadus",
    "target": "Cobalion",
    "timings": TIMINGS,
    "calibrated": "2026-11-29T22:10:03",
    "encounters": 1317,
    "sessions": [
        {
            "end": "2026-11-30T01:02:03",
            "encounters": 212,
            "stop": "error",
            "reason": "The capture card has sent no video for 1 s.",
        }
    ],
}


@pytest.fixture(autouse=True)
def _store(monkeypatch, tmp_path):
    """Profiles and the legacy counter in a temporary folder, never in data/."""
    monkeypatch.setattr(profiles, "DIR", tmp_path / "profiles")
    monkeypatch.setattr(profiles, "LEGACY_STATS", tmp_path / "stats.json")
    return tmp_path


def write(name, content):
    profiles.DIR.mkdir(parents=True, exist_ok=True)
    (profiles.DIR / name).write_text(
        content if isinstance(content, str) else json.dumps(content), encoding="utf-8"
    )


# ----------------------------------------------------------------------------- ids and slugs
@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Cobalion - Tornadus", "cobalion-tornadus"),
        ("Cobalion \N{EN DASH} Tornadus", "cobalion-tornadus"),
        ("  Pokémon  Espada!! ", "pokemon-espada"),
        ("***", "profile"),
        ("", "profile"),
        ("a" * 3 + "_B9", "aaa-b9"),
    ],
)
def test_slugify(name, slug):
    assert profiles.slugify(name) == slug


@pytest.mark.parametrize(
    "bad", ["", "..", "../x", "a/b", "a\\b", "A", "a b", "a.json", "café", "a\nb"]
)
def test_invalid_ids_never_become_paths(bad):
    with pytest.raises(ValueError, match="profile id"):
        profiles.profile_path(bad)
    with pytest.raises(ValueError, match="profile id"):
        Profile.load(bad)
    with pytest.raises(ValueError, match="profile id"):
        Profile(id=bad, name="x").save()
    assert not profiles.DIR.exists() or not list(profiles.DIR.iterdir())


def test_valid_ids_are_paths_inside_the_folder():
    assert profiles.profile_path("cobalion-2") == profiles.DIR / "cobalion-2.json"
    assert Profile(id="abc-9", name="x").path.parent == profiles.DIR


def test_the_current_chooser_ignores_an_invalid_id(caplog):
    first = profiles.create("First")
    with caplog.at_level(logging.WARNING, logger=profiles.log.name):
        assert profiles.current("../first").id == first.id
    assert "not available" in caplog.text


def test_same_names_get_numbered_ids():
    ids = [profiles.create("Cobalion - Tornadus").id for _ in range(3)]
    assert ids == ["cobalion-tornadus", "cobalion-tornadus-2", "cobalion-tornadus-3"]


def test_a_name_that_slugs_like_a_numbered_one_does_not_overwrite():
    a = profiles.create("Zeta")
    b = profiles.create("Zeta")
    c = profiles.create("Zeta 2")  # slug zeta-2 is taken by the second Zeta
    assert (a.id, b.id, c.id) == ("zeta", "zeta-2", "zeta-2-2")
    assert profiles.Profile.load("zeta-2").name == "Zeta"


def test_an_empty_name_gets_the_default_one():
    i18n.set_language("en")
    prof = profiles.create("   ", " Cobalion ")
    assert prof.name == i18n.t("profile.default_name")
    assert prof.target == "Cobalion"


# ----------------------------------------------------------------------------- storage
def test_round_trip():
    a = profiles.create("Cobalion - Tornadus", "Cobalion")
    b = profiles.create("Cobalion - Tornadus", "Cobalion")
    assert a.unused
    assert (a.id, b.id) == ("cobalion-tornadus", "cobalion-tornadus-2")
    a.encounters, a.timings = 12, dict(TIMINGS)
    a.save()
    assert not a.unused
    again = Profile.load(a.id)
    assert again.encounters == 12
    assert again.timings == TIMINGS
    assert again.target == "Cobalion"
    assert profiles.current(None).id == a.id
    assert profiles.current("missing").id == a.id
    assert [p.id for p in profiles.all_profiles()] == [a.id, b.id]


def test_a_live_profile_file_loads_and_is_written_back_unchanged():
    write("cobalion-tornadus.json", LIVE_FILE)
    prof = Profile.load("cobalion-tornadus")
    assert prof.name == LIVE_FILE["name"]
    assert prof.timings == TIMINGS
    assert prof.calibrated == LIVE_FILE["calibrated"]
    assert prof.encounters == 1317
    assert prof.sessions == LIVE_FILE["sessions"]
    prof.save()
    on_disk = json.loads((profiles.DIR / "cobalion-tornadus.json").read_text("utf-8"))
    assert on_disk == LIVE_FILE


def test_a_calibration_without_menu_time_keeps_its_null():
    prof = Profile(id="hail", name="Hail", timings={**TIMINGS, "to_menu": None})
    prof.save()
    assert Profile.load("hail").timings["to_menu"] is None


def test_load_ignores_unknown_keys():
    write("old.json", {"id": "old", "name": "Old", "from_the_future": [1, 2], "x": 0})
    prof = Profile.load("old")
    assert (prof.id, prof.name, prof.encounters) == ("old", "Old", 0)
    assert not hasattr(prof, "from_the_future")


def test_load_requires_an_id_and_a_name():
    write("half.json", {"id": "half"})
    with pytest.raises(TypeError):
        Profile.load("half")


def test_summary_is_what_the_ui_lists():
    prof = Profile(id="p", name="P", target="T", encounters=3, timings=dict(TIMINGS))
    assert prof.summary() == {
        "id": "p",
        "name": "P",
        "target": "T",
        "encounters": 3,
        "calibrated": True,
        "calibrated_at": None,
    }
    assert not Profile(id="q", name="Q").summary()["calibrated"]


def test_corrupt_profiles_are_skipped_with_a_warning(caplog):
    profiles.create("Good")
    write("broken.json", "{not json")
    write("list.json", "[1, 2]")
    write("noname.json", {"id": "noname"})
    write("Bad Id.json", {"id": "x", "name": "x"})
    with caplog.at_level(logging.WARNING, logger=profiles.log.name):
        found = profiles.all_profiles()
    assert [p.id for p in found] == ["good"]
    for name in ("broken.json", "list.json", "noname.json", "Bad Id.json"):
        assert name in caplog.text, name
    assert all(r.levelno == logging.WARNING for r in caplog.records)


def test_a_corrupt_chosen_profile_falls_back_to_the_first_good_one(caplog):
    good = profiles.create("Good")
    write("zzz.json", "{broken")
    with caplog.at_level(logging.WARNING, logger=profiles.log.name):
        assert profiles.current("zzz").id == good.id
    assert "zzz" in caplog.text


def test_save_is_atomic_and_leaves_no_temp_files(monkeypatch):
    prof = profiles.create("Keep")
    prof.encounters = 5
    prof.save()

    def explode(*_args, **_kwargs):
        raise RuntimeError("disk")

    monkeypatch.setattr(profiles.json, "dumps", explode)
    prof.encounters = 99
    with pytest.raises(RuntimeError, match="disk"):
        prof.save()
    assert Profile.load("keep").encounters == 5
    assert [p.name for p in profiles.DIR.iterdir()] == ["keep.json"]


def test_concurrent_saves_never_corrupt_or_collide():
    prof = profiles.create("Busy")
    errors = []

    def hammer(n):
        try:
            for i in range(25):
                prof.encounters = n * 1000 + i
                prof.sessions.append(
                    {"end": "t", "encounters": i, "stop": "user", "reason": "r"}
                )
                prof.save()
                Profile.load("busy")  # a reader never sees a torn file
        except Exception as e:  # noqa: BLE001 - collected to fail the test from the main thread
            errors.append(e)

    threads = [threading.Thread(target=hammer, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert [p.name for p in profiles.DIR.iterdir()] == ["busy.json"]
    assert Profile.load("busy").encounters >= 0


# ----------------------------------------------------------------------------- choosing one
def test_current_creates_the_first_profile():
    prof = profiles.current(None)
    assert prof.encounters == 0
    assert prof.unused
    assert [p.id for p in profiles.all_profiles()] == [prof.id]


def test_current_takes_over_the_legacy_counter():
    sessions = [{"end": "2026-01-01T00:00:00", "encounters": 40, "stop": "user"}]
    profiles.LEGACY_STATS.write_text(
        json.dumps({"encounters": 321, "sessions": sessions}), encoding="utf-8"
    )
    prof = profiles.current(None)
    assert prof.encounters == 321
    assert prof.sessions == sessions
    assert Profile.load(prof.id).encounters == 321  # and it was saved


def test_a_broken_legacy_counter_gives_a_fresh_profile(caplog):
    profiles.LEGACY_STATS.write_text("{oops", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=profiles.log.name):
        prof = profiles.current(None)
    assert prof.encounters == 0
    assert "stats.json" in caplog.text


@pytest.mark.parametrize("content", ["[1, 2, 3]", '{"encounters": "many"}'])
def test_a_legacy_counter_of_the_wrong_shape_is_ignored(content):
    profiles.LEGACY_STATS.write_text(content, encoding="utf-8")
    assert profiles.current(None).encounters == 0


def test_the_legacy_counter_is_only_used_for_the_very_first_profile():
    profiles.create("Existing")
    profiles.LEGACY_STATS.write_text('{"encounters": 999}', encoding="utf-8")
    assert profiles.current(None).encounters == 0
    assert len(profiles.all_profiles()) == 1


# ----------------------------------------------------------------------------- calibration
def sample(**changes):
    return {**TIMINGS, **changes}


def test_calibration_needs_enough_samples():
    cal = Calibration(needed=2)
    cal.add(sample())
    assert not cal.done
    cal.add(sample())
    assert cal.done


def test_calibration_does_not_judge_the_first_samples_against_each_other():
    cal = Calibration()
    assert cal.add(sample()) is None
    assert cal.add(sample(dialog2=9.0)) is None  # only two samples: nothing to compare


def test_calibration_names_the_unsteady_interval():
    i18n.set_language("en")
    cal = Calibration()
    for _ in range(3):
        assert cal.add(sample()) is None
    problem = cal.add(sample(gap=1.5))
    assert problem == i18n.t(
        "profile.calibration_unsteady", timing="gap", value="1.50", median="0.42"
    )


def test_calibration_keeps_a_copy_of_each_sample():
    cal = Calibration()
    t = sample()
    cal.add(t)
    t["gap"] = 99
    assert cal.samples[0]["gap"] == TIMINGS["gap"]


def test_calibration_baseline_ignores_weather_for_the_menu_time():
    cal = Calibration(needed=3)
    cal.add(sample(to_menu=1.0))
    cal.add(sample(to_menu=1.2))
    cal.add(sample(to_menu=0.2, extra1=0.6, extra_gap1=0.7))  # hail: not counted
    base = cal.baseline()
    assert base["to_menu"] == pytest.approx(1.1)
    assert set(base) == {*TIMINGS}


def test_finishing_a_calibration_stores_and_saves_it():
    prof = profiles.create("Fresh")
    cal = Calibration(needed=1)
    cal.add(sample())
    cal.finish(prof)
    again = Profile.load(prof.id)
    assert again.timings == TIMINGS
    assert again.calibrated
    assert again.calibrated.startswith("20")
