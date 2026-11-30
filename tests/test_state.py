"""App and its helpers (history, pad checks, alerts, frames), with hardware replaced by fakes."""

from __future__ import annotations

import json
import logging
import threading
import time
import types
from typing import Any, ClassVar

import cv2
import numpy as np
import pytest

from conftest import run_in_threads
from sojhunter import i18n, notify, updates
from sojhunter import settings as cfg
from sojhunter.app import alerts as alerts_mod
from sojhunter.app import frames, history, main, server, state
from sojhunter.app import pad as padcheck
from sojhunter.app.alerts import DiscordAlerts, Summary
from sojhunter.i18n import t

OK_PAD = padcheck.status("ok", "pad.ok", "COM5", board="ESP32", port="COM5")


@pytest.fixture(autouse=True)
def silence(monkeypatch):
    """No sound, no waiting: the pauses of the manual pad and the polling loops are zero."""
    monkeypatch.setattr(state, "beep", lambda: None)
    for name in ("CLOSE_PAUSE", "FLEE_CURSOR_WAIT", "RESUME_POLL", "WATCH_INTERVAL"):
        monkeypatch.setattr(state, name, 0)


def alive():
    return types.SimpleNamespace(is_alive=lambda: True)


# ---------------------------------------------------------------------- history
def result(*, flee=True, sparkle=0.123, alpha=0.456, timings=None, reasons=None):
    return types.SimpleNamespace(
        flee=flee,
        max_sparkle=sparkle,
        verdict=types.SimpleNamespace(alpha=alpha),
        timings={"gap": 1.23456} if timings is None else timings,
        reasons=reasons or [],
    )


def test_record_shape():
    rec = history.make_record(7, "p1", result(), "c.mp4")
    assert set(rec) == {
        "n",
        "profile",
        "time",
        "date",
        "flee",
        "sparkle",
        "pa_alpha",
        "gap",
        "reasons",
        "clip",
    }
    assert (rec["sparkle"], rec["pa_alpha"], rec["gap"], rec["clip"]) == (
        0.12,
        0.46,
        1.235,
        "c.mp4",
    )
    assert "clip" not in history.make_record(7, "p1", result(timings={}), None)
    assert history.make_record(7, "p1", result(timings={}), None)["gap"] is None


def test_history_roundtrip_and_order(tmp_path):
    path = tmp_path / "h.jsonl"
    h = history.EncounterHistory(path)
    for n in range(1, 61):
        h.append(history.make_record(n, "p", result(), None))
    assert [r["n"] for r in h.recent()] == list(range(60, 48, -1))
    assert len(path.read_text(encoding="utf-8").splitlines()) == 60
    again = history.EncounterHistory(path)  # only the last HISTORY_KEEP come back
    assert [r["n"] for r in again.recent(100)] == list(range(60, 10, -1))


def test_history_skips_bad_lines(tmp_path):
    path = tmp_path / "h.jsonl"
    good = json.dumps({"n": 1})
    path.write_text(f"{good}\n{{broken\n[1]\n\n{good}\n", encoding="utf-8")
    assert len(history.EncounterHistory(path).recent()) == 2


def test_history_survives_a_write_failure(tmp_path, caplog):
    path = tmp_path / "h.jsonl"
    path.mkdir()  # cannot be opened as a file
    h = history.EncounterHistory(path)
    with caplog.at_level(logging.ERROR, logger="sojhunter.app.history"):
        h.append(history.make_record(1, "p", result(), None))
    assert [r["n"] for r in h.recent()] == [1]
    assert "cannot write" in caplog.text


def test_history_read_while_the_hunt_appends(tmp_path):
    h = history.EncounterHistory(tmp_path / "h.jsonl")
    errors: list[Exception] = []
    done = threading.Event()

    def reader():
        try:
            while not done.is_set():
                h.recent()
        except Exception as e:  # noqa: BLE001 - the test reports any failure
            errors.append(e)

    th = threading.Thread(target=reader)
    th.start()
    for n in range(300):
        h.append(history.make_record(n, "p", result(), None))
    done.set()
    th.join(5)
    assert errors == []


