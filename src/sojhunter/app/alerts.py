"""The Discord messages the hunt sends.

Which ones go out is the user's choice (design option 2, "Elegir avisos"): a possible
shiny or odd encounter always; problems, near misses and a periodic summary each
behind their own setting. Started, calibrated and stopped-by-user are sent as before.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sojhunter import notify
from sojhunter.app.frames import alert_snapshot
from sojhunter.i18n import language, t

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Callable

    from sojhunter.settings import Settings

log = logging.getLogger(__name__)

CLIP_WAIT = 120.0  # seconds a near-miss clip may take to be written
CLIP_POLL = 0.5
ODDS_CHARM = 3 / 4096  # full odds with the Shiny Charm (two rerolls)
ODDS_PLAIN = 1 / 4096


def decimal(x: float, places: int) -> str:
    """A number as the active language writes it (Spanish uses a decimal comma)."""
    text = f"{x:.{places}f}"
    return text.replace(".", ",") if language() == "es" else text


def seen_by(p: float, n: int) -> float:
    """Chance of having met at least one shiny in n encounters, each with odds p."""
    return 1 - (1 - p) ** max(n, 0)


def wait_for_file(path: pathlib.Path, timeout: float | None = None) -> bool:
    """Whether `path` exists within `timeout` seconds (default CLIP_WAIT).

    Clips are renamed into place whole, so an existing file is a finished one.
    """
    deadline = time.monotonic() + (CLIP_WAIT if timeout is None else timeout)
    while not path.is_file():
        if time.monotonic() > deadline:
            return False
        time.sleep(CLIP_POLL)
    return True


@dataclass
class Summary:
    """What a periodic summary reports."""

    hours: int
    first: int  # encounter number at the start of the period
    last: int
    rate: str
    near: int  # near misses in the period


class DiscordAlerts:
    """Posts hunt events to the webhook in the settings, read afresh for every message."""

    def __init__(self, settings: Callable[[], Settings]) -> None:
        self._settings = settings

    def _send(
        self,
        title: str,
        text: str,
        kind: str = "info",
        image: bytes | None = None,
        *,
        mention: bool = False,
        video: str | None = None,
    ) -> None:
        notify.send(
            self._settings()["discord_webhook"],
            title,
            text,
            kind,
            image,
            mention=mention,
            video=video,
        )

    def started(self, name: str, encounters: int, *, calibrated: bool) -> None:
        text = t("discord.started_text", name=name, n=encounters)
        if not calibrated:
            text += " " + t("discord.calibrate_first")
        self._send(t("discord.started_title"), text)

    def calibrated(self, name: str) -> None:
        self._send(
            t("discord.calibrated_title"), t("discord.calibrated_text", name=name)
        )

    def near_miss(self, n: int, sparkle: float, at: float, clip: pathlib.Path) -> None:
        """A normal encounter that scored close to a shiny, with its clip once it is written."""
        if not self._settings()["discord_near"]:
            return
        title = t("discord.near_title", n=n)
        text = t("discord.near_text", sparkle=decimal(sparkle, 2), at=decimal(at, 2))

        def run() -> None:
            ready = wait_for_file(clip)
            if not ready:
                log.warning(
                    "near-miss clip %s never appeared: sending without it", clip.name
                )
            self._send(title, text, video=str(clip) if ready else None)

        threading.Thread(target=run, daemon=True, name="near-miss-alert").start()

    def summary(self, s: Summary) -> None:
        if not self._settings()["discord_summary"]:
            return
        self._send(
            t("discord.summary_title", hours=s.hours),
            t(
                "discord.summary_text",
                count=s.last - s.first,
                first=s.first,
                last=s.last,
                rate=s.rate,
                near=s.near,
                charm=decimal(100 * seen_by(ODDS_CHARM, s.last), 0),
                plain=decimal(100 * seen_by(ODDS_PLAIN, s.last), 0),
            ),
        )

    def console_asleep(self, total: int) -> None:
        """A possible shiny is waiting and the Switch stopped seeing the controller."""
        if self._settings()["discord_problems"]:
            self._send(
                t("discord.asleep_title"),
                t("discord.asleep_text", total=total),
                "error",
                mention=True,
            )

    def stopped(
        self,
        kind: str,
        reason: str,
        total: int,
        snapshot: bytes | None,
        clip: str | None,
    ) -> None:
        """The alert for a stop: "shiny", "check", "error", or anything else (the user)."""
        small = alert_snapshot(snapshot) if snapshot else None
        if kind == "shiny":
            self._send(
                t("discord.shiny_title"),
                t("discord.shiny_text", reason=reason, total=total),
                "shiny",
                small,
                mention=True,
                video=clip,
            )
        elif kind == "check":
            self._send(
                t("discord.check_title"),
                t("discord.check_text", reason=reason, total=total),
                "check",
                small,
                mention=True,
                video=clip,
            )
        elif kind == "error":
            if not self._settings()["discord_problems"]:
                return
            self._send(
                t("discord.error_title"),
                t("discord.error_text", reason=reason, total=total),
                "error",
                small,
                video=clip,
            )
        else:
            self._send(
                t("discord.stopped_title"),
                t("discord.stopped_text", reason=reason, total=total),
                "user",
            )
