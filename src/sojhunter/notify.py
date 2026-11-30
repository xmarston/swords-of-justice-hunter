"""Discord webhook messages (fire-and-forget, never blocks or breaks the hunt)."""

from __future__ import annotations

import json
import logging
import os
import pathlib
import subprocess
import threading
import urllib.request
import uuid

from sojhunter import APP_NAME, __version__
from sojhunter.i18n import t
from sojhunter.paths import ffmpeg
from sojhunter.winutil import NO_WINDOW

log = logging.getLogger("notify")

DISCORD_MAX = (
    9_500_000  # webhook uploads are capped at 10 MB; keep a margin for the form
)
USER_AGENT = f"SwordsOfJusticeHunter/{__version__}"

COLOURS = {
    "shiny": 0xF5B83D,
    "check": 0xF5B83D,
    "error": 0xE5484D,
    "info": 0x8CC4F5,
    "user": 0x8CC4F5,
}


def _post(
    webhook: str,
    payload: dict,
    image: bytes | None = None,
    file: tuple[str, str, bytes] | None = None,
    timeout: float = 15,
) -> tuple[bool, str]:
    """image: JPEG shown in the embed; file: (filename, content type, data) attached as is."""
    files = []
    if image:
        files.append(("pantalla.jpg", "image/jpeg", image))
    if file:
        files.append(file)
    if files:
        boundary = uuid.uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
            f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n".encode()
        ]
        for i, (name, ctype_, data) in enumerate(files):
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="files[{i}]"; '
                f'filename="{name}"\r\nContent-Type: {ctype_}\r\n\r\n'.encode()
                + data
                + b"\r\n"
            )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        ctype = f"multipart/form-data; boundary={boundary}"
    else:
        body = json.dumps(payload).encode()
        ctype = "application/json"
    req = urllib.request.Request(
        webhook,
        data=body,
        method="POST",
        headers={"Content-Type": ctype, "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, f"HTTP {r.status}"
    except Exception as e:
        return False, str(e)


def _video_for_discord(path: str) -> pathlib.Path | None:
    """The clip itself if it fits Discord's upload limit, else a smaller 720p copy beside it."""
    src = pathlib.Path(path)
    if not src.exists():
        return None
    if src.stat().st_size <= DISCORD_MAX:
        return src
    small = src.with_name(src.stem + "-discord.mp4")
    for crf in (28, 33):
        r = subprocess.run(
            [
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
            ],
            creationflags=NO_WINDOW,
        )
        if r.returncode == 0 and small.exists() and small.stat().st_size <= DISCORD_MAX:
            return small
    return None


def send(
    webhook: str,
    title: str,
    text: str = "",
    kind: str = "info",
    image: bytes | None = None,
    mention: bool = False,
    wait: bool = False,
    video: str | None = None,
):
    """Post an embed. kind picks the colour; image (JPEG) is attached and shown in the embed.
    video (an .mp4 path) follows in a second message, so a slow upload never delays the alert.
    """
    if not webhook or not webhook.startswith("https://discord.com/api/webhooks/"):
        return (False, t("discord.no_webhook")) if wait else None
    embed = {
        "title": title,
        "description": text[:4000],
        "color": COLOURS.get(kind, 0x8CC4F5),
    }
    if image:
        embed["image"] = {"url": "attachment://pantalla.jpg"}
    payload = {"username": APP_NAME, "embeds": [embed]}
    if mention:
        payload["content"] = "@here"
        payload["allowed_mentions"] = {"parse": ["everyone"]}

    def run():
        ok, info = _post(webhook, payload, image)
        (log.info if ok else log.warning)("discord %s: %s", title, info)
        if video:
            try:
                clip = _video_for_discord(video)
                if clip is None:
                    log.warning(
                        "discord video: clip missing or too big after shrinking"
                    )
                else:
                    vok, vinfo = _post(
                        webhook,
                        {"username": APP_NAME, "content": t("discord.video")},
                        file=(clip.name, "video/mp4", clip.read_bytes()),
                        timeout=120,
                    )
                    (log.info if vok else log.warning)(
                        "discord video %s (%d KB): %s",
                        clip.name,
                        os.path.getsize(clip) // 1024,
                        vinfo,
                    )
            except Exception:
                log.exception("discord video failed")
        return ok, info

    if wait:
        return run()
    threading.Thread(target=run, daemon=True).start()
    return None
