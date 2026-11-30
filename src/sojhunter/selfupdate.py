"""Install a newer release and restart: the "Actualizar y reiniciar" button.

Laid out on the design canvas first ("Actualizar sola", option 1: a button in the strip).

Only the portable build updates itself:

1. Ask GitHub for the release's zip: its size and its SHA-256 digest. Without a digest
   nothing is downloaded (the strip then offers the zip by hand).
2. Download it to data/update/download.zip and check the size and the digest. Both come
   from GitHub, so this proves the file arrived whole, not who made it.
3. Unpack the app folder to data/update/new/. Every entry must sit inside the zip's
   SwordsOfJusticeHunter/ folder, and the .exe must be there.
4. Start a PowerShell script (written here, see SWAP_SCRIPT) and let the app exit. The
   script waits for the app to end, moves every top-level entry of the app folder except
   data/ into data/update/previous/, moves the new ones in and starts the .exe again with
   the same arguments. A file that can't be moved (still in use) is retried for a minute;
   then everything is moved back and the old version starts again. It writes the outcome
   to data/update/result.json, which the restarted app reads once.

Everything stays on the app's own drive (inside data/), so the moves are renames.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import logging
import os
import pathlib
import posixpath
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from typing import TYPE_CHECKING, Final, TypedDict, cast

from sojhunter import __version__, updates
from sojhunter.i18n import t
from sojhunter.paths import DATA, FROZEN, HOME

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

APP_DIR: Final = "SwordsOfJusticeHunter"  # the folder inside the release zip
EXE: Final = "Swords of Justice Hunter.exe"
ASSET: Final = "SwordsOfJusticeHunter-{version}-win64.zip"
RELEASE_API: Final = (
    f"https://api.github.com/repos/{updates.REPO}/releases/tags/v{{version}}"
)
DIGEST = re.compile(r"^sha256:([0-9a-f]{64})$")
MAX_SIZE: Final = 600 * 1024 * 1024  # bytes; the 0.4 zips are ~140 MB
CHUNK: Final = 1 << 20
DOWNLOAD_TIMEOUT: Final = 30.0  # seconds without data before the download gives up
SWAP_TIMEOUT: Final = 60  # seconds the script retries a file still in use
POWERSHELL: Final = str(
    pathlib.Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    / "System32"
    / "WindowsPowerShell"
    / "v1.0"
    / "powershell.exe"
)


class Asset(TypedDict):
    """A release zip as GitHub describes it."""

    url: str
    size: int
    sha256: str


class Job(TypedDict):
    """The update in progress (or its outcome), as /api/state shows it."""

    phase: str  # download, verify, restart, failed, updated
    version: str
    done: int  # bytes downloaded
    total: int
    error: str | None


def fetch_asset(version: str, timeout: float = updates.FETCH_TIMEOUT) -> Asset | None:
    """The release zip of `version`: download link (built here), size and SHA-256.

    None when GitHub can't be reached or doesn't publish a usable size and digest.
    """
    req = urllib.request.Request(  # noqa: S310 - fixed GitHub URL
        RELEASE_API.format(version=version),
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": updates.USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed GitHub URL
            data = json.loads(r.read(1 << 22))
    except (OSError, http.client.HTTPException, ValueError) as e:
        log.info("could not read release %s: %s", version, e)
        return None
    name = ASSET.format(version=version)
    assets = data.get("assets") if isinstance(data, dict) else None
    for a in assets if isinstance(assets, list) else []:
        if not isinstance(a, dict) or a.get("name") != name:
            continue
        size, digest = a.get("size"), a.get("digest")
        m = DIGEST.match(digest) if isinstance(digest, str) else None
        if not m or not isinstance(size, int) or not 0 < size <= MAX_SIZE:
            log.info(
                "release %s: no usable size/digest (%r, %r)", version, size, digest
            )
            return None
        return {
            "url": updates.DOWNLOAD.format(version=version),
            "size": size,
            "sha256": m[1],
        }
    log.info("release %s has no %s", version, name)
    return None


def safe_member(name: str) -> str | None:
    """The path of a zip entry inside the app folder, or None if it points elsewhere."""
    name = name.replace("\\", "/")
    if name.startswith("/") or ":" in name:
        return None
    parts = posixpath.normpath(name).split("/")
    if len(parts) < 2 or parts[0] != APP_DIR or ".." in parts:
        return None
    return "/".join(parts[1:])


def unpack(zip_path: pathlib.Path, dest: pathlib.Path) -> None:
    """Unpack the app folder of a release zip into `dest` (made fresh). ValueError if odd."""
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.filename.replace("\\", "/").rstrip("/") == APP_DIR:
                continue
            rel = safe_member(info.filename)
            if rel is None:
                msg = f"entry outside {APP_DIR}/: {info.filename!r}"
                raise ValueError(msg)
            target = dest / rel
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
    if not (dest / EXE).is_file():
        msg = f"no {EXE} in the zip"
        raise ValueError(msg)


# PowerShell 5.1 reads a file without a BOM as ANSI: keep this ASCII. Paths come in as
# -File parameters, never pasted into the text.
SWAP_SCRIPT: Final = r"""
param(
    [Parameter(Mandatory = $true)][string]$AppHome,
    [Parameter(Mandatory = $true)][string]$Staged,
    [Parameter(Mandatory = $true)][string]$Backup,
    [Parameter(Mandatory = $true)][string]$Result,
    [Parameter(Mandatory = $true)][string]$Exe,
    [int]$WaitPid = 0,
    [string]$AppArgs = "",
    [int]$TimeoutSec = 60
)
$ErrorActionPreference = "Stop"
$notes = New-Object System.Collections.Generic.List[string]
function Note([string]$m) { $notes.Add(((Get-Date).ToString("HH:mm:ss.fff") + " " + $m)) }

