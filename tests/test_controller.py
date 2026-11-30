"""Tests for the Controller button API, with a stub PABotBase (no serial port)."""

from __future__ import annotations

from typing import Self

import pytest

from sojhunter.device import controller as ctl
from sojhunter.device.pabotbase import DeviceError


class StubDev:
    """Records calls; `status_values` are returned one per status() call."""

    def __init__(self, port: str) -> None:
        self.port = port
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
        self.status_values: list[int] = [ctl.STATUS_READY]
        self.handshake_error: Exception | None = None
        self.stop_error: Exception | None = None
        self.fatal: str | None = None
        self.is_open = False

    def open(self) -> None:
        self.is_open = True
        self.calls.append(("open", (), {}))

    def close(self) -> None:
        self.is_open = False
        self.calls.append(("close", (), {}))

    def handshake(self) -> dict[str, object]:
        if self.handshake_error:
            raise self.handshake_error
        return {"board": "ESP32-S3", "controller_mode": 0x1010}

    def status(self) -> int:
        if len(self.status_values) > 1:
            return self.status_values.pop(0)
        return self.status_values[0]

    def wired_state(self, ms: int, *args: object, **kw: object) -> None:
        self.calls.append(("wired_state", (ms, *args), kw))

    def stop_all(self) -> None:
        self.calls.append(("stop_all", (), {}))
        if self.stop_error:
            raise self.stop_error

    def wait_idle(self, timeout: float) -> None:
        self.calls.append(("wait_idle", (timeout,), {}))


@pytest.fixture
def pad(monkeypatch: pytest.MonkeyPatch) -> ctl.Controller:
    monkeypatch.setattr(ctl, "PABotBase", StubDev)
    monkeypatch.setattr(ctl, "READY_POLL_S", 0.001)
    return ctl.Controller("COM-FAKE")


def stub(pad: ctl.Controller) -> StubDev:
    assert isinstance(pad.dev, StubDev)
    return pad.dev


def states(pad: ctl.Controller) -> list[tuple[object, ...]]:
    return [(c[1][0], c[2]) for c in stub(pad).calls if c[0] == "wired_state"]


def test_button_constants_are_distinct_bits() -> None:
    names = [
        "Y",
        "B",
        "A",
        "X",
        "L",
        "R",
        "ZL",
        "ZR",
        "MINUS",
        "PLUS",
        "LCLICK",
        "RCLICK",
        "HOME",
        "CAPTURE",
    ]
    values = [getattr(ctl, n) for n in names]
    assert values == [1 << i for i in range(14)]
    assert ctl.BUTTON_NAMES["CAPTURE"] == ctl.CAPTURE == 1 << 13
    assert ctl.BUTTON_NAMES["A"] == ctl.A
    assert ctl.DPAD_NAMES == {
        "UP": ctl.UP,
        "RIGHT": ctl.RIGHT,
        "DOWN": ctl.DOWN,
        "LEFT": ctl.LEFT,
    }
    assert ctl.NONE == 8


def test_connect_returns_self_and_stores_info(pad: ctl.Controller) -> None:
    assert pad.connect() is pad
    assert pad.info["board"] == "ESP32-S3"
    assert stub(pad).is_open


def test_connect_waits_for_the_ready_bit(pad: ctl.Controller) -> None:
    stub(pad).status_values = [0, 1, 0, ctl.STATUS_READY]
    pad.connect(ready_timeout=5.0)
    assert stub(pad).status_values == [ctl.STATUS_READY]


def test_connect_times_out_and_closes_the_port(pad: ctl.Controller) -> None:
    stub(pad).status_values = [0]
    with pytest.raises(DeviceError, match="not ready"):
        pad.connect(ready_timeout=0.02)
    assert not stub(pad).is_open


def test_connect_closes_the_port_when_the_handshake_fails(pad: ctl.Controller) -> None:
    stub(pad).handshake_error = DeviceError("no answer")
    with pytest.raises(DeviceError, match="no answer"):
        pad.connect()
    assert not stub(pad).is_open


def test_connect_closes_the_port_on_ctrl_c(pad: ctl.Controller) -> None:
    stub(pad).handshake_error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        pad.connect()
    assert not stub(pad).is_open


def test_press_queues_hold_then_release(pad: ctl.Controller) -> None:
    pad.press(ctl.A | ctl.B)
    assert states(pad) == [
        (80, {"buttons": ctl.A | ctl.B, "dpad": ctl.NONE}),
        (80, {}),
    ]


def test_press_without_release(pad: ctl.Controller) -> None:
    pad.press(ctl.X, hold_ms=200, release_ms=0)
    assert states(pad) == [(200, {"buttons": ctl.X, "dpad": ctl.NONE})]


def test_dpad_queues_hold_then_release(pad: ctl.Controller) -> None:
    pad.dpad(ctl.DOWN, hold_ms=50, release_ms=120)
    assert states(pad) == [(50, {"buttons": 0, "dpad": ctl.DOWN}), (120, {})]


def test_idle_wait_and_stop(pad: ctl.Controller) -> None:
    pad.idle(300)
    pad.wait(4.0)
    pad.stop()
    kinds = [c[0] for c in stub(pad).calls]
    assert kinds == ["wired_state", "wait_idle", "stop_all"]
    assert stub(pad).calls[1][1] == (4.0,)


def test_close_stops_then_closes_even_if_stop_fails(pad: ctl.Controller) -> None:
    stub(pad).stop_error = DeviceError("dead")
    pad.close()
    assert [c[0] for c in stub(pad).calls] == ["stop_all", "close"]


def test_context_manager(pad: ctl.Controller) -> None:
    with pad as same:
        assert same is pad
        assert stub(pad).is_open
    assert not stub(pad).is_open


class FakeSerialLines:
    """Records DTR/RTS changes in order, like the ESP32's reset circuit sees them."""

    def __init__(self) -> None:
        self.__dict__["events"] = []
        self.port = ""
        self.baudrate = 0

    def __setattr__(self, name: str, value: object) -> None:
        if name in {"dtr", "rts"}:
            self.__dict__["events"].append((name, value))
        super().__setattr__(name, value)

    def open(self) -> None:
        self.__dict__["events"].append(("open", None))

    def close(self) -> None:
        self.__dict__["events"].append(("close", None))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def test_hard_reset_pulses_rts_then_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[FakeSerialLines] = []

    def make() -> FakeSerialLines:
        created.append(FakeSerialLines())
        return created[0]

    sleeps: list[float] = []
    monkeypatch.setattr(ctl.serial, "Serial", make)
    monkeypatch.setattr(ctl.time, "sleep", sleeps.append)
    ctl.hard_reset("COM-FAKE")
    (ser,) = created
    assert (ser.port, ser.baudrate) == ("COM-FAKE", ctl.RESET_BAUD)
    events = ser.__dict__["events"]
    assert events[-1] == ("close", None)
    opened = events.index(("open", None))
    after_open = events[opened + 1 : -1]
    assert after_open == [("dtr", False), ("rts", True), ("rts", False)]
    assert sleeps == [ctl.RESET_HOLD_S, ctl.RESET_BOOT_S]


def test_hard_reset_closes_the_port_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    ser = FakeSerialLines()
    monkeypatch.setattr(ctl.serial, "Serial", lambda: ser)

    def explode(_seconds: float) -> None:
        raise RuntimeError("interrupted")

    monkeypatch.setattr(ctl.time, "sleep", explode)
    with pytest.raises(RuntimeError, match="interrupted"):
        ctl.hard_reset("COM-FAKE")
    assert ser.__dict__["events"][-1] == ("close", None)
