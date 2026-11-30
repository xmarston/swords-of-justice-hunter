"""Friendly button API on top of the PABotBase wired-controller command.

Button and d-pad constants match the bit layout of the wired state command
(see `sojhunter.device.pabotbase.CMD_NS2_WIRED_STATE`).
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Self

import serial

from sojhunter.device.pabotbase import DPAD_NONE, DeviceError, HandshakeInfo, PABotBase

if TYPE_CHECKING:
    from types import TracebackType

log = logging.getLogger(__name__)

Y, B, A, X = 1 << 0, 1 << 1, 1 << 2, 1 << 3
L, R, ZL, ZR = 1 << 4, 1 << 5, 1 << 6, 1 << 7
MINUS, PLUS, LCLICK, RCLICK = 1 << 8, 1 << 9, 1 << 10, 1 << 11
HOME, CAPTURE = 1 << 12, 1 << 13

UP, UP_RIGHT, RIGHT, DOWN_RIGHT, DOWN, DOWN_LEFT, LEFT, UP_LEFT, NONE = range(9)
assert NONE == DPAD_NONE  # noqa: S101 - guards the two copies of the constant

STATUS_READY = 1 << 1  # status word bit: USB mounted on the console
DEFAULT_HOLD_MS = 80
DEFAULT_RELEASE_MS = 80
READY_POLL_S = 0.2
RESET_BAUD = 115200
RESET_HOLD_S = 0.2  # how long EN is held low
RESET_BOOT_S = 1.0  # the console mounts the rebooted board in < 1 s

BUTTON_NAMES: dict[str, int] = {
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
DPAD_NAMES: dict[str, int] = {"UP": UP, "RIGHT": RIGHT, "DOWN": DOWN, "LEFT": LEFT}


def hard_reset(port: str) -> None:
    """Restart the ESP32 like its RESET button (normal boot, not download mode).

    This goes through the DTR/RTS lines of the board's CH343 USB-serial chip. To
    the console it is the same as replugging the controller. It sends no input;
    the console swallows the first button press afterwards (it uses it to take
    the controller back), so callers must verify that press.
    """
    with serial.Serial() as s:
        s.port, s.baudrate = port, RESET_BAUD
        s.dtr = s.rts = False  # both released: EN high, IO0 high
        s.open()
        s.dtr = False  # IO0 high -> normal boot
        s.rts = True  # EN low -> held in reset
        time.sleep(RESET_HOLD_S)
        s.rts = False  # EN high -> boots
    time.sleep(RESET_BOOT_S)


def _empty_info() -> HandshakeInfo:
    return HandshakeInfo(
        protocol=0,
        program_id=0,
        board="",
        firmware=0,
        name="",
        controllers=[],
        queue_size=0,
        controller_mode=0,
    )


class Controller:
    """A wired Switch controller driven through a PABotBase device.

    Inputs are queued on the device; call `wait` to block until they have
    happened. Use it as a context manager to connect and close automatically.

    Attributes:
        dev: The underlying `PABotBase` (check ``dev.fatal`` for device errors).
        info: What the handshake read from the device; blank before `connect`.
    """

    def __init__(self, port: str) -> None:
        self.dev = PABotBase(port)
        self.info: HandshakeInfo = _empty_info()

    def connect(self, ready_timeout: float = 10.0) -> Self:
        """Open the port, handshake and wait until the console has mounted the pad.

        Raises:
            DeviceError: If the device does not answer or is not ready in time.
                The port is closed again in every failure case.
        """
        self.dev.open()
        try:
            self.info = self.dev.handshake()
            self._wait_ready(ready_timeout)
        except BaseException:
            self.dev.close()  # never leave the port held after a failed connect
            raise
        return self

    def _wait_ready(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while not self.dev.status() & STATUS_READY:
            if time.monotonic() > deadline:
                raise DeviceError("controller not ready on the console")
            time.sleep(READY_POLL_S)

    def close(self) -> None:
        """Clear the device queue (best effort) and close the port."""
        try:
            self.dev.stop_all()
        except (DeviceError, serial.SerialException, OSError):
            log.debug("stop_all failed while closing", exc_info=True)
        finally:
            self.dev.close()

    def __enter__(self) -> Self:
        return self.connect()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # -- inputs (queued; call wait() to block until they have happened) --
    def _hold_then_release(
        self, hold_ms: int, release_ms: int, *, buttons: int = 0, dpad: int = DPAD_NONE
    ) -> None:
        self.dev.wired_state(hold_ms, buttons=buttons, dpad=dpad)
        if release_ms:
            self.dev.wired_state(release_ms)

    def press(
        self,
        buttons: int,
        hold_ms: int = DEFAULT_HOLD_MS,
        release_ms: int = DEFAULT_RELEASE_MS,
    ) -> None:
        """Hold ``buttons`` (OR of the button constants), then release for ``release_ms``."""
        self._hold_then_release(hold_ms, release_ms, buttons=buttons)

    def dpad(
        self,
        direction: int,
        hold_ms: int = DEFAULT_HOLD_MS,
        release_ms: int = DEFAULT_RELEASE_MS,
    ) -> None:
        """Hold a d-pad ``direction`` (UP, DOWN, ...), then release for ``release_ms``."""
        self._hold_then_release(hold_ms, release_ms, dpad=direction)

    def idle(self, ms: int) -> None:
        """Do nothing for ``ms`` milliseconds."""
        self.dev.wired_state(ms)

    def wait(self, timeout: float = 10.0) -> None:
        """Block until every queued input has been played."""
        self.dev.wait_idle(timeout)

    def stop(self) -> None:
        """Drop everything queued on the device."""
        self.dev.stop_all()
