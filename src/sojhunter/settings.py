"""User settings, stored in data/settings.json.

The file is kept out of the code because it holds the Discord webhook. This module owns
three things: the shape of the settings (`Settings`, `DEFAULTS`), reading and writing the
file (`load`, `save`), and checking a change asked for by the UI (`apply_patch`).
"""

from __future__ import annotations

import json
import logging
import math
import threading
from typing import TYPE_CHECKING, Any, TypedDict, cast

from sojhunter import i18n
from sojhunter.i18n import t
from sojhunter.paths import DATA

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

log = logging.getLogger(__name__)

PATH = DATA / "settings.json"
WEBHOOK_PREFIX = "https://discord.com/api/webhooks/"
NEAR_MISS_RANGE = (
    0.3,
    0.95,
)  # below 0.3 every encounter counts; from 1.0 the hunt stops anyway
CAMP_SLOTS = 10  # positions of Camp in the X menu: 0-4 top row, 5-9 bottom row
VERSION_MAX = 20  # longest version text kept for update_dismissed
SUMMARY_HOURS = (1, 3, 6)  # choices for the Discord summary interval


class Settings(TypedDict):
    """Every setting, with the JSON keys of settings.json and of /api/state."""

    port: str  # serial port of the ESP32, chosen in the app
    capture: str  # DirectShow name of the capture card, chosen in the app
    profile: str  # id of the hunt profile in use (data/profiles/<id>.json)
    camp_slot: int  # position of Camp in the X menu
    max_encounters: int | None  # None = no limit
    beep: bool
    save_clip: bool
    switch_capture: bool  # on a shiny/odd stop, hold Capture so the Switch saves 30 s
    lan: bool  # also serve the UI to phones on the same network
    discord_webhook: str
    language: str  # "" = the system language, else "es" or "en"
    # Discord alerts (design option 2). A possible shiny is always sent.
    discord_problems: (
        bool  # error stops, and the console falling asleep with a shiny waiting
    )
    discord_near: bool  # near misses, with their clip
    discord_summary: bool  # a summary every discord_summary_hours while hunting
    discord_summary_hours: int  # one of SUMMARY_HOURS
    setup_done: bool  # the first-run page has been completed
    near_miss_clips: bool  # keep a clip of normal encounters whose sparkles came close
    near_miss_at: float  # ...from this sparkle score (the hunt stops at 1.0)
    check_updates: bool  # look for a newer release on GitHub at start and once a day
    update_dismissed: str  # the release whose notice the user closed ("" = none)


DEFAULTS: Settings = {
    "port": "",
    "capture": "",
    "profile": "",
    "camp_slot": 9,
    "max_encounters": None,
    "beep": True,
    "save_clip": True,
    "switch_capture": True,
    "lan": False,
    "discord_webhook": "",
    "language": "",
    "discord_problems": True,
    "discord_near": False,
    "discord_summary": False,
    "discord_summary_hours": 3,
    "setup_done": False,
    "near_miss_clips": True,
    "near_miss_at": 0.8,
    "check_updates": True,
    "update_dismissed": "",
}

_DEFAULTS: dict[str, Any] = dict(DEFAULTS)
_BOOL_KEYS = (
    "beep",
    "save_clip",
    "switch_capture",
    "lan",
    "setup_done",
    "near_miss_clips",
    "check_updates",
    "discord_problems",
    "discord_near",
    "discord_summary",
)
_LOCKED_WHILE_RUNNING = ("port", "capture", "camp_slot")
_save_lock = threading.Lock()


# ---------------------------------------------------------------------- file
def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_slot(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value < CAMP_SLOTS
    )


# What a stored value must look like; keys not listed must match their default's type.
_CHECKS: dict[str, Callable[[object], bool]] = {
    "camp_slot": _is_slot,
    "max_encounters": lambda v: v is None or _is_int(v),
    "discord_summary_hours": lambda v: v in SUMMARY_HOURS and _is_int(v),
    "near_miss_at": _is_number,
    "update_dismissed": lambda v: isinstance(v, str) and len(v) <= VERSION_MAX,
}


def _valid(key: str, value: object) -> bool:
    check = _CHECKS.get(key)
    if check is not None:
        return check(value)
    return type(value) is type(_DEFAULTS[key])


def _build(data: Mapping[str, Any], source: str) -> Settings:
    """Defaults, overridden by the known keys of `data` that hold a sensible value."""
    merged = dict(_DEFAULTS)
    for key, value in data.items():
        if key not in _DEFAULTS:
            continue
        if _valid(key, value):
            merged[key] = value
        else:
            log.warning("%s: ignoring bad value for %s: %r", source, key, value)
    return cast("Settings", merged)


def load() -> Settings:
    """Read data/settings.json: defaults for what is missing, or for everything if unreadable."""
    if not PATH.exists():
        return _build({}, "settings")
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        log.exception("cannot read %s: using the defaults", PATH)
        return _build({}, "settings")
    if not isinstance(data, dict):
        log.error("%s does not hold a JSON object: using the defaults", PATH)
        return _build({}, "settings")
    return _build(_migrate(data), str(PATH.name))


