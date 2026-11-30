"""Discord webhook messages (fire-and-forget, never blocks or breaks the hunt)."""

from __future__ import annotations

import http.client
import json
import logging
import pathlib
import subprocess
import threading
import urllib.request
import uuid
from typing import Any, Literal, overload

from sojhunter import APP_NAME, __version__
from sojhunter.i18n import t
from sojhunter.paths import ffmpeg
from sojhunter.settings import WEBHOOK_PREFIX
from sojhunter.winutil import NO_WINDOW

log = logging.getLogger(__name__)

DISCORD_MAX = (
    9_500_000  # webhook uploads are capped at 10 MB; keep a margin for the form
)
USER_AGENT = f"SwordsOfJusticeHunter/{__version__}"
POST_TIMEOUT = 15.0  # seconds for a message
VIDEO_POST_TIMEOUT = 120.0  # seconds for a message that carries a clip
FFMPEG_TIMEOUT = 180.0  # seconds to shrink a clip
SHRINK_CRFS = (28, 33)  # x264 quality tried in turn when a clip is over DISCORD_MAX
EMBED_TEXT_MAX = 4000  # Discord cuts embed descriptions at 4096
SCREEN_NAME = "pantalla.jpg"  # the name the embed's image refers to

COLOURS = {
    "shiny": 0xF5B83D,
    "check": 0xF5B83D,
    "error": 0xE5484D,
    "info": 0x8CC4F5,
    "user": 0x8CC4F5,
}


def _multipart(
    payload: dict[str, Any], files: list[tuple[str, str, bytes]]
) -> tuple[bytes, str]:
    """The body and Content-Type of a webhook message that carries files."""
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
        f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n".encode()
    ]
    for i, (name, ctype, data) in enumerate(files):
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="files[{i}]"; '
            f'filename="{name}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _post(
    webhook: str,
    payload: dict[str, Any],
    image: bytes | None = None,
    file: tuple[str, str, bytes] | None = None,
    timeout: float = POST_TIMEOUT,
) -> tuple[bool, str]:
    """POST one message. image: JPEG shown in the embed; file: (name, type, data) as is."""
    if not webhook.startswith(WEBHOOK_PREFIX):
        return False, t("discord.no_webhook")
    files = []
    if image:
        files.append((SCREEN_NAME, "image/jpeg", image))
    if file:
        files.append(file)
    if files:
        body, ctype = _multipart(payload, files)
    else:
        body, ctype = json.dumps(payload).encode(), "application/json"
    req = urllib.request.Request(  # noqa: S310 - https only: checked against WEBHOOK_PREFIX above
        webhook,
        data=body,
        method="POST",
        headers={"Content-Type": ctype, "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - same URL
            return True, f"HTTP {r.status}"
    except (OSError, http.client.HTTPException, ValueError) as e:
        return False, str(e)


def _shrink(src: pathlib.Path, small: pathlib.Path) -> bool:
    """Write a 720p copy of `src` at the first quality that fits Discord's limit."""
    for crf in SHRINK_CRFS:
        cmd = [
            ffmpeg(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(src),
            "-vf",
            "scale=1280:-2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(small),
        ]
        try:
            r = subprocess.run(
                cmd, creationflags=NO_WINDOW, timeout=FFMPEG_TIMEOUT, check=False
            )
        except (OSError, subprocess.SubprocessError):
            log.exception("ffmpeg could not shrink %s", src.name)
            return False
        if r.returncode == 0 and small.exists() and small.stat().st_size <= DISCORD_MAX:
            return True
    return False


def _video_for_discord(path: str) -> pathlib.Path | None:
    """The clip itself if it fits Discord's upload limit, else a smaller 720p copy beside it."""
    src = pathlib.Path(path)
    if not src.exists():
        return None
    if src.stat().st_size <= DISCORD_MAX:
        return src
    small = src.with_name(src.stem + "-discord.mp4")
    if _shrink(src, small):
        return small
    small.unlink(missing_ok=True)
    return None


def _send_video(webhook: str, path: str) -> None:
    """Second message of an alert: the clip, shrunk if it is too big."""
    clip = _video_for_discord(path)
    if clip is None:
        log.warning("discord video: clip missing or too big after shrinking")
        return
    ok, info = _post(
        webhook,
        {"username": APP_NAME, "content": t("discord.video")},
        file=(clip.name, "video/mp4", clip.read_bytes()),
        timeout=VIDEO_POST_TIMEOUT,
    )
    (log.info if ok else log.warning)(
        "discord video %s (%d KB): %s", clip.name, clip.stat().st_size // 1024, info
    )


@overload
def send(
    webhook: str,
    title: str,
    text: str = ...,
    kind: str = ...,
    image: bytes | None = ...,
    *,
    mention: bool = ...,
    wait: Literal[False] = ...,
    video: str | None = ...,
) -> None: ...
@overload
def send(
    webhook: str,
    title: str,
    text: str = ...,
    kind: str = ...,
    image: bytes | None = ...,
    *,
    mention: bool = ...,
    wait: Literal[True],
    video: str | None = ...,
) -> tuple[bool, str]: ...
def send(
    webhook: str,
    title: str,
    text: str = "",
    kind: str = "info",
    image: bytes | None = None,
    *,
    mention: bool = False,
    wait: bool = False,
    video: str | None = None,
) -> tuple[bool, str] | None:
    """Post an embed.

    Args:
        webhook: The Discord webhook URL; anything else sends nothing.
        title: The embed's title.
        text: The embed's description.
        kind: Picks the colour (see COLOURS).
        image: A JPEG attached and shown in the embed.
        mention: Put "@here" in the message.
        wait: Block until Discord answers and return (ok, info); else send from a
            background thread and return None.
        video: An .mp4 path, sent in a second message so a slow upload never delays
            the alert.
    """
    if not webhook.startswith(WEBHOOK_PREFIX):
        return (False, t("discord.no_webhook")) if wait else None
    embed: dict[str, Any] = {
        "title": title,
        "description": text[:EMBED_TEXT_MAX],
        "color": COLOURS.get(kind, COLOURS["info"]),
    }
    if image:
        embed["image"] = {"url": f"attachment://{SCREEN_NAME}"}
    payload: dict[str, Any] = {"username": APP_NAME, "embeds": [embed]}
    if mention:
        payload["content"] = "@here"
        payload["allowed_mentions"] = {"parse": ["everyone"]}

    def run() -> tuple[bool, str]:
        ok, info = _post(webhook, payload, image)
        (log.info if ok else log.warning)("discord %s: %s", title, info)
        if video:
            try:
                _send_video(webhook, video)
            except (OSError, ValueError, subprocess.SubprocessError):
                log.exception("discord video failed")
        return ok, info

    if wait:
        return run()
    threading.Thread(target=run, daemon=True).start()
    return None
