"""Friendly button API on top of the PABotBase wired-controller command."""

from __future__ import annotations

import time

import serial

from sojhunter.device.pabotbase import DeviceError, PABotBase

Y, B, A, X = 1 << 0, 1 << 1, 1 << 2, 1 << 3
L, R, ZL, ZR = 1 << 4, 1 << 5, 1 << 6, 1 << 7
MINUS, PLUS, LCLICK, RCLICK = 1 << 8, 1 << 9, 1 << 10, 1 << 11
HOME, CAPTURE = 1 << 12, 1 << 13

UP, UP_RIGHT, RIGHT, DOWN_RIGHT, DOWN, DOWN_LEFT, LEFT, UP_LEFT, NONE = range(9)

BUTTON_NAMES = {
    "Y": Y,
    "B": B,
    "A": A,
    "X": X,
    "L": L,
    "R": R,
    "ZL": ZL,
    "ZR": ZR,
    "MINUS": MINUS,
    "PLUS": PLUS,
    "HOME": HOME,
    "CAPTURE": CAPTURE,
}
DPAD_NAMES = {"UP": UP, "RIGHT": RIGHT, "DOWN": DOWN, "LEFT": LEFT}


def hard_reset(port: str):
    """Restart the ESP32 like its RESET button (normal boot, not download mode), through the
    DTR/RTS lines of the board's CH343 USB-serial chip. To the console this is the same as
    replugging the controller. It sends no input; the console swallows the first button press
    afterwards (it uses it to take the controller back), so callers must verify that press.
    """
    s = serial.Serial()
    s.port, s.baudrate = port, 115200
    s.dtr = s.rts = False  # both released: EN high, IO0 high
    s.open()
    try:
        s.dtr = False  # IO0 high -> normal boot
        s.rts = True  # EN low -> held in reset
        time.sleep(0.2)
        s.rts = False  # EN high -> boots; the console mounts it in < 1 s
    finally:
        s.close()
    time.sleep(1.0)


class Controller:
    def __init__(self, port: str):
        self.dev = PABotBase(port)
        self.info: dict = {}

    def connect(self, ready_timeout: float = 10.0):
        self.dev.open()
        try:
            self.info = self.dev.handshake()
            deadline = time.monotonic() + ready_timeout
            while not (
                self.dev.status() & 2
            ):  # bit1 = ready (USB mounted on the console)
                if time.monotonic() > deadline:
                    raise DeviceError("controller not ready on the console")
                time.sleep(0.2)
        except BaseException:
            self.dev.close()  # never leave the port held after a failed connect
            raise
        return self

    def close(self):
        try:
            self.dev.stop_all()
        except Exception:
            pass
        self.dev.close()

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    # -- inputs (queued; call wait() to block until they have happened) --
    def press(self, buttons: int, hold_ms: int = 80, release_ms: int = 80):
        self.dev.wired_state(hold_ms, buttons=buttons)
        if release_ms:
            self.dev.wired_state(release_ms)

    def dpad(self, direction: int, hold_ms: int = 80, release_ms: int = 80):
        self.dev.wired_state(hold_ms, dpad=direction)
        if release_ms:
            self.dev.wired_state(release_ms)

    def idle(self, ms: int):
        self.dev.wired_state(ms)

    def wait(self, timeout: float = 10.0):
        self.dev.wait_idle(timeout)

    def stop(self):
        self.dev.stop_all()
