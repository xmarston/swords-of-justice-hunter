"""Tests for the PABotBase framing and client, against an in-memory serial port."""

from __future__ import annotations

import queue
import random
import struct
import threading
import time
from typing import TYPE_CHECKING

import pytest
import serial

from sojhunter.device import pabotbase as pb

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


# ---------------------------------------------------------------- framing
def frame(msg_type: int, body: bytes = b"") -> bytes:
    return pb.encode_frame(msg_type, body)


def test_crc32c_known_vector() -> None:
    # The standard CRC-32C check value, undone from its final xor.
    assert pb.crc32c_raw(b"123456789") ^ 0xFFFFFFFF == 0xE3069283
    assert pb.crc32c_raw(b"") == 0xFFFFFFFF


def test_encode_frame_layout() -> None:
    data = frame(0x41, b"\x01\x02\x03\x04")
    total = pb.OVERHEAD + 4
    assert len(data) == total
    assert data[0] == (~total) & 0xFF
    assert data[1] == 0x41
    assert data[2:6] == b"\x01\x02\x03\x04"
    assert struct.unpack("<I", data[-4:])[0] == pb.crc32c_raw(data[:-4])


def test_encode_frame_rejects_oversize() -> None:
    frame(0x41, bytes(pb.MAX_PACKET - pb.OVERHEAD))  # exactly the limit
    with pytest.raises(ValueError, match="too large"):
        frame(0x41, bytes(pb.MAX_PACKET - pb.OVERHEAD + 1))


def test_parser_round_trip_byte_by_byte() -> None:
    parser = pb.FrameParser()
    out: list[tuple[int, bytes]] = []
    for byte in frame(0x14, b"\x05\x00\x00\x00\xaa"):
        out += parser.feed(bytes([byte]))
    assert out == [(0x14, b"\x05\x00\x00\x00\xaa")]
    assert parser.take_skipped() == b""


def test_parser_concatenated_frames_in_one_feed() -> None:
    data = frame(0x11, b"\x01\x00\x00\x00") + frame(0x14, b"\x02\x00\x00\x00\x07")
    assert pb.FrameParser().feed(data) == [
        (0x11, b"\x01\x00\x00\x00"),
        (0x14, b"\x02\x00\x00\x00\x07"),
    ]


def test_parser_skips_leading_garbage_and_ascii() -> None:
    parser = pb.FrameParser()
    log_line = b"E (123) boot: ready\r\n"
    out = parser.feed(log_line + frame(0x11, b"\x01\x00\x00\x00"))
    assert out == [(0x11, b"\x01\x00\x00\x00")]
    assert parser.take_skipped() == log_line
    assert parser.take_skipped() == b""  # cleared


def test_parser_corrupt_crc_then_resync() -> None:
    bad = bytearray(frame(0x11, b"\x01\x00\x00\x00"))
    bad[-1] ^= 0xFF
    good = frame(0x14, b"\x02\x00\x00\x00\x07")
    parser = pb.FrameParser()
    assert parser.feed(bytes(bad) + good) == [(0x14, b"\x02\x00\x00\x00\x07")]
    assert parser.take_skipped() == bytes(bad)


def test_parser_oversize_length_is_junk() -> None:
    too_big = bytes([(~(pb.MAX_PACKET + 1)) & 0xFF]) + bytes(80)
    good = frame(0x11, b"\x01\x00\x00\x00")
    parser = pb.FrameParser()
    assert parser.feed(too_big + good) == [(0x11, b"\x01\x00\x00\x00")]


def test_parser_waits_for_the_rest_of_a_frame() -> None:
    data = frame(0x11, b"\x01\x00\x00\x00")
    parser = pb.FrameParser()
    assert parser.feed(data[:5]) == []
    assert parser.take_skipped() == b""
    assert parser.feed(data[5:]) == [(0x11, b"\x01\x00\x00\x00")]


