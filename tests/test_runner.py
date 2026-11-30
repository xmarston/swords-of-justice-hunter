"""Hunter.run against a fake capture card, a fake controller and a fake sparkle pool.

Nothing here opens a serial port or a capture device. Frames are scripted: the "JPEG" of
each frame is already the screen State, and `runner.classify` / `runner._decode_small` are
replaced by identity functions.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from sojhunter import i18n
from sojhunter.device import controller as c
from sojhunter.hunt import brain as b
from sojhunter.hunt import profiles, runner
from sojhunter.hunt.profiles import Calibration, Profile
from sojhunter.vision.detectors import State

if TYPE_CHECKING:
    from pathlib import Path

T0 = 1e9  # frame times far in the future: _drain_older never drops them
CALIBRATED = {
    "to_dialog1": 1.5,
    "dialog1": 2.2,
    "gap": 0.4,
    "dialog2": 2.5,
    "to_menu": 1.2,
}


def frame(i: int, name: str = "overworld", detail: str | None = None) -> tuple:
    return (i, T0 + i / 60, State(name, detail))


class FakeQueue:
    """Serves scripted batches: get() starts a batch, get_nowait() returns the rest of it."""

    def __init__(self, batches: list[list[tuple]]) -> None:
        self.batches = [list(x) for x in batches]
        self.current: list[tuple] = []

    def get(self, *_args: Any, **_kwargs: Any) -> tuple:
        if not self.current:
            if not self.batches:
                raise queue.Empty
            self.current = self.batches.pop(0)
        return self.current.pop(0)

    def get_nowait(self) -> tuple:
        if not self.current:
            raise queue.Empty
        return self.current.pop(0)

    def put(self, item: tuple) -> None:
        self.current.append(item)


class FakeCapture:
    def __init__(self, batches: list[list[tuple]]) -> None:
        self.q = FakeQueue(batches)
        self.alive = True
        self.snapshot: bytes | None = b"snapshot"
        self.subscribe_error: Exception | None = None
        self.save_clip_error: Exception | None = None
        self.clip_ok = True
        self.unsubscribed: list[Any] = []
        self.saved: list[Any] = []

    def subscribe(self) -> FakeQueue:
        if self.subscribe_error:
            raise self.subscribe_error
        return self.q

    def unsubscribe(self, q: Any) -> None:
        self.unsubscribed.append(q)

    def latest_jpeg(self) -> tuple[int, float, bytes | None]:
        return 1, 0.0, self.snapshot

    def save_clip(self, path: Any, _seconds: float = 20.0) -> bool:
        if self.save_clip_error:
            raise self.save_clip_error
        self.saved.append(path)
        return self.clip_ok

    def frames_since(self, _t0: float) -> bytes:
        return b"frames"


class FakePad:
    def __init__(self, port: str, cfg: dict[str, Any]) -> None:
        self.port = port
        self.cfg = cfg
        self.info = {"fw": "fake"}
        self.dev = SimpleNamespace(fatal=cfg.get("fatal"))
        self.calls: list[tuple] = []
        self.closed = 0

    def connect(self) -> FakePad:
        return self

    def press(self, buttons: int, hold_ms: int = 80, release_ms: int = 80) -> None:
        self.calls.append(("press", buttons, hold_ms, release_ms))

    def dpad(self, direction: int, hold_ms: int = 80, release_ms: int = 80) -> None:
        self.calls.append(("dpad", direction, hold_ms, release_ms))

    def wait(self, timeout: float = 10.0) -> None:
        self.calls.append(("wait", timeout))

    def close(self) -> None:
        self.closed += 1
        if self.cfg.get("close_error"):
            raise RuntimeError("close failed")


class FakePool:
    def __init__(self) -> None:
        self.shutdowns: list[dict[str, Any]] = []

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.shutdowns.append({"wait": wait, "cancel_futures": cancel_futures})


class ScriptBrain:
    """Stands in for Brain: one scripted list of actions per observe() call."""

    def __init__(self, script: list[list[Any]], results: list[list[Any]] | None = None):
        self.phase = b.Phase.LEAVING  # so that every frame of a batch is looked at
        self.script = list(script)
        self.results = list(results or [])
        self.observed: list[tuple] = []
        self.judged: list[tuple] = []
        self.pressed: list[float] = []

    def observe(self, t: float, state: State) -> list[Any]:
        self.observed.append((t, state))
        return self.script.pop(0) if self.script else []

    def after_press(self, t_done: float) -> None:
        self.pressed.append(t_done)

    def encounter_result(self, res: Any, t: float, state: State) -> list[Any]:
        self.judged.append((res, t, state))
        return self.results.pop(0) if self.results else []


class FakeEncounter:
    """Finishes on its `frames_needed`-th frame."""

    frames_needed = 2
    created: ClassVar[list[FakeEncounter]] = []

    def __init__(self, t0: float, pool: Any = None, baseline: Any = None) -> None:
        self.t0, self.pool, self.baseline = t0, pool, baseline
        self.fed: list[float] = []
        self.res = SimpleNamespace(
            flee=True,
            reasons=[],
            timings=dict(CALIBRATED),
            max_sparkle=0.1,
            summary=lambda: "FLEE",
        )
        FakeEncounter.created.append(self)

    def feed(self, t: float, *_args: Any, **_kwargs: Any) -> bool:
        self.fed.append(t)
        return len(self.fed) >= self.frames_needed

    def result(self) -> Any:
        return self.res


@dataclass
class Rig:
    cap: FakeCapture
    pool: FakePool
    pads: list[FakePad]
    pad_cfg: dict[str, Any]
    events: list[tuple[str, dict]] = field(default_factory=list)
    resets: list[str] = field(default_factory=list)
    reset_error: Exception | None = None
    hunter: runner.Hunter | None = None
    stop: threading.Event = field(default_factory=threading.Event)

    def kinds(self) -> list[str]:
        return [k for k, _ in self.events]

    def stops(self) -> list[dict]:
        return [d for k, d in self.events if k == "stop"]

    def run(self) -> None:
        assert self.hunter is not None
        self.hunter.run(self.stop, self.cap)


@pytest.fixture
def make(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setattr(profiles, "DIR", tmp_path / "profiles")
    monkeypatch.setattr(runner, "CLIPS", tmp_path / "clips")
    monkeypatch.setattr(runner, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(runner, "FRAME_TIMEOUT_S", 0.01, raising=False)
    monkeypatch.setattr(runner, "_decode_small", lambda jpg: jpg)
    monkeypatch.setattr(runner, "classify", lambda small: small)
    FakeEncounter.created = []

    def factory(
        batches: list[list[tuple]] | None = None,
        *,
        timings: dict | None = CALIBRATED,
        **kwargs: Any,
    ) -> Rig:
        pool = FakePool()
        pads: list[FakePad] = []
        pad_cfg: dict[str, Any] = {}
        rig = Rig(FakeCapture(batches or []), pool, pads, pad_cfg)

        def new_pad(port: str) -> FakePad:
            pads.append(FakePad(port, pad_cfg))
            return pads[-1]

        def fake_reset(port: str) -> None:
            rig.resets.append(port)
            if rig.reset_error:
                raise rig.reset_error

        monkeypatch.setattr(c, "Controller", new_pad)
        monkeypatch.setattr(c, "hard_reset", fake_reset)
        monkeypatch.setattr(runner, "_sparkle_pool", lambda: pool)
        prof = Profile(id="test", name="Test", timings=timings)
        prof.save()
        rig.hunter = runner.Hunter(
            "COM-FAKE", prof, on_event=lambda k, d: rig.events.append((k, d)), **kwargs
        )
        return rig

    return factory


def reason(key: str, **kw: object) -> str:
    return i18n.t(key, **kw)


# ----------------------------------------------------------------------------- ending a hunt
def test_user_stop_before_any_frame(make: Any) -> None:
    rig = make()
    rig.stop.set()
    rig.run()
    assert rig.kinds() == ["stop"]
    s = rig.stops()[0]
    assert s["kind"] == "user"
    assert s["reason"] == reason("stop.by_user")
    assert s["clip"] is None
    assert s["snapshot"] == b"snapshot"
    assert s["recalibrate"] is False
    assert rig.cap.saved == []  # a user stop saves no clip


def test_teardown_releases_everything_and_records_the_session(make: Any) -> None:
    rig = make()
    rig.stop.set()
    rig.run()
    assert rig.pads[0].closed >= 1
    assert rig.cap.unsubscribed == [rig.cap.q]
    assert rig.pool.shutdowns == [{"wait": False, "cancel_futures": True}]
    saved = json.loads(profiles.profile_path("test").read_text(encoding="utf-8"))
    assert [s["stop"] for s in saved["sessions"]] == ["user"]
    assert saved["sessions"][0]["encounters"] == 0
    assert saved["sessions"][0]["reason"] == reason("stop.by_user")


def test_capture_closed_is_an_error_with_a_clip(make: Any, tmp_path: Path) -> None:
    rig = make()
    rig.cap.alive = False
    rig.run()
    s = rig.stops()[0]
    assert s["kind"] == "error"
    assert s["reason"] == reason("stop.capture_closed")
    assert len(rig.cap.saved) == 1
    assert rig.cap.saved[0].parent == tmp_path / "clips"
    assert rig.cap.saved[0].name.endswith("-error.mp4")
    assert s["clip"] == str(rig.cap.saved[0])


def test_failed_clip_is_reported_as_none(make: Any) -> None:
    rig = make()
    rig.cap.alive = False
    rig.cap.clip_ok = False
    rig.run()
    assert rig.stops()[0]["clip"] is None


def test_no_clip_when_disabled(make: Any) -> None:
    rig = make(save_clip=False)
    rig.cap.alive = False
    rig.run()
    assert rig.cap.saved == []
    assert rig.stops()[0]["clip"] is None


def test_no_frames_is_an_error(make: Any) -> None:
    rig = make()
    rig.run()
    s = rig.stops()[0]
    assert s["kind"] == "error"
    assert s["reason"] == reason("stop.no_frames")
    assert rig.kinds() == ["stop"]  # stopped before the first status


def test_esp32_fatal_is_an_error(make: Any) -> None:
    rig = make()
    rig.pad_cfg["fatal"] = "boom"
    rig.run()
    s = rig.stops()[0]
    assert s["kind"] == "error"
    assert s["reason"] == reason("stop.esp32_error", error="boom")


# ----------------------------------------------------------------------------- the loop
def test_stable_overworld_presses_x_then_waits(make: Any) -> None:
    rig = make([[frame(i)] for i in range(24)])
    rig.run()
    pad = rig.pads[0]
    assert pad.calls == [("press", c.X, 80, 120), ("wait", 10.0)]
    assert rig.hunter is not None
    statuses = [d for k, d in rig.events if k == "status"]
    assert len(statuses) == 24
    # The press is logged in the status of its own iteration (frame 15: 0.25 s debounce).
    assert statuses[0]["phase"] == "start"
    assert statuses[15]["phase"] == "open_menu"
    assert statuses[0]["encounters"] == 0
    assert statuses[0]["calibration"] is None
    assert rig.hunter.latest_jpg == frame(23)[2]
    assert rig.stops()[0]["reason"] == reason("stop.no_frames")


def test_status_reports_calibration_progress(make: Any) -> None:
    rig = make([[frame(0)]], timings=None)
    rig.run()
    status = next(d for k, d in rig.events if k == "status")
    assert status["calibration"] == [0, profiles.CALIBRATION_ENCOUNTERS]
    assert status["state"] == "overworld"


def test_dpad_and_button_presses() -> None:
    pad = FakePad("x", {})
    runner.Hunter._press(pad, "UP")
    runner.Hunter._press(pad, "A")
    assert pad.calls == [
        ("dpad", c.UP, 80, 120),
        ("wait", 10.0),
        ("press", c.A, 80, 120),
        ("wait", 10.0),
    ]


def test_counted_saves_the_counter_and_keeps_going(make: Any) -> None:
    rig = make([[frame(0), frame(1)]])
    assert rig.hunter is not None
    rig.hunter.brain = ScriptBrain([[b.Counted()], []])
    rig.run()
    assert rig.hunter.profile.encounters == 1
    saved = json.loads(profiles.profile_path("test").read_text(encoding="utf-8"))
    assert saved["encounters"] == 1
    assert rig.stops()[0]["reason"] == reason("stop.no_frames")


def test_max_encounters_ends_the_hunt_as_done(make: Any) -> None:
    rig = make([[frame(0)]], max_encounters=2)
    assert rig.hunter is not None
    rig.hunter.brain = ScriptBrain([[b.Counted()]])
    rig.hunter.session = 2
    rig.run()
    s = rig.stops()[0]
    assert s["kind"] == "user"
    assert s["reason"] == reason("stop.done", n=2)
    assert rig.hunter.profile.encounters == 1


def test_press_action_drains_older_frames(make: Any) -> None:
    old = (1, 1.0, State("overworld"))  # stamped long before the press finished
    rig = make([[frame(0), old], [frame(2)]])
    assert rig.hunter is not None
    brain = ScriptBrain([[b.Press("A")]])
    rig.hunter.brain = brain
    rig.run()
    assert rig.pads[0].calls[:2] == [("press", c.A, 80, 120), ("wait", 10.0)]
    assert len(brain.pressed) == 1
    assert [t for t, _ in brain.observed] == [frame(0)[1], frame(2)[1]]


@pytest.mark.parametrize("kind", ["shiny", "check", "error"])
def test_stop_action_ends_the_hunt(make: Any, kind: str) -> None:
    rig = make([[frame(0)]], switch_capture=False)
    assert rig.hunter is not None
    stop = b.Stop(kind, "because", recalibrate=True)
    rig.hunter.brain = ScriptBrain([[stop]])
    rig.run()
    assert rig.kinds().count("stop") == 1
    s = rig.stops()[0]
    assert (s["kind"], s["reason"], s["recalibrate"]) == (kind, "because", True)
    assert rig.hunter.profile.sessions[-1]["stop"] == kind
    assert len(rig.cap.saved) == 1  # all three keep the last seconds of video


def test_shiny_holds_capture_before_releasing_the_controller(make: Any) -> None:
    rig = make([[frame(0)]])
    assert rig.hunter is not None
    rig.hunter.brain = ScriptBrain([[b.Stop("shiny", "sparkles")]])
    rig.run()
    assert rig.pads[0].calls == [
        ("press", c.CAPTURE, 1500, 100),
        ("wait", 5),
    ]


def test_capture_hold_failure_does_not_block_teardown(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make([[frame(0)]])
    assert rig.hunter is not None
    rig.hunter.brain = ScriptBrain([[b.Stop("check", "odd")]])

    def failing(_self: FakePad, *_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("serial gone")

    monkeypatch.setattr(FakePad, "press", failing)
    rig.run()
    assert rig.kinds().count("stop") == 1
    assert rig.pads[0].closed >= 1


def test_encounter_is_judged_and_the_brain_told(make: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(runner, "Encounter", FakeEncounter)
    rig = make([[frame(0), frame(1), frame(2)]])
    assert rig.hunter is not None
    brain = ScriptBrain([[b.StartEncounter(T0)]], results=[[b.Counted()]])
    rig.hunter.brain = brain
    rig.run()
    enc = FakeEncounter.created[0]
    assert enc.t0 == T0
    assert enc.pool is rig.pool
    assert enc.baseline == CALIBRATED
    assert enc.fed == [frame(1)[1], frame(2)[1]]
    ev = next(d for k, d in rig.events if k == "encounter")
    assert ev["n"] == 1
    assert ev["result"] is enc.res
    assert ev["clip"] is None
    res, t, state = brain.judged[0]
    assert res is enc.res
    assert t == frame(2)[1]
    assert state == frame(2)[2]
    assert rig.hunter.session == 1
    assert rig.hunter.profile.encounters == 1


def test_uncalibrated_encounter_becomes_a_sample(make: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(runner, "Encounter", FakeEncounter)
    rig = make([[frame(0), frame(1), frame(2)]], timings=None)
    assert rig.hunter is not None
    rig.hunter.brain = ScriptBrain([[b.StartEncounter(T0)]])
    rig.run()
    assert FakeEncounter.created[0].baseline is None
    assert rig.hunter.calibration is not None
    assert len(rig.hunter.calibration.samples) == 1


def test_controller_is_restarted_once_when_the_console_ignores_it(make: Any) -> None:
    rig = make([[frame(0)]])
    assert rig.hunter is not None
    old_brain = ScriptBrain([[b.Stop("error", "help", b.CONTROLLER_HELP)]])
    rig.hunter.brain = old_brain
    rig.run()
    assert rig.resets == ["COM-FAKE"]
    assert len(rig.pads) == 2
    assert rig.pads[0].closed >= 1
    assert isinstance(rig.hunter.brain, b.Brain)  # started over from the screen
    assert "resetting" in [d["phase"] for k, d in rig.events if k == "status"]
    assert rig.stops()[0]["reason"] == reason("stop.no_frames")  # it kept hunting


def test_failed_controller_restart_stops_with_the_brains_reason(make: Any) -> None:
    rig = make([[frame(0)]])
    assert rig.hunter is not None
    rig.reset_error = RuntimeError("no port")
    stop = b.Stop("error", "help text", b.CONTROLLER_HELP)
    rig.hunter.brain = ScriptBrain([[stop]])
    rig.run()
    s = rig.stops()[0]
    assert s["kind"] == "error"
    assert s["reason"] == "help text"
    assert rig.kinds().count("stop") == 1


def test_second_controller_help_without_progress_is_a_plain_stop(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make([[frame(0)], [frame(1)]])
    assert rig.hunter is not None
    help_stop = b.Stop("error", "help text", b.CONTROLLER_HELP)
    rig.hunter.brain = ScriptBrain([[help_stop]])
    # After the restart the runner builds a fresh Brain; make it ask for help again.
    monkeypatch.setattr(b, "Brain", lambda _slot: ScriptBrain([[help_stop]]))
    rig.run()
    assert rig.resets == ["COM-FAKE"]
    s = rig.stops()[0]
    assert s["kind"] == "error"
    assert s["reason"] == "help text"


# ----------------------------------------------------------------------------- calibration
def test_calibration_problem_turns_a_flee_into_a_stop(make: Any) -> None:
    rig = make(timings=None)
    assert rig.hunter is not None
    cal = Calibration(needed=5)
    for d2 in (2.48, 2.47, 2.49):
        cal.add({**CALIBRATED, "dialog2": d2})
    rig.hunter.calibration = cal
    res = SimpleNamespace(flee=True, reasons=[], timings={**CALIBRATED, "dialog2": 3.5})
    rig.hunter._calibrate(res)
    assert res.flee is False
    assert len(res.reasons) == 1


def test_calibration_finishes_and_announces_the_timings(make: Any) -> None:
    rig = make(timings=None)
    assert rig.hunter is not None
    rig.hunter.calibration = Calibration(needed=1)
    res = SimpleNamespace(flee=True, reasons=[], timings=dict(CALIBRATED))
    rig.hunter._calibrate(res)
    assert rig.hunter.calibration is None
    assert rig.hunter.profile.timings is not None
    assert rig.hunter.profile.timings["gap"] == 0.4
    assert rig.kinds() == ["calibrated"]
    assert rig.events[0][1]["timings"] == rig.hunter.profile.timings


def test_stopped_encounters_are_not_calibration_samples(make: Any) -> None:
    rig = make(timings=None)
    assert rig.hunter is not None
    rig.hunter._calibrate(SimpleNamespace(flee=False, reasons=[], timings={}))
    assert rig.hunter.calibration is not None
    assert rig.hunter.calibration.samples == []


# ----------------------------------------------------------------------------- robust teardown
def test_one_failing_teardown_step_does_not_skip_the_rest(make: Any) -> None:
    rig = make()
    rig.pad_cfg["close_error"] = True
    rig.stop.set()
    rig.run()
    assert rig.kinds().count("stop") == 1
    assert rig.pool.shutdowns, "pool not shut down"
    assert rig.hunter is not None
    assert rig.hunter.profile.sessions
    assert rig.cap.unsubscribed == [rig.cap.q]


def test_failing_clip_save_does_not_skip_the_rest(make: Any) -> None:
    rig = make()
    rig.cap.alive = False
    rig.cap.save_clip_error = OSError("disk full")
    rig.run()
    s = rig.stops()[0]
    assert s["clip"] is None
    assert s["kind"] == "error"
    assert rig.kinds().count("stop") == 1
    assert rig.pool.shutdowns
    assert rig.hunter is not None
    assert rig.hunter.profile.sessions


def test_subscribe_failure_releases_the_pad_and_the_pool(make: Any) -> None:
    rig = make()
    rig.cap.subscribe_error = RuntimeError("no subscribe")
    rig.run()  # logged and reported as an error stop, not raised
    assert rig.pads[0].closed >= 1
    assert rig.pool.shutdowns
    assert rig.kinds().count("stop") == 1
    assert rig.stops()[0]["kind"] == "error"


def test_crash_in_the_loop_becomes_one_error_stop(make: Any) -> None:
    rig = make([[frame(0)]])
    assert rig.hunter is not None

    class Exploding(ScriptBrain):
        def observe(self, _t: float, _state: State) -> list[Any]:
            raise ZeroDivisionError("bug")

    rig.hunter.brain = Exploding([])
    rig.run()  # logged and reported, not raised
    assert rig.kinds().count("stop") == 1
    s = rig.stops()[0]
    assert s["kind"] == "error"
    assert "bug" in s["reason"]
    assert rig.pads[0].closed >= 1
    assert rig.pool.shutdowns


def test_event_handler_errors_never_break_the_hunt(make: Any) -> None:
    rig = make()

    def boom(_kind: str, _data: dict) -> None:
        raise RuntimeError("ui gone")

    assert rig.hunter is not None
    rig.hunter.on_event = boom
    rig.stop.set()
    rig.run()  # does not raise
    assert rig.hunter.profile.sessions


def test_stale_partial_clips_are_removed_when_a_hunt_starts(
    make: Any, tmp_path: Path
) -> None:
    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "20261130-101600-near-miss-1300-0.90.partial.mp4").write_bytes(b"x")
    keep = clips / "20261130-101512-near-miss-1295-0.82.mp4"
    keep.write_bytes(b"x")
    rig = make()
    rig.stop.set()
    rig.run()
    assert [p.name for p in clips.iterdir()] == [keep.name]


# ----------------------------------------------------------------------------- helpers
def test_drain_older_keeps_only_newer_frames() -> None:
    q: queue.Queue[tuple] = queue.Queue()
    for i, t in enumerate((1.0, 2.0, 3.0, 4.0)):
        q.put((i, t, None))
    runner._drain_older(q, 2.5)
    left = []
    while not q.empty():
        left.append(q.get_nowait()[1])
    assert left == [3.0, 4.0]


def test_time_is_monotonic_for_drain() -> None:
    # The runner compares frame stamps (time.monotonic) with its own monotonic clock.
    assert time.monotonic() < T0
