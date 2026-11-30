"""Translations.

Texts live in locales/<code>.json as flat {"key": "text"} maps; placeholders use
str.format style ({port}). Spanish is the reference language of the UI, English the fallback
for a key missing from the active language.

    from sojhunter.i18n import t
    t("pad.port_missing")
    t("pad.ok", board="ESP32-S3", port="COM5")

Keys must be written as literal `t("key")` calls: tests/test_i18n.py finds the keys the
code uses by scanning for them.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
from dataclasses import dataclass

from sojhunter.paths import PACKAGE

log = logging.getLogger(__name__)

LOCALES = PACKAGE / "locales"
LANGUAGES = {"es": "Español", "en": "English"}
FALLBACK = "en"

_SPANISH_PRIMARY_LANG_ID = 0x0A  # low 10 bits of a Windows language id
_tables: dict[str, dict[str, str]] = {}


@dataclass
class _Active:
    code: str | None = None  # None = not chosen yet: the system language


_active = _Active()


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
    """The system language: "es" when the Windows display language is Spanish, else "en"."""
    if os.name == "nt":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        except (AttributeError, OSError):
            return "en"
        return "es" if (lang_id & 0x3FF) == _SPANISH_PRIMARY_LANG_ID else "en"
    return "en"


def set_language(code: str | None) -> str:
    """Choose the language: "es" or "en"; "" or anything unknown means the system language."""
    _active.code = code if code in LANGUAGES else system_language()
    return _active.code


def language() -> str:
    """The active language code."""
    return _active.code if _active.code is not None else set_language("")


def t(key: str, /, **kw: object) -> str:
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
