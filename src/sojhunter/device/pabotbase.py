"""Client for the PABotBase serial protocol of the Pokémon Automation firmware.

The firmware runs on an ESP32 / ESP32-S3 acting as a Switch controller.

Wire format (both directions):
    byte 0      ~total_len (inverted length of the whole frame)
    byte 1      message type
    bytes 2..   body (little-endian; first field is a u32 seqnum)
    last 4      CRC-32C (Castagnoli, reflected, init 0xFFFFFFFF, NO final xor), LE

Message classes by type:
    0x00-0x0F error, 0x10-0x1F ack, 0x20-0x3F info,
    0x40-0x7F request (acked), 0x80-0xFF command (acked + "finished" later)

Derived from Pokémon Automation (https://github.com/PokemonAutomation/Arduino-Source),
MIT License, Copyright (c) 2021 Alexander J. Yee. See NOTICE.md. The framing and
message ids follow ``CommonFramework/PABotBase`` and ``ClientSource/Connection``
in that repository.
"""

from __future__ import annotations

import logging
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Self, TypedDict

import serial

if TYPE_CHECKING:
    from types import TracebackType

log = logging.getLogger(__name__)

BAUD_RATE = 115200
OVERHEAD = 6  # length byte + type byte + CRC32
MAX_PACKET = 64
RETRANSMIT_S = 0.10
SERIAL_READ_TIMEOUT_S = 0.01
SERIAL_WRITE_TIMEOUT_S = 1.0
SERIAL_READ_SIZE = 256
CLOSE_JOIN_S = 1.0
SEQNUM_PAYLOAD_SIZE = 4  # every body starts with a u32 seqnum
DEFAULT_REQUEST_TIMEOUT_S = 3.0
DEFAULT_COMMAND_TIMEOUT_S = 5.0
DEFAULT_IDLE_TIMEOUT_S = 10.0
QUEUE_POLL_S = 0.002
IDLE_POLL_S = 0.005
DPAD_NONE = 8
STICK_CENTRE = 128

# ---- message ids ------------------------------------------------------------
ERR_READY = 0x00
ERR_INVALID_MESSAGE = 0x01
ERR_CHECKSUM_MISMATCH = 0x02
ERR_INVALID_TYPE = 0x03
ERR_INVALID_REQUEST = 0x04
ERR_MISSED_REQUEST = 0x05
ERR_COMMAND_DROPPED = 0x06
ERR_WARNING = 0x07
ERR_DISCONNECTED = 0x08

ACK_COMMAND = 0x10
ACK_REQUEST = 0x11
ACK_REQUEST_I8 = 0x12
ACK_REQUEST_I16 = 0x13
ACK_REQUEST_I32 = 0x14
ACK_REQUEST_DATA = 0x1F

INFO_I32 = 0x20
INFO_DATA = 0x21
INFO_STRING = 0x23
INFO_I32_LABEL = 0x24
INFO_H32_LABEL = 0x25
INFO_NS1_RUMBLE = 0x30

REQ_SEQNUM_RESET = 0x40
REQ_PROTOCOL_VERSION = 0x41
REQ_PROGRAM_VERSION = 0x42
REQ_PROGRAM_ID = 0x43
REQ_PROGRAM_NAME = 0x44
REQ_CONTROLLER_LIST = 0x45
REQ_QUEUE_SIZE = 0x46
REQ_READ_CONTROLLER_MODE = 0x47
REQ_CHANGE_CONTROLLER_MODE = 0x48
REQ_RESET_TO_CONTROLLER = 0x49
REQ_COMMAND_FINISHED = 0x4A
REQ_STOP = 0x4B
REQ_NEXT_CMD_INTERRUPT = 0x4C
REQ_STATUS = 0x50
REQ_READ_MAC_ADDRESS = 0x51

CMD_NS1_WIRELESS_BUTTONS = 0xA0
# Wired controller state (used by the ESP32-S3 in USB "wired controller" mode).
# body: u32 seqnum, u16 ms, u8 buttons0, u8 buttons1, u8 dpad (0-7, 8=none, |0x80 = C),
#       u8 lx, u8 ly, u8 rx, u8 ry   (sticks 0..255, centre 128)
# buttons (u16): Y=1<<0 B=1<<1 A=1<<2 X=1<<3 L=1<<4 R=1<<5 ZL=1<<6 ZR=1<<7
#                MINUS=1<<8 PLUS=1<<9 LCLICK=1<<10 RCLICK=1<<11 HOME=1<<12 CAPTURE=1<<13
# dpad: UP=0 UP_RIGHT=1 RIGHT=2 DOWN_RIGHT=3 DOWN=4 DOWN_LEFT=5 LEFT=6 UP_LEFT=7 NONE=8
CMD_NS2_WIRED_STATE = 0x90

