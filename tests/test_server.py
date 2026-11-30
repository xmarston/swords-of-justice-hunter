"""The web routes: the request guard, body handling, settings validation and the clips."""

from __future__ import annotations

import json
import types
from typing import Any

import pytest

from sojhunter import __version__, i18n
from sojhunter import settings as cfg
from sojhunter.app import server
from sojhunter.i18n import t

LOCAL = "127.0.0.1:8765"
ORIGIN = "http://127.0.0.1:8765"


def post(client: Any, path: str, body: Any = None, **kw: Any) -> Any:
    return client.post(path, json=body, base_url=ORIGIN, **kw)


# ---------------------------------------------------------------------- the guard
@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "LOCALHOST:8765"])
def test_local_hosts_pass(client, host):
    assert client.get("/api/state", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example:8765",  # DNS rebinding: the name is the attacker's
        "evil.example",
        "127.0.0.1:9999",  # another port
        "127.0.0.1",  # port 80
        "127.0.0.1:8765@evil.example",
        "user@127.0.0.1:8765",
        "[::1]:8765",
        "",
        "192.168.1.50:8765",  # the LAN address while the LAN option is off
    ],
)
def test_foreign_hosts_are_refused(client, fake_app, host):
    r = client.get("/api/state", headers={"Host": host})
    assert r.status_code == 403
    assert "polled" not in fake_app.calls


def test_lan_address_needs_the_lan_option(client, fake_app, monkeypatch):
    monkeypatch.setattr(server, "lan_ip", lambda: "192.168.1.50")
    host = {"Host": "192.168.1.50:8765"}
    assert client.get("/api/state", headers=host).status_code == 403
    fake_app.settings["lan"] = True
    assert client.get("/api/state", headers=host).status_code == 200
    assert (
        client.get("/api/state", headers={"Host": "192.168.1.51:8765"}).status_code
        == 403
    )


def test_origin_must_match_the_host(client, fake_app):
    ok = client.post("/api/stop", headers={"Host": LOCAL, "Origin": ORIGIN})
    assert ok.status_code == 200
    assert fake_app.calls == ["stop"]
    for origin in (
        "https://evil.example",
        "http://127.0.0.1:9999",
        "null",
        "http://localhost:8765",
    ):
        r = client.post("/api/stop", headers={"Host": LOCAL, "Origin": origin})
        assert r.status_code == 403, origin
    assert fake_app.calls == ["stop"]  # nothing else got through


def test_a_bare_app_is_not_held_to_a_port():
    web = server.make_server(types.SimpleNamespace()).test_client()  # type: ignore[arg-type]
    assert web.get("/api/near-misses").status_code == 200  # Host: localhost
    assert (
        web.get("/api/near-misses", base_url="http://evil.example").status_code == 403
    )


# ---------------------------------------------------------------------- bodies
def test_bye_beacon_needs_no_json(client, fake_app):
    r = client.post("/api/bye", base_url=ORIGIN, headers={"Origin": ORIGIN}, data=b"")
    assert r.status_code == 204
    assert fake_app.calls == ["bye"]


def test_body_less_posts_work(client, fake_app):
    assert client.post("/api/stop", base_url=ORIGIN).status_code == 200
    assert client.post("/api/start", base_url=ORIGIN).status_code == 200
    assert fake_app.calls == ["stop", "start"]


def test_start_conflict_is_a_409(client, fake_app):
    fake_app.start_result = (False, "Already hunting.")
    r = client.post("/api/start", base_url=ORIGIN)
    assert r.status_code == 409
    assert r.get_json() == {"ok": False, "message": "Already hunting."}
    fake_app.start_result = (True, "ok")
    r = client.post("/api/start", base_url=ORIGIN)
    assert (r.status_code, r.get_json()) == (200, {"ok": True, "message": "ok"})


@pytest.mark.parametrize(
    "path",
    [
        "/api/settings",
        "/api/press",
        "/api/catch",
        "/api/profiles",
        "/api/profiles/select",
    ],
)
@pytest.mark.parametrize("body", ["[1, 2]", '"text"', "3", "null", "{broken", ""])
def test_non_object_bodies_are_a_400(client, fake_app, path, body):
    r = client.post(path, data=body, base_url=ORIGIN, content_type="application/json")
    assert r.status_code == 400
    assert r.get_json() == {"ok": False, "message": t("settings.bad_body")}
    assert fake_app.calls == []


def test_the_body_is_read_without_a_json_content_type(client, fake_app):
    r = client.post(
        "/api/press", data='{"key": "A"}', base_url=ORIGIN, content_type="text/plain"
    )
    assert r.status_code == 200
    assert fake_app.calls == [("press", "A")]


def test_catch_passes_the_action_and_the_answer(client, fake_app):
    r = client.post("/api/catch", json={"action": "open"}, base_url=ORIGIN)
    assert r.status_code == 409
    assert r.get_json() == {"ok": False, "message": "refused"}
    assert fake_app.calls == [("catch", "open")]


