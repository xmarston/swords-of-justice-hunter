"""
Translations. Texts live in locales/<code>.json as flat {"key": "text"} maps; placeholders use
str.format style ({port}). Spanish is the reference language of the UI, English the fallback
for a key missing from the active language.

    from .i18n import t
    t("pad.port_missing")
    t("pad.ok", board="ESP32-S3", port="COM5")
"""

from __future__ import annotations

import json
import logging
import sys

from .paths import PACKAGE

log = logging.getLogger("i18n")

LOCALES = PACKAGE / "locales"
LANGUAGES = {"es": "Español", "en": "English"}
FALLBACK = "en"

_tables: dict[str, dict[str, str]] = {}
_lang: str | None = None  # active language; None = not chosen yet (system language)


def _table(code: str) -> dict[str, str]:
    if code not in _tables:
        try:
            _tables[code] = json.loads(
                (LOCALES / f"{code}.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            log.exception("cannot load locale %s", code)
            _tables[code] = {}
    return _tables[code]


def system_language() -> str:
    """ "es" when the Windows display language is Spanish, else "en"."""
    if sys.platform == "win32":
        try:
            import ctypes

            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "es" if (lang_id & 0x3FF) == 0x0A else "en"
        except Exception:  # noqa: BLE001
            return "en"
    return "en"


def set_language(code: str | None) -> str:
    """Choose the language: "es" or "en"; "" or anything unknown means the system language."""
    global _lang
    _lang = code if code in LANGUAGES else system_language()
    return _lang


def language() -> str:
    """The active language code."""
    return _lang if _lang is not None else set_language("")


def t(key: str, /, **kw) -> str:
    """Text for `key` in the active language, else English, else the key itself."""
    text = _table(language()).get(key)
    if text is None:
        text = _table(FALLBACK).get(key)
    if text is None:
        return key
    if kw:
        try:
            return text.format(**kw)
        except (KeyError, IndexError, ValueError):
            log.warning("bad placeholders for %s: %r", key, kw)
    return text


def strings() -> dict[str, str]:
    """Every text of the active language (English where it has none), for the UI."""
    return {**_table(FALLBACK), **_table(language())}