# ---------------------------------------------------------------------- frames
def make_jpeg(width=1920, height=1080):
    img = np.zeros((height, width, 3), np.uint8)
    img[:, :, 1] = np.linspace(0, 255, width, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_frames_decode_half_and_view():
    jpg = make_jpeg()
    half = frames.decode_half(jpg)
    assert half is not None
    assert half.shape == (540, 960, 3)
    view = frames.view_frame(jpg)
    assert view is not None
    assert cv2.imdecode(np.frombuffer(view, np.uint8), cv2.IMREAD_COLOR).shape == (
        540,
        960,
        3,
    )
    narrow = frames.view_frame(jpg, 480)
    assert narrow is not None
    assert cv2.imdecode(np.frombuffer(narrow, np.uint8), cv2.IMREAD_COLOR).shape == (
        270,
        480,
        3,
    )
    assert frames.alert_snapshot(jpg) is not None


def test_frames_reject_garbage():
    assert frames.decode_half(b"not a jpeg") is None
    assert frames.view_frame(b"not a jpeg") is None
    assert frames.alert_snapshot(b"") is None


# ---------------------------------------------------------------------- pad checks
class FakeDev:
    """A PABotBase whose behaviour the test chooses through class attributes."""

    open_failures = 0
    handshake_error: Exception | None = None
    statuses: ClassVar[list[int]] = [2]
    opened = 0
    closed = 0

    def __init__(self, port):
        self.port = port

    def open(self):
        type(self).opened += 1
        if type(self).opened <= type(self).open_failures:
            raise OSError("busy")

    def handshake(self):
        if self.handshake_error:
            raise self.handshake_error
        return {"board": "ESP32-S3"}

    def status(self):
        s = type(self).statuses
        return s.pop(0) if len(s) > 1 else s[0]

    def close(self):
        type(self).closed += 1


@pytest.fixture
def dev(monkeypatch):
    fake = type("Dev", (FakeDev,), {"opened": 0, "closed": 0, "statuses": [2]})
    monkeypatch.setattr(padcheck, "PABotBase", fake)
    monkeypatch.setattr(padcheck, "port_listed", lambda _p: True)
    monkeypatch.setattr(padcheck, "OPEN_RETRY_WAIT", 0)
    monkeypatch.setattr(padcheck, "CONSOLE_POLL", 0)
    monkeypatch.setattr(padcheck, "CONSOLE_WAIT", 0.05)
    return fake


def test_probe_without_a_port(monkeypatch):
    assert padcheck.probe_pad("")["key"] == "pad.port_missing"
    monkeypatch.setattr(padcheck, "port_listed", lambda _p: False)
    r = padcheck.probe_pad("COM5")
    assert (r["level"], r["key"], r["kw"]) == (
        "bad",
        "pad.not_connected",
        {"port": "COM5"},
    )


def test_probe_ok(dev):
    r = padcheck.probe_pad("COM5")
    assert r["level"] == "ok"
    assert r["text"] == t("pad.ok", board="ESP32-S3", port="COM5")
    assert dev.closed == 1


def test_probe_retries_opening(dev):
    dev.open_failures = 3
    assert padcheck.probe_pad("COM5")["level"] == "ok"
    dev.opened = 0
    dev.open_failures = 99
    assert padcheck.probe_pad("COM5")["key"] == "pad.cannot_open"
    assert dev.opened == padcheck.OPEN_ATTEMPTS


def test_probe_no_answer(dev):
    dev.handshake_error = RuntimeError("driver bug")
    assert padcheck.probe_pad("COM5")["key"] == "pad.no_response"
    assert dev.closed == 1


def test_probe_console_does_not_see_it(dev):
    dev.statuses = [0]
    assert padcheck.probe_pad("COM5")["level"] == "warn"


def test_probe_waits_for_the_console(dev):
    dev.statuses = [0, 0, 2]
    assert padcheck.probe_pad("COM5")["level"] == "ok"


def test_probe_fix_resets_and_marks_it(dev, monkeypatch):
    resets: list[str] = []
    monkeypatch.setattr(padcheck.c, "hard_reset", resets.append)
    dev.statuses = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2]  # unseen until after the reset
    seen = iter([False, True])
    monkeypatch.setattr(padcheck, "_console_sees", lambda _d: next(seen))
    r = padcheck.probe_pad("COM5", fix=True)
    assert resets == ["COM5"]
    assert r["key"] == "pad.reset_ok"
    assert r.get("reset") is True


def test_probe_fix_that_does_not_help(dev, monkeypatch):
    monkeypatch.setattr(padcheck.c, "hard_reset", lambda _p: None)
    dev.statuses = [0]
    assert padcheck.probe_pad("COM5", fix=True)["key"] == "pad.reset_failed"


def test_probe_reset_failure_is_logged_not_raised(dev, monkeypatch, caplog):
    def broken(_port):
        raise OSError("no such port")

    monkeypatch.setattr(padcheck.c, "hard_reset", broken)
    dev.statuses = [0]
    with caplog.at_level(logging.ERROR, logger="sojhunter.app.pad"):
        assert padcheck.probe_pad("COM5", fix=True)["level"] == "warn"
    assert "reset failed" in caplog.text