# ---------------------------------------------------------------------- clips
def test_clips_only_plain_mp4_files(client, data_dir):
    clips = data_dir / "clips"
    clips.mkdir(parents=True)
    (clips / "a.mp4").write_bytes(b"video")
    (clips / "notes.txt").write_bytes(b"secret")
    (clips / "dir.mp4").mkdir()
    (data_dir / "settings.mp4").write_bytes(b"outside")
    with client.get("/clips/a.mp4", base_url=ORIGIN) as r:
        assert (r.status_code, r.data, r.mimetype) == (200, b"video", "video/mp4")
    for name in (
        "notes.txt",
        "missing.mp4",
        "dir.mp4",
        "..%5Csettings.mp4",
        "..%2Fsettings.mp4",
        "%2e%2e/settings.mp4",
        "../settings.mp4",
        "a.mp4%00.txt",
        "C%3A%5Cwindows%5Cwin.mp4",
    ):
        assert client.get(f"/clips/{name}", base_url=ORIGIN).status_code == 404, name


# ---------------------------------------------------------------------- settings (a real App)
@pytest.fixture
def web(app):
    return server.make_server(app).test_client()


def save(web: Any, body: Any) -> Any:
    return post(web, "/api/settings", body)


def saved() -> dict[str, Any]:
    return json.loads(cfg.PATH.read_text(encoding="utf-8"))


def test_valid_changes_are_saved(web, app):
    r = save(
        web,
        {
            "camp_slot": 4,
            "beep": False,
            "max_encounters": "120",
            "discord_summary_hours": "6",
        },
    )
    assert (r.status_code, r.get_json()) == (200, {"ok": True})
    assert app.settings["camp_slot"] == 4
    assert app.settings["beep"] is False
    assert saved()["max_encounters"] == 120
    assert saved()["discord_summary_hours"] == 6
    assert set(saved()) == set(cfg.DEFAULTS)


@pytest.mark.parametrize("slot", [-1, 10, "x", None, 2.5e30, True, [], "9.5"])
def test_camp_slot_out_of_range(web, app, slot):
    r = save(web, {"camp_slot": slot})
    assert r.status_code == 400
    assert r.get_json() == {"ok": False, "message": t("settings.camp_range")}
    assert app.settings["camp_slot"] == cfg.DEFAULTS["camp_slot"]


@pytest.mark.parametrize(("slot", "expected"), [(0, 0), (9, 9), ("5", 5), (3.0, 3)])
def test_camp_slot_accepted(web, app, slot, expected):
    assert save(web, {"camp_slot": slot}).status_code == 200
    assert app.settings["camp_slot"] == expected


@pytest.mark.parametrize(
    ("lang", "low", "high"), [("en", "0.3", "0.95"), ("es", "0,3", "0,95")]
)
@pytest.mark.parametrize("value", [0.1, 1.0, "abc", None, float("nan"), "", True])
def test_near_miss_range_message_per_language(web, lang, low, high, value):
    i18n.set_language(lang)
    r = save(web, {"near_miss_at": value})
    assert r.status_code == 400
    message = r.get_json()["message"]
    assert message == t("settings.near_miss_range", low=low, high=high)
    assert low in message
    assert high in message


@pytest.mark.parametrize(
    ("value", "expected"), [(0.3, 0.3), ("0.95", 0.95), (0.8123, 0.81), (1, None)]
)
def test_near_miss_value(web, app, value, expected):
    r = save(web, {"near_miss_at": value})
    if expected is None:
        assert r.status_code == 400
    else:
        assert r.status_code == 200
        assert app.settings["near_miss_at"] == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", None),
        (None, None),
        ("0", None),
        (-5, None),
        ("abc", None),
        ("12", 12),
        (7, 7),
        (True, None),
    ],
)
def test_max_encounters(web, app, value, expected):
    assert save(web, {"max_encounters": value}).status_code == 200
    assert app.settings["max_encounters"] == expected


@pytest.mark.parametrize("hours", [0, 2, "junk", None, True, 24])
def test_summary_hours_must_be_a_choice(web, app, hours):
    r = save(web, {"discord_summary_hours": hours})
    assert r.status_code == 400
    assert app.settings["discord_summary_hours"] == 3


@pytest.mark.parametrize(
    "flag",
    [
        "beep",
        "save_clip",
        "switch_capture",
        "lan",
        "setup_done",
        "near_miss_clips",
        "check_updates",
        "discord_problems",
        "discord_near",
        "discord_summary",
    ],
)
@pytest.mark.parametrize("value", ["false", "true", "", 0, 1, None, []])
def test_flags_must_be_booleans(web, app, flag, value):
    before = dict(app.settings)
    r = save(web, {flag: value})
    assert r.status_code == 400
    assert r.get_json() == {"ok": False, "message": t("settings.bad_value", name=flag)}
    assert app.settings == before


