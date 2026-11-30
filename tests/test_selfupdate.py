"""Self-update: the release lookup, the download check, the unpacking, the swap script."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import time
import urllib.request
import zipfile
from typing import TYPE_CHECKING, Any

import pytest

from sojhunter import __version__, selfupdate, updates
from sojhunter.app import main
from sojhunter.i18n import t

if TYPE_CHECKING:
    import pathlib

APP = selfupdate.APP_DIR
EXE = selfupdate.EXE
INFO: updates.UpdateInfo = {
    "version": "9.9.9",
    "current": __version__,
    "url": "https://github.com/x/y/releases/tag/v9.9.9",
    "download": "https://github.com/x/y/releases/download/v9.9.9/z.zip",
}


def release_zip(entries: dict[str, bytes] | None = None) -> bytes:
    """A release zip in memory: the app folder with an .exe and an _internal file."""
    if entries is None:
        entries = {f"{APP}/{EXE}": b"new exe", f"{APP}/_internal/lib.dll": b"new lib"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


class _Body(io.BytesIO):
    def __enter__(self) -> _Body:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# ---------------------------------------------------------------------- the release
def release_json(**asset: Any) -> bytes:
    base = {
        "name": selfupdate.ASSET.format(version="9.9.9"),
        "size": 1234,
        "digest": "sha256:" + "ab" * 32,
    }
    return json.dumps({"assets": [{"name": "other.zip"}, {**base, **asset}]}).encode()


def serve(monkeypatch: pytest.MonkeyPatch, body: bytes) -> list[str]:
    asked: list[str] = []

    def urlopen(req: urllib.request.Request, timeout: float) -> _Body:
        del timeout
        asked.append(req.full_url)
        return _Body(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return asked


def test_the_asset_gives_size_digest_and_a_link_built_here(monkeypatch):
    asked = serve(
        monkeypatch, release_json(browser_download_url="https://evil.example/x")
    )
    assert selfupdate.fetch_asset("9.9.9") == {
        "url": updates.DOWNLOAD.format(version="9.9.9"),
        "size": 1234,
        "sha256": "ab" * 32,
    }
    assert asked == [selfupdate.RELEASE_API.format(version="9.9.9")]


@pytest.mark.parametrize(
    "asset",
    [
        {"digest": None},
        {"digest": "md5:" + "ab" * 16},
        {"digest": "sha256:" + "AB" * 32},
        {"digest": "sha256:abc"},
        {"size": 0},
        {"size": selfupdate.MAX_SIZE + 1},
        {"size": "1234"},
        {"name": "SwordsOfJusticeHunter-9.9.9-linux.zip"},
    ],
)
def test_no_usable_asset_means_no_self_update(monkeypatch, asset):
    serve(monkeypatch, release_json(**asset))
    assert selfupdate.fetch_asset("9.9.9") is None


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"assets": 5}'])
def test_an_odd_release_answer_means_no_self_update(monkeypatch, body):
    serve(monkeypatch, body)
    assert selfupdate.fetch_asset("9.9.9") is None


# ---------------------------------------------------------------------- unpacking
@pytest.mark.parametrize(
    ("name", "inside"),
    [
        (f"{APP}/{EXE}", EXE),
        (f"{APP}/_internal/a.dll", "_internal/a.dll"),
        (f"{APP}\\_internal\\a.dll", "_internal/a.dll"),
        (f"{APP}/../evil.exe", None),
        (f"{APP}/_internal/../../evil.exe", None),
        ("../evil.exe", None),
        ("/abs/evil.exe", None),
        ("C:/evil.exe", None),
        ("Other/evil.exe", None),
        ("evil.exe", None),
    ],
)
def test_only_entries_inside_the_app_folder_are_taken(name, inside):
    assert selfupdate.safe_member(name) == inside


def test_unpack_writes_the_app_folder(tmp_path):
    z = tmp_path / "r.zip"
    z.write_bytes(release_zip())
    dest = tmp_path / "new"
    dest.mkdir()
    (dest / "stale.txt").write_text("from an earlier try")
    selfupdate.unpack(z, dest)
    assert (dest / EXE).read_bytes() == b"new exe"
    assert (dest / "_internal" / "lib.dll").read_bytes() == b"new lib"
    assert not (dest / "stale.txt").exists()


@pytest.mark.parametrize(
    "entries",
    [
        {f"{APP}/{EXE}": b"x", f"{APP}/../evil.exe": b"x"},
        {f"{APP}/_internal/lib.dll": b"no exe"},
    ],
)
def test_unpack_refuses_an_odd_zip(tmp_path, entries):
    z = tmp_path / "r.zip"
    z.write_bytes(release_zip(entries))
    with pytest.raises(ValueError, match=r"w"):
        selfupdate.unpack(z, tmp_path / "new")
    assert not (tmp_path / "evil.exe").exists()


# ---------------------------------------------------------------------- the job
def updater(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    body: bytes | None = None,
    asset: selfupdate.Asset | str | None = "match",
) -> tuple[selfupdate.SelfUpdater, list[Any]]:
    body = release_zip() if body is None else body
    if asset == "match":
        asset = {
            "url": "https://github.com/x/y/z.zip",
            "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
    serve(monkeypatch, body)
    started: list[Any] = []
    u = selfupdate.SelfUpdater(
        home=tmp_path / "home",
        work=tmp_path / "home" / "data" / "update",
        portable=True,
        fetch=lambda _v: asset,  # type: ignore[arg-type,return-value]
        start=lambda cmd, cwd: started.append((cmd, cwd)),
    )
    return u, started


def wait_done(u: selfupdate.SelfUpdater, ready_calls: list[Any]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = u.job
        if job and (job["phase"] == "failed" or ready_calls):
            return
        time.sleep(0.01)
    pytest.fail(f"the update did not finish: {u.job}")


def test_a_good_download_is_unpacked_then_handed_over(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch)
    ready: list[int] = []
    assert u.begin(INFO, lambda: (ready.append(1) or True, "")) == (True, "")
    wait_done(u, ready)
    assert ready == [1]
    assert u.job is not None
    assert u.job["phase"] == "verify"
    assert u.job["done"] == u.job["total"] > 0
    assert (u.work / "new" / EXE).read_bytes() == b"new exe"


def test_a_download_that_differs_from_github_stops(tmp_path, monkeypatch):
    good = release_zip()
    u, _ = updater(
        tmp_path,
        monkeypatch,
        body=good,
        asset={
            "url": "https://github.com/x/y/z.zip",
            "size": len(good),
            "sha256": "0" * 64,
        },
    )
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or True, ""))
    wait_done(u, ready)
    assert ready == []
    assert u.job is not None
    assert (u.job["phase"], u.job["error"]) == ("failed", t("update.err_digest"))
    assert not (u.work / "new").exists()


def test_a_longer_download_stops(tmp_path, monkeypatch):
    body = release_zip()
    u, _ = updater(
        tmp_path,
        monkeypatch,
        body=body + b"extra",
        asset={
            "url": "https://github.com/x/y/z.zip",
            "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        },
    )
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or True, ""))
    wait_done(u, ready)
    assert ready == []
    assert u.job is not None
    assert u.job["error"] == t("update.err_digest")


def test_no_digest_means_download_by_hand(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch, asset=None)
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or True, ""))
    wait_done(u, ready)
    assert u.job is not None
    assert u.job["error"] == t("update.err_no_digest")


def test_a_zip_without_the_app_stops(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch, body=release_zip({"Other/x.exe": b"x"}))
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or True, ""))
    wait_done(u, ready)
    assert u.job is not None
    assert u.job["error"] == t("update.err_zip")


def test_a_refused_hand_over_ends_as_failed(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch)
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or False, "hunting now"))
    wait_done(u, ready)
    deadline = time.monotonic() + 5
    while u.job and u.job["phase"] != "failed" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert u.job is not None
    assert (u.job["phase"], u.job["error"]) == ("failed", "hunting now")
    assert not u.busy


def test_cancel_during_the_download_goes_back_to_the_offer(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch)
    asset = u._fetch("9.9.9")
    u._fetch = lambda _v: (u.cancel(), asset)[1]  # cancelled before the first chunk
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or True, ""))
    deadline = time.monotonic() + 5
    while u.job is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert u.job is None
    assert ready == []


def test_cancel_after_the_last_chunk_still_stops_the_restart(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch)
    real_unpack = selfupdate.unpack

    def unpack_then_cancel(zip_path, dest):
        real_unpack(zip_path, dest)
        u.cancel()

    monkeypatch.setattr(selfupdate, "unpack", unpack_then_cancel)
    ready: list[int] = []
    u.begin(INFO, lambda: (ready.append(1) or True, ""))
    deadline = time.monotonic() + 5
    while u.job is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert u.job is None
    assert ready == []


def test_begin_refuses_from_source_without_a_release_or_twice(tmp_path, monkeypatch):
    u, _ = updater(tmp_path, monkeypatch)
    u.portable = False
    assert u.begin(INFO, lambda: (True, "")) == (False, t("update.err_portable"))
    u.portable = True
    assert u.begin(None, lambda: (True, "")) == (False, t("update.err_none"))
    u.job = {
        "phase": "download",
        "version": "9.9.9",
        "done": 0,
        "total": 0,
        "error": None,
    }
    assert u.begin(INFO, lambda: (True, "")) == (False, t("update.err_busy"))
    u.dismiss()
    assert u.job is not None  # a running job can't be dismissed


def test_hand_over_writes_the_script_and_starts_it(tmp_path, monkeypatch):
    u, started = updater(tmp_path, monkeypatch)
    u.work.mkdir(parents=True)
    u.job = {
        "phase": "verify",
        "version": "9.9.9",
        "done": 1,
        "total": 1,
        "error": None,
    }
    assert u.hand_over(4321, ["--port", "8799"]) == (True, "")
    assert u.restart_now
    assert u.job["phase"] == "restart"
    script = u.work / "swap.ps1"
    script.read_text(encoding="ascii")  # PowerShell 5.1 reads it as ANSI
    ((cmd, cwd),) = started
    assert cwd == u.work
    assert cmd[cmd.index("-File") + 1] == str(script)
    assert cmd[cmd.index("-AppHome") + 1] == str(u.home)
    assert cmd[cmd.index("-WaitPid") + 1] == "4321"
    assert cmd[cmd.index("-AppArgs") + 1] == "--port 8799"


def test_no_arguments_pass_no_empty_value():
    cmd = selfupdate.swap_command(
        selfupdate.DATA / "s.ps1",
        home=selfupdate.HOME,
        work=selfupdate.DATA,
        exe=EXE,
        pid=1,
        app_args=[],
    )
    assert "-AppArgs" not in cmd
    assert "" not in cmd


@pytest.mark.parametrize(
    ("result", "phase", "error"),
    [
        ({"ok": True, "error": None}, "updated", None),
        ({"ok": False, "error": "busy file"}, "failed", "busy file"),
        ("not json", "failed", "Expecting"),
        ('{"ok": false, "error": "está en uso"}', "failed", "est� en uso"),
    ],
)
def test_the_outcome_is_told_once_after_the_restart(
    tmp_path, monkeypatch, result, phase, error
):
    u, _ = updater(tmp_path, monkeypatch)
    (u.work / "new").mkdir(parents=True)
    (u.work / "download.zip").write_bytes(b"zip")
    raw = result if isinstance(result, str) else json.dumps(result)
    (u.work / "result.json").write_bytes(raw.encode("latin-1"))  # not UTF-8 when odd
    u.read_result()
    assert u.job is not None
    assert u.job["phase"] == phase
    if error is None:
        assert u.job["error"] is None
    else:
        assert error in (u.job["error"] or "")
    assert not (u.work / "result.json").exists()
    assert not (u.work / "new").exists()
    assert not (u.work / "download.zip").exists()
    u.dismiss()
    assert u.job is None
    u.read_result()  # nothing more to tell
    assert u.job is None


# ---------------------------------------------------------------------- the app
def test_install_is_refused_while_hunting(running):
    assert running.install_update() == (False, t("update.blocked_hunt"))
    assert running.state()["update_blocked"] == t("update.blocked_hunt")


def test_no_hunt_starts_while_updating(app):
    app.selfupdate.job = {
        "phase": "download",
        "version": "9.9.9",
        "done": 0,
        "total": 0,
        "error": None,
    }
    assert app.start() == (False, t("start.updating"))


def test_the_hand_over_checks_again(app, monkeypatch):
    app.catch_phase = "balls"
    called: list[Any] = []
    monkeypatch.setattr(
        app.selfupdate, "hand_over", lambda *a: called.append(a) or (True, "")
    )
    assert app._hand_over_update() == (False, t("update.blocked_catch"))
    assert called == []
    app.catch_phase = None
    assert app._hand_over_update() == (True, "")
    assert called[0][1] == sys.argv[1:]


def test_the_app_exits_for_the_restart(app):
    assert main.exit_reason(app, time.monotonic()) is None
    app.selfupdate.restart_now = True
    assert main.exit_reason(app, time.monotonic()) == "restarting into the new version"


# ---------------------------------------------------------------------- the swap script
RELAUNCH = "relaunch.cmd"


def make_version(folder: pathlib.Path, tag: str) -> None:
    (folder / "_internal").mkdir(parents=True)
    (folder / "_internal" / "lib.dll").write_text(tag)
    (folder / EXE).write_text(tag)
    # Stands in for the .exe the script starts again: says which version came back.
    (folder / RELAUNCH).write_text(f'@echo {tag}> "%~dp0data\\relaunched.txt"\r\n')


def run_swap(
    home: pathlib.Path, monkeypatch: pytest.MonkeyPatch, timeout: int
) -> dict[str, Any]:
    work = home / "data" / "update"
    script = work / "swap.ps1"
    script.write_text(selfupdate.SWAP_SCRIPT, encoding="ascii")
    monkeypatch.setattr(selfupdate, "SWAP_TIMEOUT", timeout)
    cmd = selfupdate.swap_command(
        script, home=home, work=work, exe=RELAUNCH, pid=0, app_args=[]
    )
    subprocess.run(
        cmd,
        check=True,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    marker = home / "data" / "relaunched.txt"
    deadline = time.monotonic() + 20
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    result = json.loads((work / "result.json").read_text(encoding="utf-8"))
    result["relaunched"] = marker.read_text().strip() if marker.exists() else None
    return result


@pytest.fixture
def two_versions(tmp_path: pathlib.Path) -> pathlib.Path:
    home = tmp_path / "Swords of Justice Hunter"  # spaces, as a user's folder may have
    make_version(home, "old")
    (home / "data").mkdir()
    (home / "data" / "settings.json").write_text("mine")
    (home / "my notes.txt").write_text("the user's own file")
    make_version(home / "data" / "update" / "new", "new")
    return home


needs_windows = pytest.mark.skipif(
    sys.platform != "win32", reason="PowerShell on Windows"
)


@needs_windows
def test_the_swap_moves_the_new_version_in_and_keeps_data(two_versions, monkeypatch):
    home = two_versions
    result = run_swap(home, monkeypatch, timeout=10)
    assert result["ok"] is True, result
    assert result["relaunched"] == "new"
    assert (home / EXE).read_text() == "new"
    assert (home / "_internal" / "lib.dll").read_text() == "new"
    assert (home / "data" / "settings.json").read_text() == "mine"
    previous = home / "data" / "update" / "previous"
    assert (previous / EXE).read_text() == "old"
    assert not (previous / "data").exists()
    assert (home / "my notes.txt").read_text() == "the user's own file"
    assert not (previous / "my notes.txt").exists()


@needs_windows
def test_a_file_in_use_puts_the_old_version_back(two_versions, monkeypatch):
    home = two_versions
    with (home / "_internal" / "lib.dll").open("rb"):  # still in use: can't be moved
        result = run_swap(home, monkeypatch, timeout=2)
    assert result["ok"] is False
    assert result["error"]
    assert result["relaunched"] == "old"
    assert (home / EXE).read_text() == "old"
    assert (home / "_internal" / "lib.dll").read_text() == "old"
    assert (home / "data" / "settings.json").read_text() == "mine"
