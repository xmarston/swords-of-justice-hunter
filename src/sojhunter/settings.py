"""User settings, stored in data/settings.json (kept out of the code: it holds the Discord webhook)."""

from __future__ import annotations

import json

from .paths import DATA

PATH = DATA / "settings.json"

DEFAULTS = {
    "port": "",                 # serial port of the ESP32, chosen in the app
    "capture": "",              # DirectShow name of the capture card, chosen in the app
    "profile": "",              # id of the hunt profile in use (data/profiles/<id>.json)
    "camp_slot": 9,             # position of Camp in the X menu: 0-4 top row, 5-9 bottom row
    "max_encounters": None,     # None = no limit
    "beep": True,
    "save_clip": True,
    "switch_capture": True,     # on a shiny/odd stop, hold Capture so the Switch saves its last 30 s
    "lan": False,               # also serve the UI to phones on the same network
    "discord_webhook": "",
    "language": "",             # "" = the system language, else "es" or "en"
    "discord_every": 0,         # also post a progress message every N encounters (0 = never)
    "setup_done": False,        # the first-run page has been completed
}


def load() -> dict:
    data = dict(DEFAULTS)
    if PATH.exists():
        try:
            data.update(json.loads(PATH.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            pass
    return data


def save(data: dict) -> dict:
    clean = dict(DEFAULTS)
    clean.update({k: v for k, v in data.items() if k in DEFAULTS})
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(clean, indent=1, ensure_ascii=False), encoding="utf-8")
    return clean
