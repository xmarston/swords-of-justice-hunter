"""Near-miss clips.

Normal encounters whose sparkle score came close to the stop threshold keep a clip of their
battle intro, saved in the background, at most NEAR_MISS_KEEP of them.
"""

import types

import pytest

from sojhunter import settings as cfg
from sojhunter.app import server
from sojhunter.hunt import near_miss, runner
from sojhunter.hunt.profiles import Profile


def test_threshold_setting():
    assert cfg.DEFAULTS["near_miss_clips"] is True
    assert cfg.DEFAULTS["near_miss_at"] == 0.8
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 0.8}) == 0.8
    assert cfg.near_miss_at({"near_miss_clips": False, "near_miss_at": 0.8}) is None
    # Out of range or broken values never make it save every encounter or none at all.
    assert (
        cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 0.0})
        == cfg.NEAR_MISS_RANGE[0]
    )
    assert (
        cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 5})
        == cfg.NEAR_MISS_RANGE[1]
    )
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": "x"}) == 0.8


def test_prune_keeps_the_newest(tmp_path):
    names = [f"202611{d:02d}-120000-near-miss-{d}-0.80.mp4" for d in range(1, 8)]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "20261101-000000-shiny.mp4").write_bytes(
        b"x"
    )  # stop clips are never touched
    gone = runner.prune_near_misses(tmp_path, keep=3)
    assert sorted(p.name for p in gone) == names[:4]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "20261101-000000-shiny.mp4",
        *names[4:],
    ]


class FakeCap:
    def __init__(self):
        self.since = None

    def frames_since(self, t0):
        self.since = t0
        return b"jpegs"


def _hunter(at):
    prof = Profile(
        id="t",
        name="t",
        timings={"to_dialog1": 1.5, "dialog1": 2.2, "gap": 0.4, "dialog2": 2.5},
    )
    return runner.Hunter("COMX", prof, near_miss_at=at)


@pytest.mark.parametrize(
    ("at", "flee", "score", "saved"),
    [
        (0.8, True, 0.85, True),  # normal encounter that came close: keep it
        (0.8, True, 0.8, True),
        (0.8, True, 0.79, False),  # an ordinary score
        (0.8, False, 1.2, False),  # a stop saves its own clip
        (None, True, 0.95, False),  # turned off
    ],
)
def test_near_miss_decision(monkeypatch, at, flee, score, saved):
    started = []

    class FakeThread:
        def __init__(self, target, args, daemon, name):
            assert target is near_miss.save_near_miss
            assert daemon is True
            assert name == "near-miss-save"
            started.append(args)

        def start(self):
            pass

    monkeypatch.setattr(near_miss.threading, "Thread", FakeThread)
    cap = FakeCap()
    res = types.SimpleNamespace(flee=flee, max_sparkle=score)
    name = _hunter(at)._near_miss(cap, res, 1300, flash_t=100.0)
    assert (name is not None) == saved
    assert bool(started) == saved
    if saved:
        assert name.endswith(f"-near-miss-1300-{score:.2f}.mp4")
        data, path = started[0]
        assert data == b"jpegs"
        assert path.name == name
        assert (
            cap.since == 100.0 - runner.NEAR_MISS_LEAD
        )  # from just before the white flash


def test_clip_route_serves_only_clips(monkeypatch, tmp_path):
    (tmp_path / "a-near-miss-1-0.80.mp4").write_bytes(b"video")
    (tmp_path / "notes.txt").write_bytes(b"secret")
    monkeypatch.setattr(server, "CLIPS", tmp_path)
    web = server.make_server(types.SimpleNamespace()).test_client()
    with web.get("/clips/a-near-miss-1-0.80.mp4") as r:  # closes the file it streams
        assert r.status_code == 200
        assert r.data == b"video"
        assert r.mimetype == "video/mp4"
    assert web.get("/clips/notes.txt").status_code == 404
    assert web.get("/clips/missing.mp4").status_code == 404
    assert web.get("/clips/..%5Csettings.mp4").status_code == 404


def test_list_newest_first_and_only_finished(tmp_path):
    for n in (
        "20261130-101512-near-miss-1295-0.82.mp4",
        "20261130-093400-near-miss-1207-0.85.mp4",
        "20261130-101600-near-miss-1300-0.90.partial.mp4",
        "20261130-005504-shiny.mp4",
    ):
        (tmp_path / n).write_bytes(b"x")
    clips = runner.list_near_misses(tmp_path)
    assert [c["n"] for c in clips] == [1295, 1207]
    assert clips[0] == {
        "name": "20261130-101512-near-miss-1295-0.82.mp4",
        "n": 1295,
        "score": 0.82,
        "time": "2026-11-30T10:15:12",
    }