def _migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Carry settings of older versions over to the keys that replaced them."""
    out = dict(data)
    every = out.pop("discord_every", None)  # 0.3: a progress message every N encounters
    if "discord_summary" not in out and _is_int(every) and every > 0:
        out["discord_summary"] = True
    return out


def save(data: Mapping[str, Any]) -> Settings:
    """Write the known keys of `data` (defaults for the rest) and return what was written.

    The file is replaced in one step, so a crash never leaves it half written.
    """
    clean = _build(data, "save")
    tmp = PATH.with_name(PATH.name + ".tmp")
    with _save_lock:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        try:
            tmp.write_text(
                json.dumps(clean, indent=1, ensure_ascii=False), encoding="utf-8"
            )
            tmp.replace(PATH)  # atomic: readers see the old file or the new one
        finally:
            tmp.unlink(missing_ok=True)
    return clean


def near_miss_at(s: Mapping[str, object]) -> float | None:
    """Sparkle score from which a normal encounter's clip is kept, or None when that is off."""
    if not s.get("near_miss_clips"):
        return None
    raw = s.get("near_miss_at")
    v = float(raw) if _is_number(raw) else float(_DEFAULTS["near_miss_at"])  # type: ignore[arg-type]
    lo, hi = NEAR_MISS_RANGE
    return min(max(v, lo), hi)


# ---------------------------------------------------------------------- changes from the UI
def _to_int(raw: object) -> int | None:
    """An integer from a number or numeric text, else None (booleans are not numbers)."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, float):
        return int(raw) if math.isfinite(raw) else None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            return None
    return None


def _to_float(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _decimal(x: float) -> str:
    """A number as the active language writes it (Spanish uses a decimal comma)."""
    text = str(x)
    return text.replace(".", ",") if i18n.language() == "es" else text


def apply_patch(
    current: Settings, body: object, *, running: bool
) -> tuple[Settings, str | None]:
    """Check a settings change from the UI and apply it to a copy of `current`.

    Args:
        current: The settings now in force.
        body: The decoded JSON the UI sent; only the keys it holds are changed.
        running: Whether a hunt is running. The port, the capture card and the Camp
            position cannot change then; they are ignored.

    Returns:
        (new settings, None), or (`current`, the message to show) when a value is wrong:
        a change is applied whole or not at all. Unknown keys are dropped.
    """
    if not isinstance(body, dict):
        return current, t("settings.bad_body")
    patch: dict[str, Any] = {
        k: v
        for k, v in body.items()
        if k in _DEFAULTS and not (running and k in _LOCKED_WHILE_RUNNING)
    }
    new: dict[str, Any] = dict(current)
    for step in (
        _patch_text,
        _patch_flags,
        _patch_camp_slot,
        _patch_counts,
        _patch_near_miss,
        _patch_webhook,
        _patch_language,
    ):
        error = step(new, patch)
        if error:
            return current, error
    return cast("Settings", new), None


def _patch_text(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    for key in ("port", "capture", "update_dismissed"):
        if key in patch:
            if not _valid(key, patch[key]):
                return t("settings.bad_value", name=key)
            new[key] = patch[key]
    return None


def _patch_flags(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    for key in _BOOL_KEYS:
        if key in patch:
            if not isinstance(
                patch[key], bool
            ):  # the text "false" must not become True
                return t("settings.bad_value", name=key)
            new[key] = patch[key]
    return None


def _patch_camp_slot(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    if "camp_slot" in patch:
        slot = _to_int(patch["camp_slot"])
        if slot is None or not 0 <= slot < CAMP_SLOTS:
            return t("settings.camp_range")
        new["camp_slot"] = slot
    return None


def _patch_counts(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    """max_encounters: junk or a number below 1 means "no limit".

    discord_summary_hours must be one of SUMMARY_HOURS.
    """
    if "max_encounters" in patch:
        raw = patch["max_encounters"]
        v = None if raw is None or raw == "" else _to_int(raw)
        new["max_encounters"] = v if v and v > 0 else None
    if "discord_summary_hours" in patch:
        hours = _to_int(patch["discord_summary_hours"])
        if hours not in SUMMARY_HOURS:
            return t("settings.bad_value", name="discord_summary_hours")
        new["discord_summary_hours"] = hours
    return None


def _patch_near_miss(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    if "near_miss_at" in patch:
        lo, hi = NEAR_MISS_RANGE
        raw = _to_float(patch["near_miss_at"])
        v = round(raw, 2) if raw is not None and math.isfinite(raw) else None
        if v is None or not lo <= v <= hi:
            return t("settings.near_miss_range", low=_decimal(lo), high=_decimal(hi))
        new["near_miss_at"] = v
    return None


def _patch_webhook(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    if "discord_webhook" in patch:
        raw = patch["discord_webhook"]
        if not isinstance(raw, str):
            return t("settings.bad_value", name="discord_webhook")
        webhook = raw.strip()
        if webhook and not webhook.startswith(WEBHOOK_PREFIX):
            return t("settings.bad_webhook")
        new["discord_webhook"] = webhook
    return None


def _patch_language(new: dict[str, Any], patch: dict[str, Any]) -> str | None:
    if "language" in patch:
        lang = patch["language"]
        if not isinstance(lang, str) or lang not in ("", *i18n.LANGUAGES):
            return t("settings.bad_language")
        new["language"] = lang
    return None
