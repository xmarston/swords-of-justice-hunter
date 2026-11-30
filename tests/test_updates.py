"""The new-version check: what counts as a newer release, and the checker's on/off switch."""

from __future__ import annotations

import io
import json
import urllib.request

import pytest

from sojhunter import updates


@pytest.mark.parametrize(
    ("tag", "parsed"),
    [
        ("v0.4.0", (0, 4, 0)),
        ("1.2.3", (1, 2, 3)),
        (" v10.0.1 ", (10, 0, 1)),
        ("v0.4", None),
        ("v0.4.0-beta", None),
        ("latest", None),
        ("", None),
        (None, None),
        (4, None),
    ],
)
def test_parse_version(tag, parsed):
    assert updates.parse_version(tag) == parsed


def test_a_newer_tag_gives_links_built_here():
    info = updates.newer_release("v0.10.0", current="0.9.2")
    assert info == {
        "version": "0.10.0",
        "current": "0.9.2",
        "url": f"https://github.com/{updates.REPO}/releases/tag/v0.10.0",
        "download": f"https://github.com/{updates.REPO}/releases/download/v0.10.0/"
        "SwordsOfJusticeHunter-0.10.0-win64.zip",
    }


@pytest.mark.parametrize("tag", ["v0.3.0", "v0.2.9", "nonsense", None])
def test_the_same_older_or_odd_tag_is_no_update(tag):
    assert updates.newer_release(tag, current="0.3.0") is None


def test_the_check_respects_the_setting():
    enabled = [False]
    calls = []

    def fetch():
        calls.append(1)
        return "v99.0.0"

    checker = updates.UpdateChecker(lambda: enabled[0], fetch)
    assert checker.check() is False
    assert calls == []
    assert checker.latest is None

    enabled[0] = True
    assert checker.check() is True
    assert checker.latest is not None
    assert checker.latest["version"] == "99.0.0"

    enabled[0] = False
    checker.check()
    assert checker.latest is None


def test_a_failed_fetch_keeps_what_was_known():
    tags = iter(["v99.0.0", None])
    checker = updates.UpdateChecker(lambda: True, lambda: next(tags))
    assert checker.check() is True
    assert checker.check() is False
    assert checker.latest is not None


def test_a_recheck_wakes_the_checker_unless_github_was_just_asked():
    now = [1000.0]
    checker = updates.UpdateChecker(
        lambda: True, lambda: "v0.0.1", clock=lambda: now[0]
    )
    assert checker.recheck() is True  # never asked yet
    checker._wake.clear()

    checker.check()
    now[0] += updates.RECHECK_MIN - 1
    assert checker.recheck() is False
    assert not checker._wake.is_set()

    now[0] += 2
    assert checker.recheck() is True
    assert checker._wake.is_set()


def test_a_failed_check_also_counts_as_asking():
    now = [1000.0]
    checker = updates.UpdateChecker(lambda: True, lambda: None, clock=lambda: now[0])
    checker.check()
    assert checker.recheck() is False


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_reads_only_the_tag(monkeypatch):
    seen = {}

    def urlopen(req, timeout):
        seen["url"] = req.full_url
        seen["agent"] = req.get_header("User-agent")
        seen["timeout"] = timeout
        return _Response(json.dumps({"tag_name": "v1.0.0", "body": "x"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert updates.fetch_latest_tag() == "v1.0.0"
    assert seen["url"] == updates.LATEST_API
    assert seen["agent"].startswith("SwordsOfJusticeHunter/")


@pytest.mark.parametrize(
    "answer",
    [b"not json", b"[1, 2]", json.dumps({"tag_name": 5}).encode(), OSError("offline")],
)
def test_fetch_gives_none_when_github_answers_badly(monkeypatch, answer):
    def urlopen(req, timeout):
        del req, timeout
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert updates.fetch_latest_tag() is None
