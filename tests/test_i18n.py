"""Translations: both languages have the same keys and placeholders, every key the code uses
exists, and t() formats and falls back.
"""

from __future__ import annotations

import json
import pathlib
import re

from sojhunter import i18n

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "sojhunter"
ES = json.loads((SRC / "locales" / "es.json").read_text(encoding="utf-8"))
EN = json.loads((SRC / "locales" / "en.json").read_text(encoding="utf-8"))

PLACEHOLDER = re.compile(r"\{(\w*)\}")
# t("key") / i18n.t("key") / T("key") with a literal key ...
CALL = re.compile(r"""(?<![\w.])(?:i18n\.)?[tT]\(\s*["']([A-Za-z_]+\.[\w.]+)["']""")
# ... and any other string literal that looks like a key (keys passed to helpers, returned, stored)
NAMESPACES = (
    "pad|capture|manual|start|profile|settings|discord|stop|phase|stop_title|ui|odds"
)
LITERAL = re.compile(rf"""["']((?:{NAMESPACES})\.[a-z0-9_]+)["']""")
NOT_KEYS = {"settings.json"}
# Keys the UI builds from a value: "phase." + phase, "stop_title." + kind
DYNAMIC = [
    "phase." + p
    for p in (
        "start",
        "open_menu",
        "xmenu",
        "entering",
        "camp",
        "camp_menu_open",
        "camp_menu",
        "leaving",
        "encounter",
        "flee",
        "fleeing",
        "resetting",
        "stopped",
        "starting",
    )
] + ["stop_title." + k for k in ("shiny", "check", "error", "user")]


def used_keys() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in SRC.rglob("*"):
        if path.suffix not in (".py", ".js") or "locales" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for rx in (CALL, LITERAL):
            for m in rx.finditer(text):
                if m.group(1) not in NOT_KEYS:
                    found.setdefault(m.group(1), set()).add(path.name)
    return found


def test_same_keys():
    assert set(ES) == set(EN), sorted(set(ES) ^ set(EN))


def test_same_placeholders():
    for key in ES:
        a, b = (
            sorted(PLACEHOLDER.findall(ES[key])),
            sorted(PLACEHOLDER.findall(EN[key])),
        )
        assert a == b, (key, a, b)
        assert "" not in a, (key, "positional {} placeholder")


def test_no_empty_texts():
    assert all(v.strip() for v in ES.values())
    assert all(v.strip() for v in EN.values())


def test_t_formats():
    i18n.set_language("es")
    assert i18n.t("pad.in_use", port="COM5") == "En uso por la caza (COM5)."
    i18n.set_language("en")
    assert i18n.t("pad.in_use", port="COM5") == "In use by the hunt (COM5)."
    assert i18n.language() == "en"
    assert i18n.t("no.such.key") == "no.such.key"
    # A missing placeholder leaves the text as it is.
    assert i18n.t("pad.in_use") == EN["pad.in_use"]


def test_a_key_missing_from_the_language_falls_back_to_english(monkeypatch):
    monkeypatch.setitem(
        i18n._tables, "en", {**i18n._table("en"), "test.only_en": "only {x}"}
    )
    monkeypatch.setitem(i18n._tables, "es", dict(i18n._table("es")))
    i18n.set_language("es")
    assert i18n.t("test.only_en", x=1) == "only 1"
    assert i18n.strings()["test.only_en"] == "only {x}"


def test_a_missing_locale_file_is_logged_and_empty(monkeypatch, caplog):
    monkeypatch.setattr(i18n, "_tables", {})
    monkeypatch.setattr(i18n, "LOCALES", pathlib.Path("no-such-folder"))
    with caplog.at_level("ERROR", logger="sojhunter.i18n"):
        assert i18n.t("ui.start") == "ui.start"
    assert "cannot load locale" in caplog.text


def test_set_language():
    assert i18n.set_language("es") == "es"
    assert i18n.language() == "es"
    assert i18n.set_language("en") == "en"
    assert i18n.set_language("") == i18n.system_language()
    assert i18n.set_language("xx") == i18n.system_language()
    assert i18n.system_language() in i18n.LANGUAGES
    assert set(i18n.LANGUAGES) == {"es", "en"}
    i18n.set_language("es")
    assert i18n.strings()["ui.start"] == "Iniciar caza"
    i18n.set_language("en")
    assert i18n.strings()["ui.start"] == "Start hunt"


def test_code_keys_exist():
    used = used_keys()
    assert used, "the scan found no keys at all"
    missing = {k: sorted(v) for k, v in used.items() if k not in ES or k not in EN}
    assert not missing, missing
    for key in DYNAMIC:
        assert key in ES, key
        assert key in EN, key


def test_html_keys_exist():
    html = (SRC / "ui" / "index.html").read_text(encoding="utf-8")
    keys = re.findall(r'data-i18n(?:-[a-z-]+)?="([^"]+)"', html)
    assert keys
    missing = sorted({k for k in keys if k not in ES or k not in EN})
    assert not missing, missing


def test_every_key_is_used():
    """A key nobody uses is a leftover (or a typo in the code that the other tests would miss)."""
    html = (SRC / "ui" / "index.html").read_text(encoding="utf-8")
    used = (
        set(used_keys())
        | set(re.findall(r'data-i18n(?:-[a-z-]+)?="([^"]+)"', html))
        | set(DYNAMIC)
    )
    unused = sorted(set(ES) - used)
    assert not unused, unused


def test_spanish_html_matches_es_json():
    """The page's own text is Spanish: it must say what es.json says (it shows until the UI loads)."""
    html = (SRC / "ui" / "index.html").read_text(encoding="utf-8")
    for key, text in re.findall(r'data-i18n="([^"]+)"[^>]*>([^<]+)<', html):
        assert ES[key] == text.strip(), (key, ES[key], text)
