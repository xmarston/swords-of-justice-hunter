"""Is there a newer release on GitHub? Checked when the setting allows it.

The app checks at start, once a day, and when it is opened again while it runs.
Only the release tag is used from the answer: it must look like a version, and the link the
UI opens is built here from it, never taken from the response.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import threading
import time
import urllib.request
from typing import TYPE_CHECKING, TypedDict

from sojhunter import __version__

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

REPO = "xmarston/swords-of-justice-hunter"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASE_PAGE = f"https://github.com/{REPO}/releases/tag/v{{version}}"
# The asset release.yml attaches (packaging/build.ps1 names it).
DOWNLOAD = (
    f"https://github.com/{REPO}/releases/download/v{{version}}/"
    "SwordsOfJusticeHunter-{version}-win64.zip"
)
USER_AGENT = (
    f"SwordsOfJusticeHunter/{__version__}"  # no personal data, same for everyone
)
FETCH_TIMEOUT = 10.0
CHECK_EVERY = 24 * 3600.0  # seconds between checks
RETRY_AFTER = 3600.0  # seconds before trying again after a failed check
RECHECK_MIN = (
    60.0  # a re-check asked for sooner than this after the last one is skipped
)
TAG = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")


class UpdateInfo(TypedDict):
    """A newer release, as /api/state shows it."""

    version: str  # e.g. "0.4.0"
    current: str
    url: str  # the release page on GitHub
    download: str  # the portable zip


def parse_version(tag: object) -> tuple[int, int, int] | None:
    """(major, minor, patch) from "v1.2.3" or "1.2.3"; None for anything else."""
    if not isinstance(tag, str):
        return None
    m = TAG.match(tag.strip())
    if not m:
        return None
    return int(m[1]), int(m[2]), int(m[3])


def fetch_latest_tag(timeout: float = FETCH_TIMEOUT) -> str | None:
    """The tag of the latest GitHub release, or None if GitHub can't be reached."""
    req = urllib.request.Request(
        LATEST_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - same URL
            data = json.loads(r.read(1 << 20))
    except (OSError, http.client.HTTPException, ValueError) as e:
        log.info("update check failed: %s", e)
        return None
    tag = data.get("tag_name") if isinstance(data, dict) else None
    return tag if isinstance(tag, str) else None


def newer_release(tag: str | None, current: str = __version__) -> UpdateInfo | None:
    """The release `tag` names, if it is a version above `current`."""
    latest, mine = parse_version(tag), parse_version(current)
    if latest is None or mine is None or latest <= mine:
        return None
    version = ".".join(map(str, latest))
    return {
        "version": version,
        "current": current,
        "url": RELEASE_PAGE.format(version=version),
        "download": DOWNLOAD.format(version=version),
    }


class UpdateChecker:
    """Looks for a newer release now and then, while `enabled()` says so."""

    def __init__(
        self,
        enabled: Callable[[], bool],
        fetch: Callable[[], str | None] = fetch_latest_tag,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._enabled = enabled
        self._fetch = fetch
        self._clock = clock
        self._wake = threading.Event()
        self._asked_at: float | None = None  # when GitHub was last asked
        self.latest: UpdateInfo | None = None

    def check(self) -> bool:
        """One check; False if GitHub could not be asked (or checking is off)."""
        if not self._enabled():
            self.latest = None
            return False
        self._asked_at = self._clock()
        tag = self._fetch()
        if tag is None:
            return False
        self.latest = newer_release(tag)
        if self.latest:
            log.info("a newer release is out: %s", self.latest["version"])
        return True

    def run(self) -> None:
        """Check at start and then every day (sooner after a failure). Never returns."""
        while True:
            ok = self.check()
            self._wake.wait(CHECK_EVERY if ok else RETRY_AFTER)
            self._wake.clear()

    def poke(self) -> None:
        """Check again now (the setting was turned on)."""
        self._wake.set()

    def recheck(self) -> bool:
        """Check again now, unless GitHub was asked less than RECHECK_MIN ago.

        For the app opened again while it runs: a release that came out since the last
        check shows at once, instead of up to a day later.
        """
        if self._asked_at is not None and self._clock() - self._asked_at < RECHECK_MIN:
            return False
        self.poke()
        return True