PROGRAM_IDS = {0x10: "ESP32", 0x12: "ESP32-S3", 0x20: "Pico W", 0x21: "Pico 2 W"}
CONTROLLER_NAMES = {
    0x0000: "None",
    0x0100: "HID Keyboard",
    0x1000: "NS1 Wired Controller",
    0x1001: "NS1 Wired Pro Controller",
    0x1002: "NS1 Wireless Pro Controller",
    0x1003: "NS1 Left Joy-Con",
    0x1004: "NS1 Right Joy-Con",
    0x1010: "NS2 Wired Controller",
    0x1011: "NS2 Wired Pro Controller",
    0x1012: "NS2 Wireless Pro Controller",
    0x1013: "NS2 Left Joy-Con",
    0x1014: "NS2 Right Joy-Con",
}
NS1_WIRELESS_PRO = 0x1002


# ---- framing ----------------------------------------------------------------
def _make_crc32c_table() -> list[int]:
    table: list[int] = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        table.append(c)
    return table


_CRC_TABLE = _make_crc32c_table()


def crc32c_raw(data: bytes, crc: int = 0xFFFFFFFF) -> int:
    """CRC-32C with init 0xFFFFFFFF and no final xor (what PABotBase uses)."""
    for b in data:
        crc = _CRC_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc


def encode_frame(msg_type: int, body: bytes) -> bytes:
    """Build a wire frame: inverted length, type, body, CRC-32C.

    Raises:
        ValueError: If the frame would exceed `MAX_PACKET` bytes.
    """
    total = OVERHEAD + len(body)
    if total > MAX_PACKET:
        raise ValueError(f"frame too large: {total} > {MAX_PACKET}")
    head = bytes([(~total) & 0xFF, msg_type]) + body
    return head + struct.pack("<I", crc32c_raw(head))


