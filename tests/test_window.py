"""The app's own window: made with pywebview (faked here), Edge only as the fallback."""

from __future__ import annotations

import io
import json
import sys
import types
from typing import TYPE_CHECKING, Any

import pytest

from sojhunter.app import main, window
from sojhunter.app import server as server_mod

if TYPE_CHECKING:
    import urllib.request

ORIGIN = "http://127.0.0.1:8765"


class FakeWebviewWindow:
    def __init__(self, registry: list[Any]) -> None:
        self.registry = registry
        self.calls: list[str] = []
        self.on_top_values: list[bool] = []

    def destroy(self) -> None:
        self.calls.append("destroy")
        self.registry.remove(self)

    def restore(self) -> None:
        self.calls.append("restore")

    def show(self) -> None:
        self.calls.append("show")

    @property
    def on_top(self) -> bool:
        return False

    @on_top.setter
    def on_top(self, value: bool) -> None:
        self.on_top_values.append(value)


def fake_webview(
    monkeypatch: pytest.MonkeyPatch,
    *,
    renderer: str = "edgechromium",
    user_closes: bool = False,
    start_error: Exception | None = None,
) -> types.SimpleNamespace:
    """A stand-in for the webview package: start() runs `func` right away."""
    seen = types.SimpleNamespace(created=None, start_kwargs=None)
    windows: list[Any] = []

    def create_window(title: str, url: str, **kw: Any) -> FakeWebviewWindow:
        w = FakeWebviewWindow(windows)
        windows.append(w)
        seen.created = (title, url, kw)
        return w

    def start(func: Any, **kw: Any) -> None:
        seen.start_kwargs = kw
        if start_error:
            raise start_error
        if user_closes:
            windows.clear()
        func()

    mod = types.ModuleType("webview")
    mod.create_window = create_window  # type: ignore[attr-defined]
    mod.start = start  # type: ignore[attr-defined]
    mod.windows = windows  # type: ignore[attr-defined]
    platforms = types.ModuleType("webview.platforms")
    winforms = types.ModuleType("webview.platforms.winforms")
    winforms.renderer = renderer  # type: ignore[attr-defined]
    platforms.winforms = winforms  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "webview", mod)
    monkeypatch.setitem(sys.modules, "webview.platforms", platforms)
    monkeypatch.setitem(sys.modules, "webview.platforms.winforms", winforms)
    mod.platforms = platforms  # type: ignore[attr-defined]
    monkeypatch.setattr(window, "WATCH_PAUSE", 0.0)
    seen.windows = windows
    return seen


# ---------------------------------------------------------------------- the window
def test_closing_the_window_ends_the_app(monkeypatch):
    seen = fake_webview(monkeypatch, user_closes=True)
    w = window.NativeWindow()
    assert w.run("http://127.0.0.1:8765/", lambda: None) == "window closed"
    title, url, kw = seen.created
    assert (title, url) == ("Swords of Justice Hunter", "http://127.0.0.1:8765/")
    assert kw["min_size"] == window.NATIVE_MIN_SIZE
    assert seen.start_kwargs["private_mode"] is False
    assert seen.start_kwargs["storage_path"] == str(window.NATIVE_STORAGE)
    assert not w.bring_to_front()  # gone with the window


def test_a_reason_to_close_closes_the_window(monkeypatch):
    seen = fake_webview(monkeypatch)
    asked = iter([None, None, "restarting into the new version"])
    w = window.NativeWindow()
    assert w.run("u", lambda: next(asked)) == "restarting into the new version"
    assert seen.windows == []  # destroyed


@pytest.mark.skipif(
    sys.platform != "win32", reason="the WebView2 check is Windows only"
)
def test_without_webview2_there_is_no_native_window(monkeypatch):
    seen = fake_webview(monkeypatch, renderer="mshtml")
    assert window.NativeWindow().run("u", lambda: None) is None
    assert seen.created is None  # nothing shown: Internet Explorer can't run the page


def test_a_window_that_fails_to_start_falls_back(monkeypatch):
    fake_webview(monkeypatch, start_error=RuntimeError("no .NET"))
    assert window.NativeWindow().run("u", lambda: None) is None


def test_bring_to_front_raises_the_open_window(monkeypatch):
    fake_webview(monkeypatch)
    w = window.NativeWindow()
    raised: list[bool] = []

    def should_close() -> str:
        raised.append(w.bring_to_front())
        return "done"

    w.run("u", should_close)
    assert raised == [True]


def test_bring_to_front_without_a_window():
    assert window.NativeWindow().bring_to_front() is False


# ---------------------------------------------------------------------- the app
def test_the_app_window_is_reachable_only_while_open(app, monkeypatch):
    during: list[Any] = []

    def run(self: window.NativeWindow, url: str, should_close: Any) -> str:
        del self, url
        during.append((app.bring_window_up, should_close()))
        app.selfupdate.restart_now = True
        during.append(should_close())
        return "window closed"

    monkeypatch.setattr(window.NativeWindow, "run", run)
    assert main._native_window(app, "u") == "window closed"
    (show, first), second = during
    assert show is not None
    assert first is None
    assert second == "restarting into the new version"
    assert app.bring_window_up is None


def test_the_show_route_reports_whether_a_window_came_up(app):
    web = server_mod.make_server(app).test_client()
    with web.post("/api/window/show", base_url=ORIGIN) as r:
        assert r.get_json() == {"ok": False}
    app.bring_window_up = lambda: True
    with web.post("/api/window/show", base_url=ORIGIN) as r:
        assert r.get_json() == {"ok": True}


# ---------------------------------------------------------------------- a second launch
class _Body(io.BytesIO):
    def __enter__(self) -> _Body:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ({"ok": True}, True),
        ({"ok": False}, False),
        (OSError("404: an older app"), False),
        (b"not json", False),
    ],
)
def test_a_second_launch_asks_the_running_app_first(monkeypatch, answer, shown):
    asked: list[str] = []

    def urlopen(req: urllib.request.Request, timeout: float) -> _Body:
        del timeout
        asked.append(req.full_url)
        if isinstance(answer, Exception):
            raise answer
        return _Body(
            answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        )

    monkeypatch.setattr(main.urllib.request, "urlopen", urlopen)
    assert main.ask_to_show(8799) is shown
    assert asked == ["http://127.0.0.1:8799/api/window/show"]


@pytest.mark.parametrize("shown", [True, False])
def test_edge_opens_only_when_the_running_app_has_no_window(monkeypatch, shown):
    opened: list[str] = []
    monkeypatch.setattr(sys, "argv", ["sojhunter", "--port", "8799"])
    monkeypatch.setattr(main, "_setup_logging", lambda: None)
    monkeypatch.setattr(main, "above_normal_priority", lambda: True)
    monkeypatch.setattr(main, "port_in_use", lambda _p: True)
    monkeypatch.setattr(main, "ask_for_update_check", lambda _p: None)
    monkeypatch.setattr(main, "ask_to_show", lambda _p: shown)
    monkeypatch.setattr(main, "open_window", opened.append)
    main.main()
    assert opened == ([] if shown else ["http://127.0.0.1:8799/"])
