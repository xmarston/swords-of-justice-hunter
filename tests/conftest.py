"""Shared fixtures: every test works on a temporary data folder, never on the real one."""

from __future__ import annotations

import threading
import types
from typing import TYPE_CHECKING, Any

import pytest

from sojhunter import i18n, selfupdate
from sojhunter import settings as cfg
from sojhunter.app import pad as padcheck
from sojhunter.app import server, state
from sojhunter.hunt import profiles

if TYPE_CHECKING:
    import pathlib

LOCAL = "http://127.0.0.1:8765"  # the origin the UI is served from


@pytest.fixture(autouse=True)
def data_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Point settings, history, profiles and clips at tmp_path; English as the language."""
    data = tmp_path / "data"
    monkeypatch.setattr(cfg, "PATH", data / "settings.json")
    monkeypatch.setattr(state, "HISTORY", data / "encounters.jsonl")
    monkeypatch.setattr(profiles, "DIR", data / "profiles")
    monkeypatch.setattr(profiles, "LEGACY_STATS", data / "stats.json")
    monkeypatch.setattr(server, "CLIPS", data / "clips")
    monkeypatch.setattr(selfupdate, "DATA", data)
    monkeypatch.setattr(selfupdate, "HOME", tmp_path)
    monkeypatch.setattr(i18n._active, "code", "en")
    return data


class FakeApp:
    """What the routes need of App, recording the calls instead of doing them."""

    http_port = 8765

    def __init__(self) -> None:
        self.settings: dict[str, Any] = dict(cfg.DEFAULTS)
        self.running = False
        self.calls: list[Any] = []
        self.start_result = (True, "ok")
        self.cap = None
        self.cap_error = None

    def window_polled(self) -> None:
        self.calls.append("polled")

    def window_said_bye(self) -> None:
        self.calls.append("bye")

    def start(self) -> tuple[bool, str]:
        self.calls.append("start")
        return self.start_result

    def stop(self) -> None:
        self.calls.append("stop")

    def state(self) -> dict[str, Any]:
        return {"running": self.running}

    def update_settings(self, patch: object) -> tuple[bool, str]:
        self.calls.append(("update", patch))
        return True, "ok"

    def manual_press(self, key: str) -> tuple[bool, str]:
        self.calls.append(("press", key))
        return True, "ok"

    def catch(self, action: str) -> tuple[bool, str]:
        self.calls.append(("catch", action))
        return False, "refused"

    def select_profile(self, profile_id: str) -> tuple[bool, str]:
        self.calls.append(("select", profile_id))
        return True, "ok"

    def new_profile(self, name: str, target: str) -> tuple[bool, str]:
        self.calls.append(("new", name, target))
        return True, "ok"


@pytest.fixture
def fake_app() -> FakeApp:
    return FakeApp()


@pytest.fixture
def client(fake_app: FakeApp):
    """A test client for the routes of a FakeApp, speaking as the UI does."""
    return server.make_server(fake_app).test_client()  # type: ignore[arg-type]


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> state.App:
    """A real App on the temporary data folder, with no controller and no capture card."""
    monkeypatch.setattr(padcheck, "port_listed", lambda _port: False)
    the_app = state.App(8765)
    monkeypatch.setattr(the_app, "restart_capture", lambda: None)
    return the_app


@pytest.fixture
def running(app: state.App):
    """Make `app` look as if a hunt is running."""
    app.thread = types.SimpleNamespace(is_alive=lambda: True)  # type: ignore[assignment]
    yield app
    app.thread = None


def run_in_threads(count: int, target: Any) -> list[Any]:
    """Call `target` from `count` threads at once; their results in start order."""
    barrier = threading.Barrier(count)
    results: list[Any] = [None] * count

    def work(i: int) -> None:
        barrier.wait()
        results[i] = target()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(count)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    return results
