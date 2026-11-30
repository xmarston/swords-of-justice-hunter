"""
Near-miss clips: normal encounters whose sparkle score came close to the stop threshold keep
a clip of their battle intro, saved in the background, at most NEAR_MISS_KEEP of them.
"""

import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest  # noqa: E402

from sojhunter import settings as cfg  # noqa: E402
from sojhunter.app import server  # noqa: E402
from sojhunter.hunt import runner  # noqa: E402
from sojhunter.hunt.profiles import Profile  # noqa: E402


def test_threshold_setting():
    assert cfg.DEFAULTS["near_miss_clips"] is True and cfg.DEFAULTS["near_miss_at"] == 0.8
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 0.8}) == 0.8
    assert cfg.near_miss_at({"near_miss_clips": False, "near_miss_at": 0.8}) is None
    # Out of range or broken values never make it save every encounter or none at all.
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 0.0}) == cfg.NEAR_MISS_RANGE[0]
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 5}) == cfg.NEAR_MISS_RANGE[1]
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": "x"}) == 0.8


def test_prune_keeps_the_newest(tmp_path):
    names = [f"202611{d:02d}-120000-near-miss-{d}-0.80.mp4" for d in range(1, 8)]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "20261101-000000-shiny.mp4").write_bytes(b"x")      # stop clips are never touched
    gone = runner.prune_near_misses(tmp_path, keep=3)
    assert sorted(p.name for p in gone) == names[:4]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["20261101-000000-shiny.mp4", *names[4:]]


class FakeCap:
    def __init__(self):
        self.since = None

    def frames_since(self, t0):
        self.since = t0
        return b"jpegs"


def _hunter(at):
    prof = Profile(id="t", name="t", timings={"to_dialog1": 1.5, "dialog1": 2.2, "gap": 0.4, "dialog2": 2.5})
    return runner.Hunter("COMX", prof, near_miss_at=at)


@pytest.mark.parametrize("at, flee, score, saved", [
    (0.8, True, 0.85, True),        # normal encounter that came close: keep it
    (0.8, True, 0.8, True),
    (0.8, True, 0.79, False),       # an ordinary score
    (0.8, False, 1.2, False),       # a stop saves its own clip
    (None, True, 0.95, False),      # turned off
])
def test_near_miss_decision(monkeypatch, at, flee, score, saved):
    started = []

    class FakeThread:
        def __init__(self, target, args, daemon):
            started.append(args)

        def start(self):
            pass

    monkeypatch.setattr(runner.threading, "Thread", FakeThread)
    cap = FakeCap()
    res = types.SimpleNamespace(flee=flee, max_sparkle=score)
    name = _hunter(at)._near_miss(cap, res, 1300, flash_t=100.0)
    assert (name is not None) == saved and bool(started) == saved
    if saved:
        assert name.endswith(f"-near-miss-1300-{score:.2f}.mp4")
        data, path = started[0]
        assert data == b"jpegs" and path.name == name
        assert cap.since == 100.0 - runner.NEAR_MISS_LEAD      # from just before the white flash


def test_clip_route_serves_only_clips(monkeypatch, tmp_path):
    (tmp_path / "a-near-miss-1-0.80.mp4").write_bytes(b"video")
    (tmp_path / "notes.txt").write_bytes(b"secret")
    monkeypatch.setattr(server, "CLIPS", tmp_path)
    web = server.make_server(types.SimpleNamespace()).test_client()
    r = web.get("/clips/a-near-miss-1-0.80.mp4")
    assert r.status_code == 200 and r.data == b"video" and r.mimetype == "video/mp4"
    assert web.get("/clips/notes.txt").status_code == 404
    assert web.get("/clips/missing.mp4").status_code == 404
    assert web.get("/clips/..%5Csettings.mp4").status_code == 404