class _ReferenceParser:
    """The original byte-at-a-time implementation (pop(0) per skipped byte)."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.skipped = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self.buf += data
        frames = []
        while self.buf:
            first = self.buf[0]
            length = (~first) & 0xFF
            if first == 0x00 or length < pb.OVERHEAD or length > pb.MAX_PACKET:
                self.skipped.append(self.buf.pop(0))
                continue
            if length > len(self.buf):
                break
            data_ = bytes(self.buf[:length])
            (crc,) = struct.unpack_from("<I", data_, length - 4)
            if pb.crc32c_raw(data_[:-4]) != crc:
                self.skipped.append(self.buf.pop(0))
                continue
            del self.buf[:length]
            frames.append((data_[1], data_[2:-4]))
        return frames


def test_parser_matches_the_reference_on_random_streams() -> None:
    rng = random.Random(1234)  # noqa: S311 - seeded test data
    for _ in range(60):
        stream = bytearray()
        for _ in range(rng.randint(1, 12)):
            kind = rng.random()
            if kind < 0.5:
                stream += frame(
                    rng.choice([0x11, 0x14, 0x21]), rng.randbytes(rng.randint(0, 20))
                )
            elif kind < 0.7:
                bad = bytearray(frame(0x11, rng.randbytes(4)))
                bad[rng.randrange(len(bad))] ^= 0x55
                stream += bad
            else:
                stream += rng.randbytes(rng.randint(1, 30))
        new, ref = pb.FrameParser(), _ReferenceParser()
        pos = 0
        while pos < len(stream):
            step = rng.randint(1, 40)
            chunk = bytes(stream[pos : pos + step])
            pos += step
            assert new.feed(chunk) == ref.feed(chunk)
            assert bytes(new.buf) == bytes(ref.buf)
        assert bytes(new.skipped) == bytes(ref.skipped)


def test_parser_resync_over_a_lot_of_junk_is_fast() -> None:
    parser = pb.FrameParser()
    junk = bytes(200_000)  # zero bytes can never start a frame
    started = time.perf_counter()
    assert parser.feed(junk + frame(0x11, b"\x01\x00\x00\x00")) == [
        (0x11, b"\x01\x00\x00\x00")
    ]
    assert time.perf_counter() - started < 2.0
    assert len(parser.take_skipped()) == len(junk)


# ---------------------------------------------------------------- fake serial device
class FakeSerial:
    """Stands in for serial.Serial: bytes written go to `handler`, replies are queued."""

    instances: list[FakeSerial] = []  # noqa: RUF012 - test registry
    handler: Callable[[FakeSerial, bytes], None] | None = None

    def __init__(self) -> None:
        self.port = ""
        self.baudrate = 0
        self.timeout = 0.01
        self.write_timeout = 1.0
        self.rtscts = False
        self.dsrdtr = False
        self.dtr = False
        self.rts = False
        self.is_open = False
        self.written: list[bytes] = []
        self.inbound: queue.Queue[bytes | Exception] = queue.Queue()
        self.fail_close = False
        self.lock = threading.Lock()
        FakeSerial.instances.append(self)

    def open(self) -> None:
        self.is_open = True

    def close(self) -> None:
        self.is_open = False
        if self.fail_close:
            raise serial.SerialException("close failed")

    def read(self, size: int = 1) -> bytes:
        try:
            item = self.inbound.get(timeout=self.timeout)
        except queue.Empty:
            return b""
        if isinstance(item, Exception):
            raise item
        return item[:size] if len(item) > size else item

    def write(self, data: bytes) -> int:
        with self.lock:
            self.written.append(bytes(data))
        if FakeSerial.handler is not None:
            FakeSerial.handler(self, bytes(data))
        return len(data)

    def push(self, data: bytes) -> None:
        self.inbound.put(data)

    def frames(self) -> list[tuple[int, bytes]]:
        with self.lock:
            data = b"".join(self.written)
        return pb.FrameParser().feed(data)


def _seq(body: bytes) -> bytes:
    return body[:4]


def make_device(
    *,
    ack_requests: bool = True,
    ack_commands: bool = True,
    finish_commands: bool = True,
    replies: dict[int, tuple[int, bytes]] | None = None,
) -> Callable[[FakeSerial, bytes], None]:
    """A scripted PABotBase peer answering each frame the client writes."""
    table = replies or {}

    def handler(ser: FakeSerial, data: bytes) -> None:
        for msg_type, body in pb.FrameParser().feed(data):
            seq = _seq(body)
            if 0x10 <= msg_type <= 0x1F:
                continue  # the client acking something we sent
            if msg_type >= 0x80:
                if ack_commands:
                    ser.push(frame(pb.ACK_COMMAND, seq))
                if finish_commands:
                    ser.push(
                        frame(pb.REQ_COMMAND_FINISHED, struct.pack("<I", 1000) + seq)
                    )
                continue
            if not ack_requests:
                continue
            if msg_type in table:
                ack_type, extra = table[msg_type]
                ser.push(frame(ack_type, seq + extra))
            else:
                ser.push(frame(pb.ACK_REQUEST, seq))

    return handler


@pytest.fixture(autouse=True)
def fake_serial(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[FakeSerial]]:
    FakeSerial.instances = []
    FakeSerial.handler = None
    monkeypatch.setattr(pb.serial, "Serial", FakeSerial)
    yield FakeSerial
    FakeSerial.handler = None


@pytest.fixture
def dev() -> Iterator[pb.PABotBase]:
    FakeSerial.handler = make_device()
    device = pb.PABotBase("COM-FAKE")
    device.open()
    yield device
    device.close()


def fake_of(device: pb.PABotBase) -> FakeSerial:
    assert isinstance(device.ser, FakeSerial)
    return device.ser


# ---------------------------------------------------------------- client
def test_serial_is_configured_without_flow_control() -> None:
    device = pb.PABotBase("COM9", 9600)
    ser = fake_of(device)
    assert (ser.port, ser.baudrate) == ("COM9", 9600)
    assert ser.rtscts is False
    assert ser.dsrdtr is False
    assert ser.dtr is True
    assert ser.rts is True


def test_request_acked(dev: pb.PABotBase) -> None:
    msg_type, body = dev.request(pb.REQ_STATUS)
    assert msg_type == pb.ACK_REQUEST
    assert struct.unpack_from("<I", body)[0] == 1
    assert dev._pending == {}


def test_request_timeout_keeps_the_request_pending_and_retransmitted() -> None:
    FakeSerial.handler = make_device(ack_requests=False)
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        with pytest.raises(pb.DeviceError, match="timed out"):
            device.request(pb.REQ_STATUS, timeout=0.35)
        assert list(device._pending) == [1]  # no seqnum gap for the device
        ser = fake_of(device)
        assert len(ser.written) >= 2  # sent, then retransmitted while waiting
        count = len(ser.written)
        time.sleep(0.3)
        assert len(ser.written) > count  # still resent until it is acked
    finally:
        device.close()


def test_typed_requests() -> None:
    FakeSerial.handler = make_device(
        replies={
            pb.REQ_PROTOCOL_VERSION: (pb.ACK_REQUEST_I32, struct.pack("<I", 2024)),
            pb.REQ_PROGRAM_ID: (pb.ACK_REQUEST_I8, b"\x12"),
            pb.REQ_PROGRAM_NAME: (pb.ACK_REQUEST_DATA, b"SwSh"),
        }
    )
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        assert device.request_u32(pb.REQ_PROTOCOL_VERSION) == 2024
        assert device.request_u8(pb.REQ_PROGRAM_ID) == 0x12
        assert device.request_data(pb.REQ_PROGRAM_NAME) == b"SwSh"
    finally:
        device.close()


def test_handshake() -> None:
    FakeSerial.handler = make_device(
        replies={
            pb.REQ_PROTOCOL_VERSION: (pb.ACK_REQUEST_I32, struct.pack("<I", 2025)),
            pb.REQ_PROGRAM_ID: (pb.ACK_REQUEST_I8, b"\x12"),
            pb.REQ_PROGRAM_VERSION: (pb.ACK_REQUEST_I32, struct.pack("<I", 7)),
            pb.REQ_PROGRAM_NAME: (pb.ACK_REQUEST_DATA, b"PABotBase-S3"),
            pb.REQ_CONTROLLER_LIST: (
                pb.ACK_REQUEST_DATA,
                struct.pack("<II", 0x1010, 0x1011) + b"\x99",  # trailing partial word
            ),
            pb.REQ_QUEUE_SIZE: (pb.ACK_REQUEST_I8, b"\x40"),
            pb.REQ_READ_CONTROLLER_MODE: (
                pb.ACK_REQUEST_I32,
                struct.pack("<I", 0x1010),
            ),
        }
    )
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        assert device.handshake() == {
            "protocol": 2025,
            "program_id": 0x12,
            "board": "ESP32-S3",
            "firmware": 7,
            "name": "PABotBase-S3",
            "controllers": [0x1010, 0x1011],
            "queue_size": 0x40,
            "controller_mode": 0x1010,
        }
    finally:
        device.close()


def test_unknown_board_is_reported() -> None:
    replies = {
        pb.REQ_PROTOCOL_VERSION: (pb.ACK_REQUEST_I32, struct.pack("<I", 1)),
        pb.REQ_PROGRAM_ID: (pb.ACK_REQUEST_I8, b"w"),
        pb.REQ_PROGRAM_VERSION: (pb.ACK_REQUEST_I32, struct.pack("<I", 1)),
        pb.REQ_PROGRAM_NAME: (pb.ACK_REQUEST_DATA, b"x"),
        pb.REQ_CONTROLLER_LIST: (pb.ACK_REQUEST_DATA, b""),
        pb.REQ_QUEUE_SIZE: (pb.ACK_REQUEST_I8, b"\b"),
        pb.REQ_READ_CONTROLLER_MODE: (pb.ACK_REQUEST_I32, struct.pack("<I", 0)),
    }
    FakeSerial.handler = make_device(replies=replies)
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        assert device.handshake()["board"] == "unknown 0x77"
    finally:
        device.close()


def test_wired_state_payload_bytes(dev: pb.PABotBase) -> None:
    dev.wired_state(0x0150, buttons=0x2004, dpad=2, lx=1, ly=2, rx=3, ry=4)
    dev.wait_idle(2.0)
    (msg_type, body) = next(
        f for f in fake_of(dev).frames() if f[0] == pb.CMD_NS2_WIRED_STATE
    )
    assert msg_type == 0x90
    assert body[:4] == struct.pack("<I", 1)
    assert body[4:] == bytes([0x50, 0x01, 0x04, 0x20, 2, 1, 2, 3, 4])


def test_wired_state_defaults_are_neutral(dev: pb.PABotBase) -> None:
    dev.wired_state(80)
    dev.wait_idle(2.0)
    body = next(f for f in fake_of(dev).frames() if f[0] == 0x90)[1]
    assert body[4:] == bytes([80, 0, 0, 0, pb.DPAD_NONE] + [pb.STICK_CENTRE] * 4)


def test_command_runs_until_finished(dev: pb.PABotBase) -> None:
    pending = dev.command(pb.CMD_NS2_WIRED_STATE, bytes(9))
    assert pending.done.wait(2.0)
    dev.wait_idle(2.0)
    assert dev._pending == {}
    # the client acks the "finished" message it received
    acks = [f for f in fake_of(dev).frames() if f[0] == pb.ACK_REQUEST]
    assert acks
    assert struct.unpack_from("<I", acks[0][1])[0] == 1000


def test_command_queue_limit() -> None:
    FakeSerial.handler = make_device(finish_commands=False)
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        for _ in range(device.max_unfinished):
            device.command(pb.CMD_NS2_WIRED_STATE, bytes(9))
        with pytest.raises(pb.DeviceError, match="queue stuck"):
            device.command(pb.CMD_NS2_WIRED_STATE, bytes(9), timeout=0.05)
        with pytest.raises(pb.DeviceError, match="did not finish"):
            device.wait_idle(0.05)
    finally:
        device.close()


def test_commands_from_many_threads_reach_the_wire_in_seq_order() -> None:
    FakeSerial.handler = make_device()
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:

        def worker() -> None:
            for _ in range(40):
                device.wired_state(10)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        device.wait_idle(5.0)
        seqs = [
            struct.unpack_from("<I", body)[0]
            for msg_type, body in fake_of(device).frames()
            if msg_type == pb.CMD_NS2_WIRED_STATE
        ]
        assert len(seqs) >= 160
        assert seqs == sorted(seqs)
    finally:
        device.close()


def test_stop_all_clears_queue_and_sends_stop() -> None:
    FakeSerial.handler = make_device(finish_commands=False)
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        device.wired_state(1000)
        device.wired_state(1000)
        device.stop_all()
        assert device._pending == {}
        assert pb.REQ_STOP in [f[0] for f in fake_of(device).frames()]
    finally:
        device.close()


def test_fatal_error_message_fails_waiters() -> None:
    FakeSerial.handler = make_device(
        replies={pb.REQ_STATUS: (pb.ERR_DISCONNECTED, b"")}
    )
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        with pytest.raises(pb.DeviceError, match="disconnected by console"):
            device.request(pb.REQ_STATUS, timeout=2.0)
        assert device.fatal == "disconnected by console"
        with pytest.raises(pb.DeviceError, match="disconnected"):
            device.request(pb.REQ_STATUS)
        with pytest.raises(pb.DeviceError, match="disconnected"):
            device.command(pb.CMD_NS2_WIRED_STATE, bytes(9))
        with pytest.raises(pb.DeviceError, match="disconnected"):
            device.wait_idle()
    finally:
        device.close()


def test_serial_read_failure_is_fatal_and_wakes_waiters() -> None:
    FakeSerial.handler = make_device(ack_requests=False)
    device = pb.PABotBase("COM-FAKE")
    device.open()
    try:
        errors: list[Exception] = []

        def waiter() -> None:
            try:
                device.request(pb.REQ_STATUS, timeout=5.0)
            except pb.DeviceError as e:
                errors.append(e)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.05)
        fake_of(device).inbound.put(serial.SerialException("unplugged"))
        t.join(3.0)
        assert not t.is_alive()
        assert errors
        assert "serial read failed" in str(errors[0])
        assert device.fatal is not None
    finally:
        device.close()


def test_reader_survives_handler_errors_by_going_fatal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeSerial.handler = make_device(ack_requests=False)
    device = pb.PABotBase("COM-FAKE")

    def boom(*_args: object) -> None:
        raise RuntimeError("bug in handler")

    monkeypatch.setattr(device, "_on_message", boom)
    device.open()
    try:
        fake_of(device).push(frame(pb.INFO_STRING, b"hello"))
        deadline = time.monotonic() + 2.0
        while device.fatal is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert device.fatal is not None
        assert "reader failed" in device.fatal
        with pytest.raises(pb.DeviceError):
            device.request(pb.REQ_STATUS)
    finally:
        device.close()


def test_info_and_error_messages_become_events(dev: pb.PABotBase) -> None:
    ser = fake_of(dev)
    ser.push(frame(pb.INFO_STRING, b"hello"))
    ser.push(frame(pb.INFO_I32_LABEL, struct.pack("<I", 5) + b"count"))
    ser.push(frame(pb.INFO_H32_LABEL, struct.pack("<I", 255) + b"mask"))
    ser.push(frame(pb.INFO_NS1_RUMBLE, b"\x00\x00\x00\x00"))  # ignored
    ser.push(frame(pb.ERR_WARNING, struct.pack("<I", 9)))
    deadline = time.monotonic() + 2.0
    while len(dev.events) < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    texts = [text for _, text in dev.events]
    assert texts[:3] == ["hello", "count: 5", "mask: 0x000000ff"]
    assert texts[3].startswith("error 0x07")
    assert dev.fatal is None


def test_ack_of_unknown_seq_is_ignored(dev: pb.PABotBase) -> None:
    fake_of(dev).push(frame(pb.ACK_REQUEST, struct.pack("<I", 999)))
    dev.request(pb.REQ_STATUS)  # still works afterwards
    assert dev.fatal is None


def test_open_resets_state_and_close_is_idempotent() -> None:
    FakeSerial.handler = make_device()
    device = pb.PABotBase("COM-FAKE")
    device.fatal = "stale"
    device._seq = 77
    device.open()
    try:
        assert device.fatal is None
        assert device._seq == 1
        device.request(pb.REQ_STATUS)
    finally:
        device.close()
    device.close()
    assert not fake_of(device).is_open


def test_open_closes_the_port_if_threads_cannot_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = pb.PABotBase("COM-FAKE")

    class Exploding(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(pb.threading, "Thread", Exploding)
    with pytest.raises(RuntimeError, match="can't start"):
        device.open()
    assert not fake_of(device).is_open
    assert device._threads == []


def test_close_logs_instead_of_swallowing(caplog: pytest.LogCaptureFixture) -> None:
    device = pb.PABotBase("COM-FAKE")
    device.open()
    fake_of(device).fail_close = True
    with caplog.at_level("WARNING", logger=pb.log.name):
        device.close()
    assert "closing COM-FAKE failed" in caplog.text


def test_context_manager() -> None:
    FakeSerial.handler = make_device()
    with pb.PABotBase("COM-FAKE") as device:
        assert fake_of(device).is_open
    assert not fake_of(device).is_open


def test_message_constants_are_still_module_level() -> None:
    assert pb.CMD_NS2_WIRED_STATE == 0x90
    assert pb.ERR_DISCONNECTED == 0x08
    assert pb.CONTROLLER_NAMES[0x1010] == "NS2 Wired Controller"
    assert pb.PROGRAM_IDS[0x12] == "ESP32-S3"