class FrameParser:
    """Incremental receiver that resyncs one byte at a time like the PC app."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.skipped = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        """Add received bytes; return the complete, CRC-valid frames as (type, body).

        Bytes that cannot start a valid frame are dropped one at a time (see
        `take_skipped`), so a corrupt frame costs only its first byte.
        """
        self.buf += data
        frames: list[tuple[int, bytes]] = []
        buf = self.buf
        end = len(buf)
        pos = 0  # consumed prefix; trimmed once at the end so resync is O(n)
        while pos < end:
            first = buf[pos]
            length = (~first) & 0xFF
            if first == 0x00 or length < OVERHEAD or length > MAX_PACKET:
                self.skipped.append(first)
                pos += 1
                continue
            if length > end - pos:
                break
            frame = bytes(buf[pos : pos + length])
            (crc,) = struct.unpack_from("<I", frame, length - 4)
            if crc32c_raw(frame[:-4]) != crc:
                self.skipped.append(first)
                pos += 1
                continue
            pos += length
            frames.append((frame[1], frame[2:-4]))
        del buf[:pos]
        return frames

    def take_skipped(self) -> bytes:
        """Return and clear the bytes dropped while resyncing."""
        out = bytes(self.skipped)
        self.skipped.clear()
        return out


# ---- client -----------------------------------------------------------------
class DeviceError(Exception):
    """The device did not answer, disconnected, or reported a protocol failure."""


class HandshakeInfo(TypedDict):
    """What `PABotBase.handshake` reads from the device."""

    protocol: int
    program_id: int
    board: str
    firmware: int
    name: str
    controllers: list[int]
    queue_size: int
    controller_mode: int


class _QueueFullError(Exception):
    """The device already holds `PABotBase.max_unfinished` commands."""


@dataclass
class _Pending:
    seqnum: int
    frame: bytes
    sent_at: float
    is_command: bool
    acked: bool = False
    reply: tuple[int, bytes] | None = None  # (type, body)
    done: threading.Event = field(default_factory=threading.Event)


class PABotBase:
    """A connection to a PABotBase device over a serial port.

    Requests (`request`, `handshake`, `status`) block until acked. Commands
    (`command`, `wired_state`) are queued on the device; `wait_idle` blocks
    until they have all finished. A reader thread parses incoming frames and a
    retransmitter thread resends anything not acked within `RETRANSMIT_S`.
    Once `fatal` is set every pending and later call fails with `DeviceError`.

    Attributes:
        fatal: Why the connection is unusable, or None.
        events: (time, text) pairs for info and error messages from the device.
    """

    def __init__(self, port: str, baud: int = BAUD_RATE) -> None:
        self.port_name = port
        # dsrdtr/rtscts off; pyserial asserts DTR and RTS at open and we never toggle them.
        self.ser = serial.Serial()
        self.ser.port = port
        self.ser.baudrate = baud
        self.ser.timeout = SERIAL_READ_TIMEOUT_S
        self.ser.write_timeout = SERIAL_WRITE_TIMEOUT_S
        self.ser.rtscts = False
        self.ser.dsrdtr = False
        self.ser.dtr = True
        self.ser.rts = True

        self._seq = 1
        self._pending: dict[int, _Pending] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._parser = FrameParser()
        self._stop = threading.Event()
        self.fatal: str | None = None
        self.events: list[tuple[float, str]] = []  # info/error messages from the device
        self._threads: list[threading.Thread] = []

    # -- lifecycle --
    def open(self) -> None:
        """Open the port and start the reader and retransmitter threads.

        Starts from a clean state (seqnum 1, nothing pending, no fatal error).
        If anything fails the port is closed again before the error propagates.
        """
        self.ser.open()
        try:
            with self._lock:
                self._seq = 1
                self._pending.clear()
            self._parser = FrameParser()
            self.fatal = None
            self._stop.clear()
            for target in (self._reader, self._retransmitter):
                t = threading.Thread(target=target, daemon=True)
                t.start()
                self._threads.append(t)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Stop the threads and close the port. Safe to call more than once."""
        self._stop.set()
        for t in self._threads:
            t.join(timeout=CLOSE_JOIN_S)
        self._threads.clear()
        try:
            self.ser.close()
        except (serial.SerialException, OSError):
            log.warning("closing %s failed", self.port_name, exc_info=True)

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # -- low level --
    def _write(self, frame: bytes) -> None:
        with self._write_lock:
            self.ser.write(frame)

    def _event(self, text: str) -> None:
        self.events.append((time.time(), text))
        log.info("device: %s", text)

    def _set_fatal(self, reason: str) -> None:
        self.fatal = reason
        self._event(reason)
        self._fail_all()

    def _reader(self) -> None:
        while not self._stop.is_set():
            try:
                data = self.ser.read(SERIAL_READ_SIZE)
            except (serial.SerialException, OSError) as e:
                self._set_fatal(f"serial read failed: {e}")
                return
            if not data:
                continue
            try:
                for msg_type, body in self._parser.feed(data):
                    self._on_message(msg_type, body)
                skipped = self._parser.take_skipped()
            except Exception as e:
                log.exception("reader failed handling device data")
                self._set_fatal(f"reader failed: {e!r}")
                return
            if skipped:
                text = skipped.decode("ascii", errors="replace").strip()
                log.debug("skipped %d non-frame bytes: %r", len(skipped), text[:120])

    def _retransmitter(self) -> None:
        while not self._stop.wait(RETRANSMIT_S):
            now = time.monotonic()
            with self._lock:
                unacked = sorted(
                    (p for p in self._pending.values() if not p.acked),
                    key=lambda p: p.seqnum,
                )
                if not unacked or any(now - p.sent_at < RETRANSMIT_S for p in unacked):
                    continue
                for p in unacked:
                    p.sent_at = now
            for p in unacked:
                log.debug("retransmit seq=%d", p.seqnum)
                try:
                    self._write(p.frame)
                except (serial.SerialException, OSError):
                    log.debug("retransmit seq=%d failed", p.seqnum, exc_info=True)

    def _fail_all(self) -> None:
        with self._lock:
            for p in self._pending.values():
                p.done.set()

    def _on_message(self, msg_type: int, body: bytes) -> None:  # noqa: C901, PLR0912 - flat dispatch on message type
        seq = (
            struct.unpack_from("<I", body, 0)[0]
            if len(body) >= SEQNUM_PAYLOAD_SIZE
            else None
        )

        if 0x10 <= msg_type <= 0x1F:  # ack
            with self._lock:
                p = self._pending.get(seq) if seq is not None else None
                if p is None:
                    return
                p.acked = True
                p.reply = (msg_type, body)
                if not p.is_command:
                    del self._pending[p.seqnum]
                    p.done.set()
            return

        if msg_type == REQ_COMMAND_FINISHED:
            # Always ack, even duplicates / unknown commands.
            self._write(encode_frame(ACK_REQUEST, body[:4]))
            if len(body) >= 8:
                cmd_seq = struct.unpack_from("<I", body, 4)[0]
                with self._lock:
                    p = self._pending.pop(cmd_seq, None)
                if p:
                    p.done.set()
            return

        if msg_type <= 0x0F:
            if msg_type == ERR_MISSED_REQUEST and seq == 1:
                self.fatal = (
                    "device lost state (missed seqnum 1): it rebooted or reconnected"
                )
                self._fail_all()
            elif msg_type == ERR_DISCONNECTED:
                self.fatal = "disconnected by console"
                self._fail_all()
            elif msg_type == ERR_INVALID_TYPE:
                self.fatal = "protocol incompatibility (invalid type)"
                self._fail_all()
            self._event(f"error 0x{msg_type:02x} body={body.hex()}")
            return

        if msg_type == INFO_STRING:
            self._event(body.decode("ascii", errors="replace"))
        elif msg_type in (INFO_I32_LABEL, INFO_H32_LABEL) and len(body) >= 4:
            value = struct.unpack_from("<I", body, 0)[0]
            label = body[4:].decode("ascii", errors="replace")
            self._event(
                f"{label}: {value}"
                if msg_type == INFO_I32_LABEL
                else f"{label}: 0x{value:08x}"
            )
        elif msg_type == INFO_NS1_RUMBLE:
            pass  # rumble updates are noise for us
        else:
            self._event(f"info 0x{msg_type:02x} body={body.hex()}")

    # -- requests --
    def _submit(self, msg_type: int, payload: bytes, *, is_command: bool) -> _Pending:
        """Number, register and send a message.

        Raises:
            _QueueFullError: For a command, if `max_unfinished` are already queued.

        The seqnum is allocated and the frame written under one lock, so frames
        reach the wire in seqnum order even with several threads sending.
        """
        with self._write_lock:
            with self._lock:
                if is_command:
                    unfinished = sum(1 for p in self._pending.values() if p.is_command)
                    if unfinished >= self.max_unfinished:
                        raise _QueueFullError
                seq = self._seq
                self._seq += 1
                frame = encode_frame(msg_type, struct.pack("<I", seq) + payload)
                p = _Pending(seq, frame, time.monotonic(), is_command=is_command)
                self._pending[seq] = p
            self.ser.write(frame)
        return p

    def request(
        self,
        msg_type: int,
        payload: bytes = b"",
        timeout: float = DEFAULT_REQUEST_TIMEOUT_S,
    ) -> tuple[int, bytes]:
        """Send a request and wait for its ack.

        Returns:
            The ack as (message type, body); the body starts with the seqnum.

        Raises:
            DeviceError: On a fatal device error, no ack within ``timeout``, or
                no reply. A timed-out request stays pending and keeps being resent
                until acked, so the device never waits on a missing seqnum.
        """
        if self.fatal:
            raise DeviceError(self.fatal)
        p = self._submit(msg_type, payload, is_command=False)
        if not p.done.wait(timeout):
            raise DeviceError(
                f"request 0x{msg_type:02x} (seq {p.seqnum}) timed out after {timeout}s"
            )
        if self.fatal:
            raise DeviceError(self.fatal)
        if p.reply is None:
            raise DeviceError(f"request 0x{msg_type:02x} (seq {p.seqnum}) got no reply")
        return p.reply

    def request_u8(
        self,
        msg_type: int,
        payload: bytes = b"",
        timeout: float = DEFAULT_REQUEST_TIMEOUT_S,
    ) -> int:
        """Request whose ack carries one byte after the seqnum."""
        _, body = self.request(msg_type, payload, timeout)
        return body[SEQNUM_PAYLOAD_SIZE]

    def request_u32(
        self,
        msg_type: int,
        payload: bytes = b"",
        timeout: float = DEFAULT_REQUEST_TIMEOUT_S,
    ) -> int:
        """Request whose ack carries a u32 after the seqnum."""
        _, body = self.request(msg_type, payload, timeout)
        return int(struct.unpack_from("<I", body, SEQNUM_PAYLOAD_SIZE)[0])

    def request_data(
        self,
        msg_type: int,
        payload: bytes = b"",
        timeout: float = DEFAULT_REQUEST_TIMEOUT_S,
    ) -> bytes:
        """Request whose ack carries raw data after the seqnum."""
        _, body = self.request(msg_type, payload, timeout)
        return body[SEQNUM_PAYLOAD_SIZE:]

    # -- high level, read-only --
    def handshake(self) -> HandshakeInfo:
        """Read-only identification. Does not change controller mode or pairing."""
        self.request(REQ_SEQNUM_RESET)
        protocol = self.request_u32(REQ_PROTOCOL_VERSION)
        pid = self.request_u8(REQ_PROGRAM_ID)
        firmware = self.request_u32(REQ_PROGRAM_VERSION)
        name = self.request_data(REQ_PROGRAM_NAME).decode("ascii", errors="replace")
        raw = self.request_data(REQ_CONTROLLER_LIST)
        controllers = [
            struct.unpack_from("<I", raw, i)[0]
            for i in range(0, len(raw) - len(raw) % 4, 4)
        ]
        return {
            "protocol": protocol,
            "program_id": pid,
            "board": PROGRAM_IDS.get(pid, f"unknown 0x{pid:02x}"),
            "firmware": firmware,
            "name": name,
            "controllers": controllers,
            "queue_size": self.request_u8(REQ_QUEUE_SIZE),
            "controller_mode": self.request_u32(REQ_READ_CONTROLLER_MODE),
        }

    def status(self) -> int:
        """The device's status word (bit 1 = USB mounted on the console)."""
        return self.request_u32(REQ_STATUS)

    # -- commands --
    max_unfinished = 8  # never more than this many queued on the device

    def command(
        self,
        msg_type: int,
        payload: bytes,
        timeout: float = DEFAULT_COMMAND_TIMEOUT_S,
    ) -> _Pending:
        """Queue a command. Returns its pending entry; .done is set when the device finishes it."""
        if self.fatal:
            raise DeviceError(self.fatal)
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self._submit(msg_type, payload, is_command=True)
            except _QueueFullError:
                pass
            if time.monotonic() > deadline:
                raise DeviceError("device command queue stuck")
            time.sleep(QUEUE_POLL_S)

    def wait_idle(self, timeout: float = DEFAULT_IDLE_TIMEOUT_S) -> None:
        """Block until every queued command has finished."""
        deadline = time.monotonic() + timeout
        while True:
            if self.fatal:
                raise DeviceError(self.fatal)
            with self._lock:
                if not any(p.is_command for p in self._pending.values()):
                    return
            if time.monotonic() > deadline:
                raise DeviceError("commands did not finish in time")
            time.sleep(IDLE_POLL_S)

    def stop_all(self) -> None:
        """Clear the device queue immediately (e.g. emergency stop)."""
        with self._lock:
            for p in list(self._pending.values()):
                if not p.is_command:
                    continue
                if p.acked:
                    del self._pending[p.seqnum]
                else:
                    # The device may never have received it. Keep its seqnum alive as a
                    # harmless request so the device doesn't stall waiting for the gap.
                    p.is_command = False
                    p.frame = encode_frame(REQ_PROGRAM_ID, struct.pack("<I", p.seqnum))
                p.done.set()
        self.request(REQ_STOP)

    def wired_state(
        self,
        ms: int,
        buttons: int = 0,
        dpad: int = DPAD_NONE,
        *,
        lx: int = STICK_CENTRE,
        ly: int = STICK_CENTRE,
        rx: int = STICK_CENTRE,
        ry: int = STICK_CENTRE,
    ) -> _Pending:
        """Hold one controller state for `ms` milliseconds (wired controller mode)."""
        payload = struct.pack(
            "<HBBBBBBB", ms, buttons & 0xFF, (buttons >> 8) & 0xFF, dpad, lx, ly, rx, ry
        )
        return self.command(CMD_NS2_WIRED_STATE, payload)