function Move-Retrying([string]$From, [string]$To, [datetime]$Deadline) {
    while ($true) {
        try { Move-Item -LiteralPath $From -Destination $To -ErrorAction Stop; return }
        catch {
            if ((Get-Date) -gt $Deadline) { throw }
            Start-Sleep -Milliseconds 500
        }
    }
}

if ($WaitPid -gt 0) {
    try { Wait-Process -Id $WaitPid -Timeout $TimeoutSec -ErrorAction Stop } catch { Note "wait: $($_.Exception.Message)" }
}
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$moved = New-Object System.Collections.Generic.List[string]
$placed = New-Object System.Collections.Generic.List[string]
$ok = $false
$err = $null
try {
    if (Test-Path -LiteralPath $Backup) { Remove-Item -LiteralPath $Backup -Recurse -Force }
    New-Item -ItemType Directory -Path $Backup | Out-Null
    # Only what the new version brings is replaced: data and anything else kept in the
    # folder stay where they are.
    $names = @(Get-ChildItem -LiteralPath $Staged -Force | Where-Object { $_.Name -ne "data" } | ForEach-Object { $_.Name })
    foreach ($n in $names) {
        $old = Join-Path $AppHome $n
        if (-not (Test-Path -LiteralPath $old)) { continue }
        Move-Retrying $old (Join-Path $Backup $n) $deadline
        $moved.Add($n)
    }
    foreach ($n in $names) {
        Move-Retrying (Join-Path $Staged $n) (Join-Path $AppHome $n) $deadline
        $placed.Add($n)
    }
    $ok = $true
    Note "swapped $($placed.Count) entries"
} catch {
    $err = $_.Exception.Message
    Note "failed: $err"
    foreach ($n in $placed) {
        try { Remove-Item -LiteralPath (Join-Path $AppHome $n) -Recurse -Force } catch { Note "could not remove new $n" }
    }
    foreach ($n in $moved) {
        try { Move-Item -LiteralPath (Join-Path $Backup $n) -Destination (Join-Path $AppHome $n) } catch { Note "could not restore $n" }
    }
}
$json = @{ ok = $ok; error = $err; notes = @($notes) } | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText($Result, $json, (New-Object System.Text.UTF8Encoding($false)))
$target = Join-Path $AppHome $Exe
if ($AppArgs) {
    Start-Process -FilePath $target -ArgumentList $AppArgs -WorkingDirectory $AppHome
} else {
    Start-Process -FilePath $target -WorkingDirectory $AppHome
}
"""


def swap_command(
    script: pathlib.Path,
    *,
    home: pathlib.Path,
    work: pathlib.Path,
    exe: str,
    pid: int,
    app_args: list[str],
) -> list[str]:
    """The command line that runs the swap script for the app in `home`."""
    cmd = [
        POWERSHELL,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-AppHome",
        str(home),
        "-Staged",
        str(work / "new"),
        "-Backup",
        str(work / "previous"),
        "-Result",
        str(work / "result.json"),
        "-Exe",
        exe,
        "-WaitPid",
        str(pid),
        "-TimeoutSec",
        str(SWAP_TIMEOUT),
    ]
    if app_args:  # PowerShell 5.1 takes an empty "" as a missing value
        cmd += ["-AppArgs", subprocess.list2cmdline(app_args)]
    return cmd


def _start_detached(cmd: list[str], cwd: pathlib.Path) -> None:
    """Start `cmd` with no window, so that it outlives this process."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    try:
        subprocess.Popen(cmd, cwd=cwd, creationflags=flags | breakaway, close_fds=True)
    except OSError:  # a job that forbids breakaway: start inside it
        subprocess.Popen(cmd, cwd=cwd, creationflags=flags, close_fds=True)