def test_webhook(web, app):
    good = cfg.WEBHOOK_PREFIX + "abc/def"
    assert save(web, {"discord_webhook": f"  {good}  "}).status_code == 200
    assert app.settings["discord_webhook"] == good
    for bad in (
        "https://example.org/hook",
        "http://discord.com/api/webhooks/x",
        "discord",
    ):
        r = save(web, {"discord_webhook": bad})
        assert r.status_code == 400
        assert r.get_json()["message"] == t("settings.bad_webhook")
    assert app.settings["discord_webhook"] == good  # a bad one changes nothing
    assert save(web, {"discord_webhook": 5}).status_code == 400
    assert save(web, {"discord_webhook": "  "}).status_code == 200
    assert app.settings["discord_webhook"] == ""


def test_language(web, app):
    assert save(web, {"language": "es"}).status_code == 200
    assert i18n.language() == "es"
    assert app.settings["language"] == "es"
    assert save(web, {"language": "en"}).status_code == 200
    assert i18n.language() == "en"
    for bad in ("fr", 3, None, ["es"]):
        r = save(web, {"language": bad})
        assert r.status_code == 400
        assert r.get_json()["message"] == t("settings.bad_language")
    assert app.settings["language"] == "en"


@pytest.mark.usefixtures("running")
def test_port_and_capture_are_ignored_while_running(web, app):
    assert (
        save(
            web, {"port": "COM9", "capture": "Card", "camp_slot": 2, "beep": False}
        ).status_code
        == 200
    )
    assert app.settings["port"] == ""
    assert app.settings["capture"] == ""
    assert app.settings["camp_slot"] == cfg.DEFAULTS["camp_slot"]
    assert app.settings["beep"] is False  # the rest still applies


def test_port_and_capture_apply_when_stopped(web, app, monkeypatch):
    restarts: list[int] = []
    monkeypatch.setattr(app, "restart_capture", lambda: restarts.append(1))
    assert save(web, {"port": "COM9", "capture": "Card"}).status_code == 200
    assert (app.settings["port"], app.settings["capture"]) == ("COM9", "Card")
    assert save(web, {"port": 5}).status_code == 400


def test_unknown_keys_are_dropped(web):
    assert save(web, {"evil": 1, "profile": "x", "beep": False}).status_code == 200
    assert "evil" not in saved()
    assert saved()["beep"] is False


def test_a_bad_value_changes_nothing(web, app):
    r = save(web, {"beep": False, "camp_slot": 99})
    assert r.status_code == 400
    assert app.settings["beep"] is True  # not even the valid part


# ---------------------------------------------------------------------- state
def test_state_never_holds_the_webhook(web):
    hook = cfg.WEBHOOK_PREFIX + "secret-token-abcdef"
    assert save(web, {"discord_webhook": hook}).status_code == 200
    body = web.get("/api/state", base_url=ORIGIN).get_data(as_text=True)
    assert "secret-token" not in body
    assert hook not in body
    s = json.loads(body)["settings"]
    assert "discord_webhook" not in s
    assert s["discord_set"] is True
    assert s["discord_hint"] == "…abcdef"


def test_state_keys(web):
    d = web.get("/api/state", base_url=ORIGIN).get_json()
    assert set(d) == {
        "running", "phase", "screen", "encounters", "profile", "calibration", "session",
        "rate", "last_stop", "controller_ok", "pad", "capture_ok", "capture_error",
        "recent", "settings", "lan_url", "update", "catch", "catch_ball", "version",
        "update_job", "self_update", "update_blocked",
    }  # fmt: skip
    assert set(d["settings"]) == (set(cfg.DEFAULTS) - {"discord_webhook"}) | {
        "discord_set",
        "discord_hint",
    }
    assert d["running"] is False
    assert d["lan_url"] is None
    assert d["rate"] == "—"


@pytest.mark.usefixtures("running")
def test_state_while_running_shows_the_port_in_use(web, app):
    app.settings["port"] = "COM5"
    d = web.get("/api/state", base_url=ORIGIN).get_json()
    assert d["running"] is True
    assert d["pad"] == {
        "level": "ok",
        "text": t("pad.in_use", port="COM5"),
        "port": "COM5",
    }


def test_state_marks_the_window_as_seen(web, app):
    app.last_seen = 0.0
    web.get("/api/state", base_url=ORIGIN)
    assert app.last_seen > 0.0


def test_the_page_asks_for_its_files_with_the_version(client):
    r = client.get("/", base_url=ORIGIN)
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert server.VERSION_MARK not in page
    for url in ("/ui/icon.png", "/favicon.ico", "/ui/app.css", "/ui/app.js"):
        assert f"{url}?v={__version__}" in page
    for url in (f"/ui/icon.png?v={__version__}", f"/favicon.ico?v={__version__}"):
        with client.get(url, base_url=ORIGIN) as icon:
            assert icon.status_code == 200


# ---------------------------------------------------------------------- update check
def test_a_relaunch_asks_for_an_update_check(web, app):
    with post(web, "/api/updates/check") as r:
        assert (r.status_code, r.get_json()) == (200, {"ok": True, "checking": True})
    assert app.updates._wake.is_set()


def test_the_update_check_route_refuses_other_sites(web, app):
    r = web.post(
        "/api/updates/check",
        base_url=ORIGIN,
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    assert not app.updates._wake.is_set()