def test_save_writes_under_a_partial_name_first(monkeypatch, tmp_path):
    seen = []

    def fake_encode(data, path, background=False):
        seen.append((path.name, background))
        path.write_bytes(data)
        return True

    monkeypatch.setattr(near_miss, "encode_clip", fake_encode)
    final = tmp_path / "20261130-101512-near-miss-1295-0.82.mp4"
    runner._save_near_miss(b"video", final)
    assert seen == [("20261130-101512-near-miss-1295-0.82.partial.mp4", True)]
    assert [p.name for p in tmp_path.iterdir()] == [final.name]
    assert final.read_bytes() == b"video"


def test_failed_save_leaves_nothing(monkeypatch, tmp_path):
    def fake_encode(_data, path, background=False):  # noqa: ARG001 - signature of encode_clip
        path.write_bytes(b"half")
        return False

    monkeypatch.setattr(near_miss, "encode_clip", fake_encode)
    runner._save_near_miss(
        b"video", tmp_path / "20261130-101512-near-miss-1295-0.82.mp4"
    )
    assert list(tmp_path.iterdir()) == []


def test_list_route(monkeypatch, tmp_path):
    (tmp_path / "20261130-101512-near-miss-1295-0.82.mp4").write_bytes(b"x")
    monkeypatch.setattr(server, "CLIPS", tmp_path)
    d = (
        server.make_server(types.SimpleNamespace())
        .test_client()
        .get("/api/near-misses")
        .get_json()
    )
    assert d["keep"] == runner.NEAR_MISS_KEEP
    assert [c["n"] for c in d["clips"]] == [1295]


def test_remove_partials_only_touches_unfinished_clips(tmp_path):
    stale = tmp_path / "20261130-101600-near-miss-1300-0.90.partial.mp4"
    stale.write_bytes(b"half")
    keep = [
        tmp_path / "20261130-101512-near-miss-1295-0.82.mp4",
        tmp_path / "20261130-005504-shiny.mp4",
    ]
    for f in keep:
        f.write_bytes(b"x")
    assert near_miss.remove_partials(tmp_path) == [stale]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(f.name for f in keep)


def test_start_save_uses_a_named_daemon_thread(monkeypatch, tmp_path):
    names = []

    def fake_encode(data, path, background=False):  # noqa: ARG001 - signature of encode_clip
        names.append(near_miss.threading.current_thread().name)
        path.write_bytes(data)
        return True

    monkeypatch.setattr(near_miss, "encode_clip", fake_encode)
    final = tmp_path / "20261130-101512-near-miss-1295-0.82.mp4"
    thread = near_miss.start_save(b"video", final)
    thread.join(5)
    assert not thread.is_alive()
    assert thread.daemon
    assert thread.name == "near-miss-save"
    assert names == ["near-miss-save"]
    assert final.read_bytes() == b"video"


def test_a_save_prunes_the_oldest_clips(monkeypatch, tmp_path):
    def fake_encode(data, path, background=False):  # noqa: ARG001 - signature of encode_clip
        path.write_bytes(data)
        return True

    monkeypatch.setattr(near_miss, "encode_clip", fake_encode)
    for d in range(1, 29):
        (tmp_path / f"202610{d:02d}-120000-near-miss-{d}-0.80.mp4").write_bytes(b"x")
    for n in range(3):
        near_miss.save_near_miss(
            b"v", tmp_path / f"20261130-10150{n}-near-miss-{n}-0.90.mp4"
        )
    left = sorted(p.name for p in tmp_path.iterdir())
    assert len(left) == near_miss.NEAR_MISS_KEEP
    assert "20261001-120000-near-miss-1-0.80.mp4" not in left  # the oldest went first
    assert "20261130-101502-near-miss-2-0.90.mp4" in left


def test_unlistable_names_are_ignored(tmp_path):
    (tmp_path / "x-near-miss-notes.mp4").write_bytes(b"x")
    assert near_miss.list_near_misses(tmp_path) == []
    assert near_miss.prune_near_misses(tmp_path, keep=1) == []
