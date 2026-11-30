"""The Discord messages the hunt sends: started, calibrated, progress, and why it stopped."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sojhunter import notify
from sojhunter.app.frames import alert_snapshot
from sojhunter.i18n import t

if TYPE_CHECKING:
    from collections.abc import Callable

    from sojhunter.settings import Settings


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

    def progress(self, n: int, rate: str) -> None:
        self._send(t("discord.count_title", n=n), t("discord.count_text", rate=rate))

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
