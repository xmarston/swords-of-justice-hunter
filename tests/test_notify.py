"""Discord messages, with urllib and ffmpeg replaced by fakes (nothing goes on the network)."""

from __future__ import annotations

import http.client
import json
import logging
import pathlib
import subprocess
import urllib.error
import urllib.request

import pytest

from sojhunter import APP_NAME, notify
from sojhunter.settings import WEBHOOK_PREFIX

HOOK = WEBHOOK_PREFIX + "test/token"


class FakeResponse:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def posted(monkeypatch):
    """Every Request the code tries to send, as (request, timeout)."""
    calls: list[tuple[urllib.request.Request, float]] = []

    def fake_urlopen(req, timeout):
        calls.append((req, timeout))
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls


@pytest.fixture
def sync_threads(monkeypatch):
    """Run the background thread of send() right where it starts."""

    class Inline:
        def __init__(self, target, **_kw):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(notify.threading, "Thread", Inline)


def body_of(req) -> dict:
    return json.loads(req.data)


def test_embed_payload(posted):
    ok, info = notify.send(HOOK, "Title", "Text", "error", wait=True)
    assert (ok, info) == (True, "HTTP 204")
    ((req, timeout),) = posted
    assert req.full_url == HOOK
    assert req.get_method() == "POST"
    assert req.get_header("Content-type") == "application/json"
    assert req.get_header("User-agent") == notify.USER_AGENT
    assert timeout == notify.POST_TIMEOUT
    payload = body_of(req)
    assert payload["username"] == APP_NAME
    assert payload["embeds"] == [
        {"title": "Title", "description": "Text", "color": notify.COLOURS["error"]}
    ]
    assert "content" not in payload


def test_mention_and_unknown_kind(posted):
    notify.send(HOOK, "T", kind="nonsense", mention=True, wait=True)
    payload = body_of(posted[0][0])
    assert payload["content"] == "@here"
    assert payload["allowed_mentions"] == {"parse": ["everyone"]}
    assert payload["embeds"][0]["color"] == notify.COLOURS["info"]


def test_long_text_is_cut(posted):
    notify.send(HOOK, "T", "x" * 6000, wait=True)
    assert (
        len(body_of(posted[0][0])["embeds"][0]["description"]) == notify.EMBED_TEXT_MAX
    )


@pytest.mark.parametrize(
    "hook",
    ["", "https://example.org/x", "http://discord.com/api/webhooks/x", "discord"],
)
def test_only_discord_webhooks_are_posted_to(posted, hook):
    assert notify.send(hook, "T", wait=True) == (False, "no webhook")
    assert notify.send(hook, "T") is None
    assert posted == []


def test_image_goes_as_multipart_and_is_named_in_the_embed(posted):
    notify.send(HOOK, "T", image=b"JPEGDATA", wait=True)
    req = posted[0][0]
    ctype = req.get_header("Content-type")
    assert ctype.startswith("multipart/form-data; boundary=")
    assert b'filename="pantalla.jpg"' in req.data
    assert b"JPEGDATA" in req.data
    assert b"attachment://pantalla.jpg" in req.data


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("no route"),
        urllib.error.HTTPError(HOOK, 404, "Not Found", {}, None),
        TimeoutError("timed out"),
        http.client.RemoteDisconnected("closed"),
        ValueError("bad url"),
    ],
)
def test_network_errors_become_a_result(monkeypatch, error):
    def fail(*_args, **_kw):
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    ok, info = notify.send(HOOK, "T", wait=True)
    assert ok is False
    assert info


@pytest.mark.usefixtures("sync_threads")
def test_fire_and_forget_returns_at_once(posted):
    assert notify.send(HOOK, "T") is None
    assert len(posted) == 1


@pytest.mark.usefixtures("sync_threads")
def test_a_failed_post_is_only_logged(monkeypatch, caplog):
    def fail(*_args, **_kw):
        raise OSError("down")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with caplog.at_level(logging.WARNING, logger="sojhunter.notify"):
        assert notify.send(HOOK, "Title") is None
    assert "down" in caplog.text


# ---------------------------------------------------------------------- video
def test_small_clip_follows_in_a_second_message(posted, tmp_path):
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"VIDEO")
    notify.send(HOOK, "T", video=str(clip), wait=True)
    assert len(posted) == 2
    req, timeout = posted[1]
    assert timeout == notify.VIDEO_POST_TIMEOUT
    assert b'filename="a.mp4"' in req.data
    assert b"VIDEO" in req.data


def test_missing_clip_is_a_warning(posted, caplog, tmp_path):
    with caplog.at_level(logging.WARNING, logger="sojhunter.notify"):
        assert (
            notify.send(HOOK, "T", video=str(tmp_path / "gone.mp4"), wait=True)[0]
            is True
        )
    assert len(posted) == 1
    assert "clip missing" in caplog.text


def test_big_clip_is_shrunk_with_a_timeout(posted, tmp_path, monkeypatch):
    clip = tmp_path / "big.mp4"
    clip.write_bytes(b"x" * 100)
    monkeypatch.setattr(notify, "DISCORD_MAX", 50)
    monkeypatch.setattr(notify, "ffmpeg", lambda: "ffmpeg-fake")
    runs: list[dict] = []

    def fake_run(cmd, **kw):
        runs.append({"cmd": cmd, **kw})
        pathlib.Path(cmd[-1]).write_bytes(b"small")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    notify.send(HOOK, "T", video=str(clip), wait=True)
    assert runs[0]["timeout"] == notify.FFMPEG_TIMEOUT
    assert runs[0]["cmd"][0] == "ffmpeg-fake"
    assert b'filename="big-discord.mp4"' in posted[1][0].data


@pytest.mark.parametrize("failure", ["code", "timeout", "missing"])
def test_shrink_failures_send_no_video(posted, tmp_path, monkeypatch, failure):
    clip = tmp_path / "big.mp4"
    clip.write_bytes(b"x" * 100)
    monkeypatch.setattr(notify, "DISCORD_MAX", 50)

    def fake_run(cmd, **kw):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        if failure == "missing":
            raise FileNotFoundError("ffmpeg")
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    assert notify.send(HOOK, "T", video=str(clip), wait=True)[0] is True
    assert len(posted) == 1  # the alert itself still went out
    assert not (tmp_path / "big-discord.mp4").exists()