class SelfUpdater:
    """Downloads, checks and unpacks a release, then hands over to the swap script."""

    def __init__(
        self,
        *,
        home: pathlib.Path | None = None,
        work: pathlib.Path | None = None,
        portable: bool = FROZEN and sys.platform == "win32",
        fetch: Callable[[str], Asset | None] = fetch_asset,
        start: Callable[[list[str], pathlib.Path], None] = _start_detached,
    ) -> None:
        self.home = home or HOME
        self.work = work or DATA / "update"
        self.portable = portable
        self._fetch = fetch
        self._start = start
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self.job: Job | None = None
        self.restart_now = False  # the script runs: the app must exit (main loop)

    # ------------------------------------------------------------------ start-up
    def read_result(self) -> None:
        """After a restart: tell the outcome once, and clear what the download left."""
        result = self.work / "result.json"
        try:
            raw = json.loads(result.read_bytes().decode("utf-8-sig", errors="replace"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("unreadable update result: %s", e)
            raw = {"ok": False, "error": str(e)}
        with contextlib.suppress(OSError):
            result.unlink()
        shutil.rmtree(self.work / "new", ignore_errors=True)
        with contextlib.suppress(OSError):
            (self.work / "download.zip").unlink()
        ok = isinstance(raw, dict) and raw.get("ok") is True
        error = raw.get("error") if isinstance(raw, dict) else None
        log.info(
            "update result: ok=%s error=%s notes=%s",
            ok,
            error,
            raw.get("notes") if isinstance(raw, dict) else None,
        )
        self.job = {
            "phase": "updated" if ok else "failed",
            "version": __version__,
            "done": 0,
            "total": 0,
            "error": None if ok else t("update.err_swap", error=error or "?"),
        }

    # ------------------------------------------------------------------ the job
    @property
    def busy(self) -> bool:
        job = self.job
        return bool(job and job["phase"] in ("download", "verify", "restart"))

    def begin(
        self, info: updates.UpdateInfo | None, ready: Callable[[], tuple[bool, str]]
    ) -> tuple[bool, str]:
        """Start updating to `info` in the background. `ready` hands over at the end."""
        if not self.portable:
            return False, t("update.err_portable")
        if info is None:
            return False, t("update.err_none")
        with self._lock:
            if self.busy:
                return False, t("update.err_busy")
            self._cancel.clear()
            self.job = {
                "phase": "download",
                "version": info["version"],
                "done": 0,
                "total": 0,
                "error": None,
            }
        threading.Thread(
            target=self._run, args=(info["version"], ready), daemon=True
        ).start()
        return True, ""

    def cancel(self) -> None:
        """Stop the download; the strip goes back to offering the update."""
        self._cancel.set()

    def _cancelled(self) -> bool:
        """True (and the job forgotten) if the download was cancelled."""
        if not self._cancel.is_set():
            return False
        log.info("update cancelled")
        with self._lock:
            self.job = None
        return True

    def dismiss(self) -> None:
        """Forget a finished or failed job (the strip's ✕)."""
        with self._lock:
            if not self.busy:
                self.job = None

    def _fail(self, message: str) -> None:
        log.warning("update failed: %s", message)
        with self._lock:
            if self.job:
                self.job = {**self.job, "phase": "failed", "error": message}

    def _set(self, **changes: object) -> None:
        with self._lock:
            if self.job:
                self.job = cast("Job", {**self.job, **changes})

    def _run(self, version: str, ready: Callable[[], tuple[bool, str]]) -> None:
        try:
            self._download_and_unpack(version)
        except Exception as e:
            log.exception("update to %s failed", version)
            self._fail(t("update.err_download", error=e))
            return
        if self.job is None or self.job["phase"] == "failed" or self._cancelled():
            return
        ok, message = ready()
        if not ok:
            self._fail(message)

    def _download_and_unpack(self, version: str) -> None:
        asset = self._fetch(version)
        if asset is None:
            self._fail(t("update.err_no_digest"))
            return
        self._set(total=asset["size"])
        self.work.mkdir(parents=True, exist_ok=True)
        zip_path = self.work / "download.zip"
        digest = hashlib.sha256()
        done = 0
        req = urllib.request.Request(  # noqa: S310 - GitHub URL built in updates
            asset["url"], headers={"User-Agent": updates.USER_AGENT}
        )
        with (
            urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as r,  # noqa: S310 - GitHub URL built in updates
            zip_path.open("wb") as out,
        ):
            while chunk := r.read(CHUNK):
                if self._cancelled():
                    return
                done += len(chunk)
                if done > asset["size"]:
                    break
                digest.update(chunk)
                out.write(chunk)
                self._set(done=done)
        self._set(phase="verify")
        if done != asset["size"] or digest.hexdigest() != asset["sha256"]:
            log.warning(
                "download: %s bytes (want %s), sha256 %s (want %s)",
                done,
                asset["size"],
                digest.hexdigest(),
                asset["sha256"],
            )
            self._fail(t("update.err_digest"))
            return
        try:
            unpack(zip_path, self.work / "new")
        except (ValueError, zipfile.BadZipFile) as e:
            log.warning("bad release zip: %s", e)
            self._fail(t("update.err_zip"))

    # ------------------------------------------------------------------ hand-over
    def hand_over(self, pid: int, app_args: list[str]) -> tuple[bool, str]:
        """Start the swap script; the app must exit right after (restart_now)."""
        script = self.work / "swap.ps1"
        try:
            script.write_text(SWAP_SCRIPT, encoding="ascii")
            cmd = swap_command(
                script,
                home=self.home,
                work=self.work,
                exe=EXE,
                pid=pid,
                app_args=app_args,
            )
            self._start(cmd, self.work)
        except OSError as e:
            return False, t("update.err_launch", error=e)
        self._set(phase="restart")
        self.restart_now = True
        log.info(
            "update to %s: swap script started, the app exits",
            self.job and self.job["version"],
        )
        return True, ""
