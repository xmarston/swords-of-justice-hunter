"""Checking the ESP32 controller: is it plugged in, does it answer, does the Switch see it."""

from __future__ import annotations

import logging
import time
from typing import Any, NotRequired, TypedDict

import serial.tools.list_ports

from sojhunter.device import controller as c
from sojhunter.device.pabotbase import PABotBase
from sojhunter.i18n import t

log = logging.getLogger(__name__)

OPEN_ATTEMPTS = 4  # Windows lists a new port a moment before it can be opened
OPEN_RETRY_WAIT = 1.0  # seconds between attempts
CONSOLE_WAIT = (
    6.0  # seconds the console may take to accept a freshly plugged controller
)
CONSOLE_POLL = 0.3
CONSOLE_SEES_PAD = 2  # bit of the device status: the Switch has mounted the controller


class PadStatus(TypedDict):
    """Result of a controller check, as the UI shows it."""

    level: str  # "checking", "ok", "warn" or "bad"
    key: str  # locale key and kw are kept so the text can be redone if the language changes
    kw: dict[str, Any]
    text: str
    port: str | None
    time: float | None
    reset: NotRequired[bool]  # the ESP32 was just restarted


def status(level: str, key: str, device: str | None, **kw: Any) -> PadStatus:  # noqa: ANN401 - placeholders of any type
    """A status whose text is the locale entry `key` filled with `kw`."""
    return {
        "level": level,
        "key": key,
        "kw": kw,
        "text": t(key, **kw),
        "port": device,
        "time": time.time(),
    }


def checking(port: str | None = None) -> PadStatus:
    """The "check in progress" status shown until a check ends."""
    if port is None:
        return {**status("checking", "pad.checking", None), "time": None}
    return {**status("checking", "pad.checking_port", port, port=port), "time": None}


def port_listed(port: str) -> bool:
    """Whether Windows lists `port` right now."""
    return port in {p.device for p in serial.tools.list_ports.comports()}


def _open(port: str) -> PABotBase | None:
    for attempt in range(OPEN_ATTEMPTS):
        dev = PABotBase(port)
        try:
            dev.open()
        except Exception:  # noqa: BLE001 - a flaky USB link can raise anything: retry, then report
            if attempt == OPEN_ATTEMPTS - 1:
                return None
            time.sleep(OPEN_RETRY_WAIT)
        else:
            return dev
    return None


def _console_sees(dev: PABotBase) -> bool:
    """Poll the device status until the Switch has mounted the controller or time is up."""
    deadline = time.monotonic() + CONSOLE_WAIT
    while True:
        try:
            st = dev.status()
        except Exception:  # noqa: BLE001 - a status that cannot be read counts as "not yet"
            st = 0
        if st & CONSOLE_SEES_PAD:
            return True
        if time.monotonic() > deadline:
            return False
        time.sleep(CONSOLE_POLL)


def _precheck(port: str) -> PadStatus | None:
    if not port:
        return status("bad", "pad.port_missing", port)
    if not port_listed(port):
        return status("bad", "pad.not_connected", port, port=port)
    return None


def probe_pad(port: str, *, fix: bool = False) -> PadStatus:
    """Check the controller port without pressing anything.

    Identifies the ESP32 and asks whether the Switch sees it; never changes the
    controller mode or pairing.

    Args:
        port: The serial port, e.g. "COM5".
        fix: Restart an ESP32 the console does not see (like replugging it; sends no
            input to the game).
    """
    try:
        return _probe(port, fix=fix)
    except Exception:
        log.exception("controller check on %r failed", port)
        return status("bad", "pad.no_response", port, port=port)


def _probe(port: str, *, fix: bool) -> PadStatus:
    problem = _precheck(port)
    if problem:
        return problem
    dev = _open(port)
    if dev is None:
        return status("bad", "pad.cannot_open", port, port=port)
    try:
        try:
            info = dev.handshake()
        except Exception:  # noqa: BLE001 - any failure of the handshake means "no answer"
            return status("bad", "pad.no_response", port, port=port)
        if _console_sees(dev):
            return status("ok", "pad.ok", port, board=info["board"], port=port)
    finally:
        dev.close()
    if not fix:
        return status("warn", "pad.not_seen", port, port=port)
    return _reset_and_recheck(port, info["board"])


def _reset_and_recheck(port: str, board: str) -> PadStatus:
    log.info("controller not seen by the console: resetting the ESP32 on %s", port)
    try:
        c.hard_reset(port)
    except Exception:
        log.exception("reset failed")
    if probe_pad(port)["level"] == "ok":
        return {
            **status("ok", "pad.reset_ok", port, board=board, port=port),
            "reset": True,
        }
    return status("warn", "pad.reset_failed", port, port=port)
