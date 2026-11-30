"""settings.json: loading, atomic saving, and the checks on a change from the UI."""

from __future__ import annotations

import json
import logging

import pytest

from sojhunter import i18n
from sojhunter import settings as cfg
from sojhunter.i18n import t


def test_missing_file_gives_the_defaults():
    assert cfg.load() == cfg.DEFAULTS


def test_save_load_roundtrip():
    new = {
        **cfg.DEFAULTS,
        "port": "COM5",
        "camp_slot": 3,
        "max_encounters": 40,
        "near_miss_at": 0.9,
    }
    written = cfg.save(new)
    assert written == new
    assert cfg.load() == new
    assert json.loads(cfg.PATH.read_text(encoding="utf-8")) == new


def test_save_drops_unknown_keys_and_fills_defaults():
    written = cfg.save({"port": "COM1", "evil": 1})
    assert written == {**cfg.DEFAULTS, "port": "COM1"}
    assert "evil" not in json.loads(cfg.PATH.read_text(encoding="utf-8"))


def test_existing_files_keep_loading():
    """A file written by an older version: some keys missing, one extra."""
    old = {"port": "COM5", "capture": "Cam", "camp_slot": 9, "retired": True}
    cfg.PATH.parent.mkdir(parents=True)
    cfg.PATH.write_text(json.dumps(old), encoding="utf-8")
    loaded = cfg.load()
    assert loaded["port"] == "COM5"
    assert loaded["capture"] == "Cam"
    assert loaded["near_miss_at"] == cfg.DEFAULTS["near_miss_at"]
    assert "retired" not in loaded


def test_save_leaves_no_temporary_file():
    cfg.save({"port": "COM1"})
    assert [p.name for p in cfg.PATH.parent.iterdir()] == ["settings.json"]


def test_a_failed_save_keeps_the_old_file(monkeypatch):
    cfg.save({"port": "COM1"})

    def boom(*_args, **_kw):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(type(cfg.PATH), "replace", boom)
        with pytest.raises(OSError, match="disk full"):
            cfg.save({"port": "COM2"})
    assert cfg.load()["port"] == "COM1"
    assert [p.name for p in cfg.PATH.parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize("content", ["{broken", "", "[1, 2]", "null", '"text"'])
def test_corrupt_file_is_logged_and_defaults_used(caplog, content):
    cfg.PATH.parent.mkdir(parents=True)
    cfg.PATH.write_text(content, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="sojhunter.settings"):
        assert cfg.load() == cfg.DEFAULTS
    assert "settings.json" in caplog.text


def test_wrongly_typed_values_fall_back_one_by_one(caplog):
    cfg.PATH.parent.mkdir(parents=True)
    bad = {
        "port": "COM5",
        "beep": "false",
        "camp_slot": 42,
        "max_encounters": "x",
        "near_miss_at": True,
    }
    cfg.PATH.write_text(json.dumps(bad), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="sojhunter.settings"):
        loaded = cfg.load()
    assert loaded["port"] == "COM5"
    assert loaded["beep"] is True
    assert loaded["camp_slot"] == 9
    assert loaded["max_encounters"] is None
    assert loaded["near_miss_at"] == 0.8
    assert "beep" in caplog.text


def test_near_miss_at_function():
    lo, hi = cfg.NEAR_MISS_RANGE
    assert cfg.near_miss_at({"near_miss_clips": False, "near_miss_at": 0.8}) is None
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 0.8}) == 0.8
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 0.0}) == lo
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": 5}) == hi
    assert cfg.near_miss_at({"near_miss_clips": True, "near_miss_at": "x"}) == 0.8
    assert cfg.near_miss_at({"near_miss_clips": True}) == 0.8


# ---------------------------------------------------------------------- apply_patch
def patch(body, *, running=False, current=None):
    return cfg.apply_patch(current or cfg.load(), body, running=running)


def test_patch_changes_a_copy():
    current = cfg.load()
    new, error = patch({"beep": False})
    assert error is None
    assert new["beep"] is False
    assert current["beep"] is True


@pytest.mark.parametrize("body", [[], "x", 1, None, 1.5])
def test_patch_rejects_non_dicts(body):
    current = cfg.load()
    new, error = patch(body, current=current)
    assert error == t("settings.bad_body")
    assert new is current


def test_patch_error_returns_current_unchanged():
    current = cfg.load()
    new, error = patch({"beep": False, "camp_slot": 11}, current=current)
    assert error == t("settings.camp_range")
    assert new is current


def test_patch_running_locks_port_capture_and_slot():
    new, error = patch(
        {"port": "COM3", "capture": "C", "camp_slot": 99, "lan": True}, running=True
    )
    assert error is None  # the out-of-range slot is ignored, not checked
    assert (new["port"], new["capture"], new["camp_slot"]) == ("", "", 9)
    assert new["lan"] is True


def test_patch_message_follows_the_language():
    i18n.set_language("es")
    _, error = patch({"near_miss_at": 2})
    assert error is not None
    assert "0,3" in error
    assert "0,95" in error
    i18n.set_language("en")
    _, error = patch({"near_miss_at": 2})
    assert error is not None
    assert "0.3" in error
    assert "0.95" in error


def test_patch_text_values_must_be_text():
    _, error = patch({"capture": ["x"]})
    assert error == t("settings.bad_value", name="capture")


def test_patch_empty_changes_nothing():
    current = cfg.load()
    new, error = patch({}, current=current)
    assert error is None
    assert new == current


def test_patch_update_settings():
    new, error = patch({"check_updates": False, "update_dismissed": "0.4.0"})
    assert error is None
    assert (new["check_updates"], new["update_dismissed"]) == (False, "0.4.0")
    _, error = patch({"update_dismissed": "x" * 50})
    assert error == t("settings.bad_value", name="update_dismissed")
    _, error = patch({"update_dismissed": 4})
    assert error == t("settings.bad_value", name="update_dismissed")


@pytest.mark.parametrize(("every", "summary"), [(50, True), (0, False), ("x", False)])
def test_the_old_progress_alert_becomes_the_summary(every, summary):
    cfg.PATH.parent.mkdir(parents=True)
    cfg.PATH.write_text(json.dumps({"discord_every": every}), encoding="utf-8")
    loaded = cfg.load()
    assert loaded["discord_summary"] is summary
    assert "discord_every" not in loaded


def test_a_chosen_summary_setting_wins_over_the_old_one():
    cfg.PATH.parent.mkdir(parents=True)
    old = {"discord_every": 50, "discord_summary": False}
    cfg.PATH.write_text(json.dumps(old), encoding="utf-8")
    assert cfg.load()["discord_summary"] is False