# ---------------------------------------------------------------------- alerts
@pytest.fixture
def sent(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_send(
        webhook,
        title,
        text="",
        kind="info",
        image=None,
        *,
        mention=False,
        video=None,
        **_kw,
    ):
        calls.append(
            {
                "webhook": webhook,
                "title": title,
                "text": text,
                "kind": kind,
                "image": image,
                "mention": mention,
                "video": video,
            }
        )

    monkeypatch.setattr(notify, "send", fake_send)
    return calls


def test_stop_alerts(sent):
    hook = cfg.WEBHOOK_PREFIX + "x/y"
    alerts = DiscordAlerts(lambda: {**cfg.DEFAULTS, "discord_webhook": hook})
    alerts.stopped("shiny", "why", 12, make_jpeg(), "c.mp4")
    alerts.stopped("check", "why", 12, None, "c.mp4")
    alerts.stopped("error", "why", 12, None, None)
    alerts.stopped("user", "why", 12, make_jpeg(), "c.mp4")
    shiny, check, error, user = sent
    assert shiny["title"] == t("discord.shiny_title")
    assert shiny["text"] == t("discord.shiny_text", reason="why", total=12)
    assert (shiny["kind"], shiny["mention"], shiny["video"]) == ("shiny", True, "c.mp4")
    assert shiny["image"]
    assert shiny["image"][:2] == b"\xff\xd8"
    assert (check["kind"], check["mention"]) == ("check", True)
    assert (error["kind"], error["mention"], error["title"]) == (
        "error",
        False,
        t("discord.error_title"),
    )
    assert (user["kind"], user["mention"], user["video"], user["image"]) == (
        "user",
        False,
        None,
        None,
    )
    assert {c["webhook"] for c in sent} == {hook}


def test_start_and_calibrated_alerts(sent):
    alerts = DiscordAlerts(lambda: dict(cfg.DEFAULTS))
    alerts.started("Hunt", 5, calibrated=False)
    alerts.started("Hunt", 5, calibrated=True)
    alerts.calibrated("Hunt")
    assert t("discord.calibrate_first") in sent[0]["text"]
    assert t("discord.calibrate_first") not in sent[1]["text"]
    assert sent[2]["title"] == t("discord.calibrated_title")


def test_optional_alerts_follow_their_settings(sent, tmp_path):
    chosen = dict(cfg.DEFAULTS)
    alerts = DiscordAlerts(lambda: chosen)  # type: ignore[arg-type, return-value]
    clip = tmp_path / "near.mp4"
    clip.write_bytes(b"mp4")
    summary = Summary(3, 100, 486, "28.0 s", 2)
    chosen.update(discord_problems=False, discord_near=False, discord_summary=False)
    alerts.stopped("error", "why", 12, None, None)
    alerts.console_asleep(12)
    alerts.near_miss(7, 0.91, 0.8, clip)
    alerts.summary(summary)
    alerts.stopped("shiny", "why", 12, None, None)  # never optional
    assert [c["kind"] for c in sent] == ["shiny"]

    sent.clear()
    chosen.update(discord_problems=True, discord_near=True, discord_summary=True)
    alerts.stopped("error", "why", 12, None, None)
    alerts.console_asleep(12)
    alerts.summary(summary)
    alerts.near_miss(7, 0.91, 0.8, clip)
    deadline = time.monotonic() + 2
    while len(sent) < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    error, asleep, summ, near = sent
    assert error["title"] == t("discord.error_title")
    assert (asleep["title"], asleep["mention"]) == (t("discord.asleep_title"), True)
    assert summ["title"] == t("discord.summary_title", hours=3)
    assert "386" in summ["text"]
    assert (near["title"], near["video"]) == (t("discord.near_title", n=7), str(clip))


def test_a_near_miss_alert_waits_for_its_clip(sent, tmp_path, monkeypatch):
    monkeypatch.setattr(alerts_mod, "CLIP_POLL", 0.01)
    alerts = DiscordAlerts(lambda: {**cfg.DEFAULTS, "discord_near": True})
    clip = tmp_path / "late.mp4"
    alerts.near_miss(7, 0.91, 0.8, clip)
    time.sleep(0.1)
    assert sent == []  # still being written
    clip.write_bytes(b"mp4")
    deadline = time.monotonic() + 2
    while not sent and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sent[0]["video"] == str(clip)


def test_a_near_miss_clip_that_never_comes_sends_the_text(sent, tmp_path, monkeypatch):
    monkeypatch.setattr(alerts_mod, "CLIP_WAIT", 0.05)
    monkeypatch.setattr(alerts_mod, "CLIP_POLL", 0.01)
    alerts = DiscordAlerts(lambda: {**cfg.DEFAULTS, "discord_near": True})
    alerts.near_miss(7, 0.91, 0.8, tmp_path / "never.mp4")
    deadline = time.monotonic() + 2
    while not sent and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sent[0]["video"] is None


def test_shiny_odds():
    assert alerts_mod.seen_by(1 / 4096, 0) == 0
    assert round(alerts_mod.seen_by(1 / 4096, 4096), 3) == 0.632


# ---------------------------------------------------------------------- App basics
def test_startup_saves_the_profile_it_picked(app):
    assert app.profile.id
    assert app.settings["profile"] == app.profile.id
    assert cfg.load()["profile"] == app.profile.id


@pytest.mark.parametrize(
    ("times", "language", "expected"),
    [
        ([], "en", "—"),
        ([1.0], "en", "—"),
        ([0, 2.5], "en", "2.5 s"),
        ([0, 2.5], "es", "2,5 s"),
        ([0, 1, 4, 5, 10], "en", "2.0 s"),
    ],
)
def test_rate_text(app, times, language, expected):
    i18n.set_language(language)
    app.session_times = times
    assert app.rate_text() == expected


def test_window_marks(app):
    app.window_polled()
    app.window_said_bye()
    assert app.bye_at is not None
    assert app.last_seen <= app.bye_at


def test_exit_reason():
    app = types.SimpleNamespace(
        bye_at=None,
        last_seen=100.0,
        running=False,
        awaiting_review=False,
        selfupdate=types.SimpleNamespace(restart_now=False),
    )
    assert main.exit_reason(app, 150.0) is None
    assert main.exit_reason(app, 100.0 + main.IDLE_QUIT + 1) is not None
    app.running = True
    assert main.exit_reason(app, 100.0 + main.IDLE_QUIT + 1) is None
    app.running, app.awaiting_review = False, True  # a possible shiny is on screen
    assert main.exit_reason(app, 100.0 + main.IDLE_QUIT + 1) is None
    app.awaiting_review = False
    app.bye_at = 120.0
    assert main.exit_reason(app, 120.0 + main.BYE_GRACE - 1) is None
    assert main.exit_reason(app, 120.0 + main.BYE_GRACE + 1) == "window closed"
    app.last_seen = 125.0  # the window came back (a reload)
    assert main.exit_reason(app, 120.0 + main.BYE_GRACE + 1) is None


# ---------------------------------------------------------------------- settings through App
def test_update_settings_tunes_the_running_hunter(app):
    app.hunter = types.SimpleNamespace(
        save_clip=True, switch_capture=True, max_encounters=None, near_miss_at=0.8
    )
    assert app.update_settings(
        {"save_clip": False, "max_encounters": 5, "near_miss_at": 0.9}
    ) == (True, "ok")
    assert (
        app.hunter.save_clip,
        app.hunter.max_encounters,
        app.hunter.near_miss_at,
    ) == (False, 5, 0.9)
    app.update_settings({"near_miss_clips": False})
    assert app.hunter.near_miss_at is None


def test_update_settings_error_changes_nothing(app):
    before = dict(app.settings)
    ok, message = app.update_settings({"camp_slot": 50})
    assert (ok, message) == (False, t("settings.camp_range"))
    assert app.settings == before


def test_update_settings_save_failure(app, monkeypatch):
    def broken(_data):
        raise OSError("disk full")

    monkeypatch.setattr(cfg, "save", broken)
    before = dict(app.settings)
    assert app.update_settings({"beep": False}) == (False, t("ui.save_failed"))
    assert app.settings == before


def test_capture_change_restarts_the_capture(app, monkeypatch):
    restarted = threading.Event()
    monkeypatch.setattr(app, "restart_capture", restarted.set)
    app.update_settings({"beep": False})
    assert not restarted.wait(0.05)
    app.update_settings({"capture": "Card"})
    assert restarted.wait(2)


def test_update_notice_follows_the_setting(app, monkeypatch):
    app.updates.latest = updates.newer_release("v99.0.0")
    assert app.state()["update"]["version"] == "99.0.0"
    poked = []
    monkeypatch.setattr(app.updates, "poke", lambda: poked.append(1))
    app.update_settings({"check_updates": False})
    assert app.state()["update"] is None
    assert poked == []
    app.update_settings({"check_updates": True})
    assert poked == [1]  # turned back on: look again now


def test_concurrent_updates_lose_nothing(app):
    flags = [
        "beep",
        "save_clip",
        "switch_capture",
        "lan",
        "setup_done",
        "near_miss_clips",
    ]
    flipped = {k: not cfg.DEFAULTS[k] for k in flags}
    it = iter(flags)
    lock = threading.Lock()

    def one():
        with lock:
            k = next(it)
        return app.update_settings({k: flipped[k]})

    assert all(r == (True, "ok") for r in run_in_threads(len(flags), one))
    assert {k: app.settings[k] for k in flags} == flipped
    assert cfg.load() == app.settings


def test_select_and_create_profiles(app):
    assert app.select_profile("nope") == (False, t("profile.missing"))
    first = app.profile
    assert first.unused
    assert app.new_profile("My hunt", "Zacian") == (True, "ok")
    assert app.profile.name == "My hunt"
    assert cfg.load()["profile"] == app.profile.id
    assert not first.path.exists()  # the unused placeholder is gone
    app.thread = alive()
    assert app.select_profile(first.id) == (False, t("profile.stop_first_switch"))
    assert app.new_profile("x", "y") == (False, t("profile.stop_first_create"))
    assert app.recalibrate() == (False, t("profile.stop_first_recalibrate"))


# ---------------------------------------------------------------------- the hunt thread
class FakeHunter:
    instances: ClassVar[list[FakeHunter]] = []

    def __init__(self, _port, profile, _camp_slot, _on_event, **kw):
        self.profile, self.kw = profile, kw
        self.runs = 0
        FakeHunter.instances.append(self)

    def run(self, stop, cap):  # same signature as Hunter.run (called with cap=)
        del cap
        self.runs += 1
        stop.wait(10)


@pytest.fixture
def ready(app, monkeypatch):
    """An app that may start a hunt: capture open, pad fine, a fake Hunter."""
    FakeHunter.instances = []
    monkeypatch.setattr(state, "Hunter", FakeHunter)
    app.cap = types.SimpleNamespace(alive=True, stop=lambda: None)
    monkeypatch.setattr(app, "ensure_capture", lambda: True)
    monkeypatch.setattr(app, "check_pad", lambda **_kw: setattr(app, "pad", OK_PAD))
    started: list[Any] = []
    app.alerts = types.SimpleNamespace(  # type: ignore[assignment]
        started=lambda *a, **k: started.append((a, k)),
        stopped=lambda *_a, **_k: None,
    )
    yield app
    app.stop()
    if app.thread:
        app.thread.join(5)


def test_two_starts_make_one_hunt(ready):
    results = run_in_threads(4, ready.start)
    assert sorted(results) == sorted([(True, "ok")] + [(False, t("start.already"))] * 3)
    assert len(FakeHunter.instances) == 1
    assert ready.running


def test_start_refuses_without_capture_or_pad(ready, monkeypatch):
    monkeypatch.setattr(ready, "ensure_capture", lambda: False)
    ready.cap_error = "busy"
    assert ready.start() == (False, t("start.capture_failed", error="busy"))
    monkeypatch.setattr(ready, "ensure_capture", lambda: True)
    bad = padcheck.status("bad", "pad.not_connected", "COM5", port="COM5")
    monkeypatch.setattr(ready, "check_pad", lambda **_kw: setattr(ready, "pad", bad))
    assert ready.start() == (False, bad["text"])
    assert FakeHunter.instances == []


def test_a_crashing_hunt_becomes_a_stop(ready, monkeypatch):
    def crash(*_args, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(FakeHunter, "run", crash)
    assert ready.start() == (True, "ok")
    ready.thread.join(5)
    assert ready.last_stop is not None
    assert (ready.last_stop["kind"], ready.last_stop["reason"]) == (
        "error",
        t("start.crashed", error="boom"),
    )


def test_two_resumes_flee_once(ready, monkeypatch):
    presses: list[str] = []

    def press(key):
        presses.append(key)
        return True, "fleeing"

    monkeypatch.setattr(ready, "manual_press", press)
    monkeypatch.setattr(ready, "_screen", lambda _after=0.0: "overworld")
    results = run_in_threads(3, ready.resume)
    assert sorted(results) == sorted([(True, "ok")] + [(False, t("start.already"))] * 2)
    assert presses == ["FLEE"]
    assert len(FakeHunter.instances) == 1


def test_resume_rules(ready, monkeypatch):
    ready.last_stop = {
        "kind": "shiny",
        "reason": "",
        "clip": None,
        "recalibrate": False,
        "time": "",
    }
    assert ready.resume() == (False, t("resume.shiny"))
    ready.last_stop["kind"] = "check"
    monkeypatch.setattr(ready, "manual_press", lambda _key: (False, "no menu"))
    assert ready.resume() == (False, "no menu")
    monkeypatch.setattr(ready, "manual_press", lambda _key: (True, ""))
    monkeypatch.setattr(ready, "_screen", lambda _after=0.0: "black")
    monkeypatch.setattr(state, "RESUME_WAIT", 0.02)
    assert ready.resume() == (False, t("resume.no_map"))


# ---------------------------------------------------------------------- events from the hunt
@pytest.fixture
def events(app):
    app.summaries, app.near, app.asleep, app.stopped = [], [], [], []
    app.alerts = types.SimpleNamespace(  # type: ignore[assignment]
        calibrated=lambda _name: None,
        summary=app.summaries.append,
        near_miss=lambda *a: app.near.append(a),
        console_asleep=app.asleep.append,
        stopped=lambda *a: app.stopped.append(a),
    )
    return app


def test_stop_event_records_and_alerts(events):
    events.on_event(
        "stop",
        {
            "kind": "check",
            "reason": "odd",
            "clip": "c.mp4",
            "snapshot": b"s",
            "recalibrate": True,
        },
    )
    assert events.last_stop is not None
    assert {k: events.last_stop[k] for k in ("kind", "reason", "clip", "recalibrate")} == {
        "kind": "check", "reason": "odd", "clip": "c.mp4", "recalibrate": True,
    }  # fmt: skip
    assert events.stopped == [
        ("check", "odd", events.profile.encounters, b"s", "c.mp4")
    ]


@pytest.mark.parametrize(
    ("kind", "review"),
    [("shiny", True), ("check", True), ("user", False), ("error", False)],
)
def test_a_stop_to_check_keeps_the_app_open(events, kind, review):
    assert not events.awaiting_review
    events.on_event(
        "stop", {"kind": kind, "reason": "r", "clip": None, "snapshot": None}
    )
    assert events.awaiting_review is review


def test_a_failing_alert_does_not_lose_the_stop(events, caplog):
    def broken(*_a):
        raise RuntimeError("discord is down")

    events.alerts.stopped = broken
    with caplog.at_level(logging.ERROR, logger="sojhunter.app.state"):
        events.on_event(
            "stop", {"kind": "shiny", "reason": "r", "clip": None, "snapshot": None}
        )
    assert events.last_stop is not None
    assert events.last_stop["kind"] == "shiny"
    assert "discord is down" in caplog.text


def test_encounter_event_keeps_going_when_the_history_cannot_be_written(events, caplog):
    events.history.path.mkdir(parents=True)  # a folder where the file should be
    with caplog.at_level(logging.ERROR):
        events.on_event("encounter", {"n": 1, "result": result(), "clip": None})
    assert len(events.session_times) == 1
    assert events.recent()[0]["n"] == 1


def test_summary_every_chosen_hours(events):
    def age_period(seconds):
        since, first = events.summary_from
        events.summary_from = (since - seconds, first)

    events.settings = {**events.settings, "discord_summary_hours": 1}
    events.on_event("encounter", {"n": 11, "result": result(), "clip": None})
    age_period(1800)
    events.on_event("encounter", {"n": 12, "result": result(), "clip": "a.mp4"})
    assert events.summaries == []
    age_period(1800)
    events.on_event("encounter", {"n": 13, "result": result(), "clip": None})
    (s,) = events.summaries
    assert (s.hours, s.first, s.last, s.near) == (1, 10, 13, 1)
    age_period(3600)
    events.on_event("encounter", {"n": 20, "result": result(), "clip": None})
    assert (events.summaries[1].first, events.summaries[1].near) == (13, 0)


def test_near_miss_events_alert_with_the_clip_path(events):
    events.on_event("encounter", {"n": 5, "result": result(), "clip": "n5.mp4"})
    events.on_event("encounter", {"n": 6, "result": result(), "clip": None})
    ((n, _sparkle, at, clip),) = events.near
    assert (n, at, clip.name) == (5, cfg.DEFAULTS["near_miss_at"], "n5.mp4")


def test_console_asleep_alert_once_per_stop(events, monkeypatch):
    probes = []

    def probe(port, *, fix=False):
        probes.append(fix)
        return padcheck.status("warn", "pad.not_seen", port, port=port)

    monkeypatch.setattr(padcheck, "probe_pad", probe)
    monkeypatch.setattr(state, "ASLEEP_PROBE_EVERY", 0)
    monkeypatch.setattr(events, "_screen", lambda _after=0.0: None)  # "No Signal"
    events._watch_asleep()
    assert probes == []  # nothing waits for the user
    events.on_event(
        "stop", {"kind": "shiny", "reason": "r", "clip": None, "snapshot": None}
    )
    events._watch_asleep()
    events._watch_asleep()
    assert probes == [False]  # read-only, and only until it alerted
    assert events.asleep == [events.profile.encounters]


def test_no_asleep_alert_once_the_battle_is_over(events, monkeypatch):
    monkeypatch.setattr(padcheck, "probe_pad", lambda *_a, **_k: pytest.fail("probed"))
    monkeypatch.setattr(state, "ASLEEP_PROBE_EVERY", 0)
    monkeypatch.setattr(events, "_screen", lambda _after=0.0: "overworld")
    events.on_event(
        "stop", {"kind": "shiny", "reason": "r", "clip": None, "snapshot": None}
    )
    events._watch_asleep()
    assert events.asleep == []
    assert events.asleep_alerted  # caught or run from by hand: stop watching


def test_console_asleep_check_leaves_a_manual_pad_alone(events, monkeypatch):
    monkeypatch.setattr(padcheck, "probe_pad", lambda *_a, **_k: pytest.fail("probed"))
    monkeypatch.setattr(state, "ASLEEP_PROBE_EVERY", 0)
    monkeypatch.setattr(events, "_screen", lambda _after=0.0: None)
    events.on_event(
        "stop", {"kind": "shiny", "reason": "r", "clip": None, "snapshot": None}
    )
    events.manual = object()  # type: ignore[assignment]
    events._watch_asleep()
    events.manual = None
    assert events.asleep == []


def test_handler_errors_and_unknown_events_are_swallowed(events, monkeypatch, caplog):
    def broken(_data):
        raise ValueError("bug")

    monkeypatch.setattr(events, "_on_status", broken)
    with caplog.at_level(logging.ERROR, logger="sojhunter.app.state"):
        events.on_event("status", {})
    events.on_event("no-such-event", {})
    assert "bug" in caplog.text


def test_status_event(events):
    events.on_event(
        "status", {"phase": "camp", "state": "overworld", "calibration": [1, 5]}
    )
    assert events.status == {
        "phase": "camp",
        "state": "overworld",
        "calibration": [1, 5],
    }


# ---------------------------------------------------------------------- the manual pad
class FakeController:
    fail_connect = False

    def __init__(self, port):
        self.port = port
        self.closed = False

    def connect(self, **_kw):
        if FakeController.fail_connect:
            raise OSError("not there")
        return self

    def close(self):
        self.closed = True


@pytest.fixture
def pad(app, monkeypatch):
    FakeController.fail_connect = False
    presses: list[str] = []
    monkeypatch.setattr(state.c, "Controller", FakeController)
    monkeypatch.setattr(state, "_press", lambda _pad, key: presses.append(key))
    app.presses = presses
    return app


def test_manual_press_rules(pad):
    assert pad.manual_press("NOPE") == (False, t("manual.unknown_key"))
    assert pad.manual_press("A") == (True, t("manual.sent", button="A"))
    assert pad.presses == ["A"]
    pad.thread = alive()
    assert pad.manual_press("A") == (False, t("manual.stop_first"))
    assert pad.presses == ["A"]


def test_manual_press_not_seen(pad):
    FakeController.fail_connect = True
    assert pad.manual_press("A") == (False, t("manual.not_seen"))
    assert pad.manual is None
    assert pad.presses == []


def test_first_press_after_a_reset_is_noted_once(pad):
    pad.fresh_reset = True
    ok, msg = pad.manual_press("A")
    assert ok
    assert msg.endswith(t("manual.first_press"))
    assert pad.manual_press("A") == (True, t("manual.sent", button="A"))


def test_close_shortcut_presses_b_three_times(pad):
    assert pad.manual_press("CLOSE") == (True, t("manual.sent_close"))
    assert pad.presses == ["B", "B", "B"]


def test_manual_error_releases_the_port(pad, monkeypatch):
    def broken(_pad, _key):
        raise OSError("link lost")

    monkeypatch.setattr(state, "_press", broken)
    ok, msg = pad.manual_press("A")
    assert not ok
    assert msg == t("manual.error", error="link lost")
    assert pad.manual is None


def test_flee_needs_video_and_the_battle_menu(pad, monkeypatch):
    assert pad.manual_press("FLEE") == (False, t("manual.flee_no_capture"))
    pad.cap = types.SimpleNamespace(alive=True)
    monkeypatch.setattr(pad, "_screen", lambda _after=0.0: "overworld")
    assert pad.manual_press("FLEE") == (False, t("manual.flee_no_menu"))


def test_flee_walks_the_cursor_to_run(pad, monkeypatch):
    pad.cap = types.SimpleNamespace(alive=True)
    screens = iter(["battle_menu:fight", "battle_menu:pokemon", "battle_menu:run"])
    monkeypatch.setattr(pad, "_screen", lambda _after=0.0: next(screens))
    assert pad.manual_press("FLEE") == (True, t("manual.fleeing"))
    assert pad.presses == ["UP", "DOWN", "A"]


def test_flee_gives_up_when_the_cursor_never_gets_there(pad, monkeypatch):
    pad.cap = types.SimpleNamespace(alive=True)
    monkeypatch.setattr(pad, "_screen", lambda _after=0.0: "battle_menu:bag")
    assert pad.manual_press("FLEE") == (False, t("manual.flee_cursor"))
    assert len(pad.presses) == state.FLEE_STEPS


# ---------------------------------------------------------------------- catching
@pytest.fixture
def catching(pad, monkeypatch, tmp_path):
    """A shiny stop on screen, video on, and a scripted series of screens."""
    monkeypatch.setattr(state, "CATCH_SETTLE", 0)
    monkeypatch.setattr(state, "FIND_SETTLE", 0)
    monkeypatch.setattr(state, "CATCH_FRAMES", tmp_path / "catch")
    pad.cap = types.SimpleNamespace(alive=True, latest_jpeg=lambda: (1, 1.0, b"jpg"))
    pad.on_event(
        "stop", {"kind": "shiny", "reason": "r", "clip": None, "snapshot": None}
    )
    pad.screens = []
    monkeypatch.setattr(pad, "_screen", lambda _after=0.0: pad.screens.pop(0))
    return pad


def test_catch_open_pick_and_throw(catching):
    # X on the battle menu, then the ball list stays up for the next presses.
    catching.screens = ["battle_menu:fight", "ball_list:other"]
    assert catching.catch("open") == (True, t("catch.opened"))
    assert catching.state()["catch"] == "balls"
    assert catching.state()["catch_ball"] == "other"
    catching.screens = ["ball_list:other"] * 3 + ["ball_list:master"]
    assert catching.catch("right")[0]
    assert catching.catch("left")[0]
    assert catching.state()["catch_ball"] == "master"
    catching.screens = ["ball_list:master", "other"]
    assert catching.catch("throw") == (True, t("catch.thrown"))
    assert catching.presses == ["X", "RIGHT", "LEFT", "A"]
    assert catching.catch_phase == "thrown"
    assert len(list(state.CATCH_FRAMES.glob("*.jpg"))) == 4


def test_catch_refuses_without_a_review_stop(pad):
    pad.cap = types.SimpleNamespace(alive=True)
    assert pad.catch("open") == (False, t("catch.no_stop"))
    pad.on_event(
        "stop", {"kind": "user", "reason": "r", "clip": None, "snapshot": None}
    )
    assert pad.catch("open") == (False, t("catch.no_stop"))
    assert pad.presses == []


def test_catch_refuses_while_hunting_or_blind(catching):
    catching.cap = None
    assert catching.catch("open") == (False, t("catch.no_capture"))
    catching.thread = alive()
    assert catching.catch("open") == (False, t("manual.stop_first"))
    assert catching.presses == []


@pytest.mark.parametrize("screen", ["other", "black", "overworld", ""])
def test_x_only_on_the_battle_menu(catching, screen):
    catching.screens = [screen]
    assert catching.catch("open") == (False, t("catch.no_menu"))
    assert catching.presses == []


@pytest.mark.parametrize("after", ["battle_menu:fight", "other", ""])
def test_a_list_that_did_not_open_is_reported(catching, after):
    catching.screens = ["battle_menu:fight", after]
    assert catching.catch("open") == (False, t("catch.not_opened"))
    assert catching.catch_phase is None
    catching.screens = ["battle_menu:fight"]
    assert catching.catch("throw") == (False, t("catch.open_first"))
    assert catching.presses == ["X"]  # A never reaches the battle menu


@pytest.mark.parametrize("action", ["throw", "cancel", "left", "right"])
def test_no_ball_press_once_the_battle_menu_is_back(catching, action):
    catching.catch_phase = "balls"
    catching.screens = ["battle_menu:run"]
    assert catching.catch(action) == (False, t("catch.list_closed"))
    assert catching.catch_phase is None
    assert catching.presses == []  # A would run away, B would move the cursor


@pytest.mark.parametrize("action", ["throw", "cancel", "left", "right"])
def test_no_ball_press_without_a_readable_screen(catching, action):
    catching.catch_phase = "balls"
    catching.screens = [""]
    assert catching.catch(action) == (False, t("catch.no_picture"))
    assert catching.catch_phase == "balls"
    assert catching.presses == []


def test_no_ball_press_after_the_battle(catching):
    catching.catch_phase = "balls"
    catching.screens = ["overworld"]
    assert catching.catch("throw") == (False, t("catch.battle_over"))
    assert catching.catch_phase is None
    assert catching.presses == []


@pytest.mark.parametrize("action", ["throw", "cancel", "left", "right", "find"])
def test_no_ball_press_on_a_screen_that_is_not_the_list(catching, action):
    catching.catch_phase = "balls"
    catching.screens = ["other"]
    assert catching.catch(action) == (False, t("catch.no_list"))
    assert catching.catch_phase == "balls"
    assert catching.presses == []


def test_find_steps_right_until_the_master_ball(catching):
    catching.catch_phase = "balls"
    catching.screens = ["ball_list:other"] * 3 + ["ball_list:master"]
    assert catching.catch("find") == (True, t("catch.found"))
    assert catching.presses == ["RIGHT"] * 3
    assert catching.state()["catch_ball"] == "master"


def test_find_does_not_press_when_the_master_ball_is_already_picked(catching):
    catching.catch_phase = "balls"
    catching.screens = ["ball_list:master"]
    assert catching.catch("find") == (True, t("catch.found"))
    assert catching.presses == []


def test_find_gives_up_after_a_full_turn(catching):
    catching.catch_phase = "balls"
    catching.screens = ["ball_list:other"] * (state.FIND_MAX + 1)
    assert catching.catch("find") == (False, t("catch.no_master"))
    assert catching.presses == ["RIGHT"] * state.FIND_MAX


@pytest.mark.parametrize(
    ("lost", "phase"), [("battle_menu:run", None), ("other", "balls")]
)
def test_find_stops_when_the_list_goes(catching, lost, phase):
    catching.catch_phase = "balls"
    catching.screens = ["ball_list:other", "ball_list:other", lost]
    assert catching.catch("find") == (False, t("catch.lost_list"))
    assert catching.presses == ["RIGHT", "RIGHT"]
    assert catching.catch_phase == phase


def test_after_a_throw_the_balls_can_open_again(catching):
    catching.catch_phase = "thrown"
    catching.screens = ["battle_menu:fight", "ball_list:other"]
    assert catching.catch("open") == (True, t("catch.opened"))


def test_a_catch_press_right_after_a_reset_says_so(catching):
    catching.fresh_reset = True
    catching.screens = ["battle_menu:fight", "ball_list:other"]
    ok, msg = catching.catch("open")
    assert ok
    assert msg.endswith(t("manual.first_press"))


def test_cancel_presses_b_once(catching):
    catching.catch_phase = "balls"
    catching.screens = ["ball_list:other", "battle_menu:fight"]
    assert catching.catch("cancel") == (True, t("catch.cancelled"))
    assert catching.presses == ["B"]
    assert catching.catch_phase is None


def test_unknown_catch_action(catching):
    assert catching.catch("bag") == (False, t("manual.unknown_key"))


def test_a_new_stop_forgets_the_catch(catching):
    catching.catch_phase = "thrown"
    catching.on_event(
        "stop", {"kind": "check", "reason": "r", "clip": None, "snapshot": None}
    )
    assert catching.catch_phase is None


def test_idle_manual_pad_is_released(pad):
    pad.manual_press("A")
    controller = pad.manual
    assert controller is not None
    pad.manual_used -= state.MANUAL_IDLE_CLOSE + 1
    pad._release_idle_manual()
    assert pad.manual is None
    assert controller.closed


# ---------------------------------------------------------------------- watching and shutdown
class StopLoopError(Exception):
    pass


def test_watch_pad_survives_a_failed_round(app, monkeypatch, caplog):
    rounds: list[int] = []

    def step(last):
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("serial driver hiccup")
        return last

    monkeypatch.setattr(app, "_watch_step", step)
    sleeps: list[int] = []

    def sleep(_s):
        sleeps.append(1)
        if len(sleeps) == 3:
            raise StopLoopError

    monkeypatch.setattr(state.time, "sleep", sleep)
    with (
        caplog.at_level(logging.ERROR, logger="sojhunter.app.state"),
        pytest.raises(StopLoopError),
    ):
        app.watch_pad()
    assert len(rounds) == 3
    assert "controller watch failed" in caplog.text


def test_watch_step_checks_on_change_and_not_while_hunting(app, monkeypatch):
    checks: list[int] = []
    monkeypatch.setattr(app, "check_pad", lambda **_kw: checks.append(1))
    listed = {"yes": False}
    monkeypatch.setattr(padcheck, "port_listed", lambda _p: listed["yes"])
    key = app._watch_step(None)
    assert checks == [1]
    assert app._watch_step(key) == key
    assert checks == [1]
    listed["yes"] = True  # the port appeared
    key = app._watch_step(key)
    assert checks == [1, 1]
    app.thread = alive()
    assert app._watch_step(key) is None
    assert checks == [1, 1]


def test_shutdown_releases_everything(pad):
    pad.manual_press("A")
    controller = pad.manual
    stopped: list[int] = []
    pad.cap = types.SimpleNamespace(alive=True, stop=lambda: stopped.append(1))
    pad.stop_evt = threading.Event()
    worker = threading.Thread(target=pad.stop_evt.wait)
    worker.start()
    pad.thread = worker
    pad.shutdown(5)
    assert pad.stop_evt.is_set()
    assert not worker.is_alive()
    assert controller is not None
    assert controller.closed
    assert pad.manual is None
    assert stopped == [1]


# ---------------------------------------------------------------------- failures at the hardware boundary
def test_check_pad_never_stays_on_checking(app, monkeypatch, caplog):
    def broken(_port):
        raise RuntimeError("enumeration failed")

    app.settings = {**app.settings, "port": "COM5"}
    monkeypatch.setattr(padcheck, "port_listed", broken)
    with caplog.at_level(logging.ERROR, logger="sojhunter.app.pad"):
        app.check_pad(fix=True)
    assert app.pad["level"] == "bad"
    assert "enumeration failed" in caplog.text


def test_restart_capture_survives_a_card_that_will_not_stop(app, monkeypatch):
    def stuck():
        raise OSError("ffmpeg is gone")

    app.cap = types.SimpleNamespace(alive=False, stop=stuck)
    monkeypatch.setattr(app, "ensure_capture", lambda: True)
    state.App.restart_capture(app)  # the fixture stubs the bound method
    assert app.cap is None


def test_a_bad_frame_is_skipped_not_fatal(app, monkeypatch):
    def broken():
        raise cv2.error("bad frame")

    monkeypatch.setattr(app, "frame_jpeg", broken)
    monkeypatch.setattr(server.time, "sleep", lambda _s: None)
    assert server._frame_or_none(app) is None


def test_corrupt_jpeg_data_is_not_a_crash():
    assert frames.decode_half(b"\xff\xd8\xff garbage") is None


def test_a_relaunch_asks_the_running_app_to_check_for_updates(monkeypatch):
    asked = []

    class _Done:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(req, timeout):
        asked.append((req.full_url, req.get_method(), timeout))
        return _Done()

    monkeypatch.setattr(main.urllib.request, "urlopen", urlopen)
    main.ask_for_update_check(8799)
    assert asked == [
        ("http://127.0.0.1:8799/api/updates/check", "POST", main.UPDATE_ASK_TIMEOUT)
    ]


def test_a_relaunch_shrugs_off_an_app_that_cannot_answer(monkeypatch):
    def urlopen(req, timeout):
        del req, timeout
        raise OSError(
            "refused"
        )  # an older app without the route answers 404 (also OSError)

    monkeypatch.setattr(main.urllib.request, "urlopen", urlopen)
    main.ask_for_update_check(8799)  # no exception
