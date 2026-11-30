"""Tests for the capture pipeline, with a fake ffmpeg process (no device, no ffmpeg)."""

from __future__ import annotations

import queue
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
import pytest

from sojhunter.vision import capture

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SOI, EOI = b"\xff\xd8", b"\xff\xd9"


def fake_jpeg(payload: bytes = b"x") -> bytes:
    """Not a real image: just correctly delimited."""
    return SOI + payload + EOI


def real_jpeg(value: int, size: tuple[int, int] = (64, 48)) -> bytes:
    img = np.full((size[1], size[0], 3), value, np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return bytes(buf)


# ---------------------------------------------------------------- splitter
STREAM = b"junk" + fake_jpeg(b"one") + b"\x00\x01" + fake_jpeg(b"two") + b"tail"
FRAMES = [fake_jpeg(b"one"), fake_jpeg(b"two")]


def test_splitter_two_frames_in_one_chunk() -> None:
    assert capture.MjpegSplitter().feed(STREAM) == FRAMES


def test_splitter_byte_by_byte() -> None:
    splitter = capture.MjpegSplitter()
    out: list[bytes] = []
    for i in range(len(STREAM)):
        out += splitter.feed(STREAM[i : i + 1])
    assert out == FRAMES


@pytest.mark.parametrize("cut", range(1, len(STREAM)))
def test_splitter_any_chunk_boundary(cut: int) -> None:
    """SOI and EOI may be cut in half by a read."""
    splitter = capture.MjpegSplitter()
    out = splitter.feed(STREAM[:cut]) + splitter.feed(STREAM[cut:])
    assert out == FRAMES


def test_splitter_keeps_a_lone_trailing_ff() -> None:
    splitter = capture.MjpegSplitter()
    assert splitter.feed(b"garbage\xff") == []
    assert splitter.feed(b"\xd8abc\xff\xd9") == [SOI + b"abc" + EOI]


def test_splitter_drops_junk_without_a_marker() -> None:
    splitter = capture.MjpegSplitter()
    assert splitter.feed(b"no markers here") == []
    assert splitter._buf == b""
    assert splitter.feed(b"\xff\xff\xff") == []
    assert splitter._buf == b"\xff"


def test_splitter_discards_bytes_before_an_unfinished_frame() -> None:
    splitter = capture.MjpegSplitter()
    assert splitter.feed(b"junk" + SOI + b"abc") == []
    assert splitter._buf == SOI + b"abc"
    assert splitter.feed(b"def" + EOI + b"more") == [SOI + b"abcdef" + EOI]
    assert splitter._buf == b""  # "more" holds no marker


def test_splitter_restarts_at_a_new_soi_only_after_eoi() -> None:
    # Same as the original loop: an SOI inside a frame is part of that frame.
    out = capture.MjpegSplitter().feed(SOI + b"a" + SOI + b"b" + EOI)
    assert out == [SOI + b"a" + SOI + b"b" + EOI]


def test_splitter_empty_chunk() -> None:
    assert capture.MjpegSplitter().feed(b"") == []


# ---------------------------------------------------------------- fake ffmpeg
class FakeStdout:
    def __init__(self) -> None:
        self.q: queue.Queue[bytes | Exception] = queue.Queue()
        self.closed = False

    def read(self, _size: int) -> bytes:
        item = self.q.get()
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        self.closed = True


class FakePopen:
    """Hands out whatever the test feeds; EOF (b"") when killed."""

    instances: list[FakePopen] = []  # noqa: RUF012 - test registry

    def __init__(self, cmd: list[str], **kwargs: Any) -> None:
        self.cmd = cmd
        self.kwargs = kwargs
        self.stdout: FakeStdout | None = FakeStdout()
        self.returncode: int | None = None
        self.killed = False
        self.wait_raises = False
        FakePopen.instances.append(self)

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        assert self.stdout is not None
        self.stdout.q.put(b"")

    def wait(self, timeout: float | None = None) -> int:
        if self.wait_raises:
            raise subprocess.TimeoutExpired(self.cmd, timeout or 0)
        return self.returncode or 0

    def feed(self, data: bytes) -> None:
        assert self.stdout is not None
        self.stdout.q.put(data)

    @staticmethod
    def end_first() -> None:
        FakePopen.instances[0].end_stream()

    def end_stream(self) -> None:
        """ffmpeg exits by itself (card unplugged, crash)."""
        self.returncode = 1
        assert self.stdout is not None
        self.stdout.q.put(b"")


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing in this module may start ffmpeg."""
    FakePopen.instances = []
    monkeypatch.setattr(capture.subprocess, "Popen", FakePopen)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("test tried to run a real subprocess")

    monkeypatch.setattr(capture.subprocess, "run", refuse)


def wait_for(predicate: Any, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def cap() -> Iterator[tuple[capture.Capture, FakePopen]]:
    """A started Capture whose first frame has already arrived."""
    c = capture.Capture("Fake Card")
    holder: dict[str, FakePopen] = {}

    def first_frame() -> None:
        wait_for(lambda: FakePopen.instances)
        holder["p"] = FakePopen.instances[0]
        holder["p"].feed(real_jpeg(10))

    t = threading.Thread(target=first_frame)
    t.start()
    c.start(timeout=5.0)
    t.join()
    yield c, holder["p"]
    c.stop()


# ---------------------------------------------------------------- Capture
def test_capture_needs_a_device() -> None:
    with pytest.raises(RuntimeError, match="no capture card"):
        capture.Capture("")


def test_capture_command_line() -> None:
    c = capture.Capture("Elgato HD60", 1280, 720, 30)
    assert "video=Elgato HD60" in c.cmd
    assert c.cmd[c.cmd.index("-video_size") + 1] == "1280x720"
    assert c.cmd[c.cmd.index("-framerate") + 1] == "30"
    assert c.cmd[-3:] == ["-f", "image2pipe", "pipe:1"] or c.cmd[-1] == "pipe:1"


def test_start_gets_first_frame_and_stop_is_idempotent(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, proc = cap
    assert c.alive
    assert c.count == 1
    assert proc.kwargs["bufsize"] == 0
    c.stop()
    assert proc.killed
    assert not c.alive
    assert proc.stdout is not None
    assert proc.stdout.closed
    c.stop()  # second call is harmless


def test_start_twice_is_refused(cap: tuple[capture.Capture, FakePopen]) -> None:
    c, _ = cap
    with pytest.raises(RuntimeError, match="already started"):
        c.start()
    assert len(FakePopen.instances) == 1


def test_start_fails_fast_when_ffmpeg_exits_without_a_frame() -> None:
    c = capture.Capture("Busy Card")
    threading.Timer(0.05, FakePopen.end_first).start()
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="no frames"):
        c.start(timeout=10.0)
    assert time.monotonic() - started < 3.0
    assert not c.alive


def test_start_times_out_without_frames() -> None:
    c = capture.Capture("Silent Card")
    with pytest.raises(RuntimeError, match="no frames"):
        c.start(timeout=0.1)
    assert FakePopen.instances[0].killed


def test_stop_survives_ffmpeg_ignoring_kill(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, proc = cap
    proc.wait_raises = True
    c.stop()  # must not raise TimeoutExpired


def test_context_manager() -> None:
    def feed_when_started() -> None:
        wait_for(lambda: FakePopen.instances)
        FakePopen.instances[0].feed(real_jpeg(1))

    threading.Thread(target=feed_when_started).start()
    with capture.Capture("Fake Card") as c:
        assert c.alive
    assert not c.alive


def test_latest_jpeg_and_decoded_frame(cap: tuple[capture.Capture, FakePopen]) -> None:
    c, _ = cap
    idx, stamp, jpg = c.latest_jpeg()
    assert idx == 1
    assert stamp > 0
    assert jpg is not None
    assert jpg.startswith(SOI)
    idx2, stamp2, img = c.frame()
    assert (idx2, stamp2) == (1, stamp)
    assert img is not None
    assert img.shape == (48, 64, 3)
    assert abs(int(img.mean()) - 10) <= 2
    _, _, again = c.frame()
    assert again is img  # decoded once per frame


def test_frame_waits_for_a_newer_frame(cap: tuple[capture.Capture, FakePopen]) -> None:
    c, proc = cap
    threading.Timer(0.05, lambda: proc.feed(real_jpeg(200))).start()
    idx, _, img = c.frame(newer_than=1, timeout=3.0)
    assert idx == 2
    assert img is not None
    assert abs(int(img.mean()) - 200) <= 2


def test_frame_times_out_with_the_current_frame(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, _ = cap
    started = time.monotonic()
    idx, _, img = c.frame(newer_than=50, timeout=0.1)
    assert idx == 1
    assert img is not None
    assert time.monotonic() - started < 2.0


def test_frame_before_any_frame_is_none() -> None:
    c = capture.Capture("Fake Card")
    assert c.frame(timeout=0.01) == (0, 0.0, None)
    assert c.latest_jpeg() == (0, 0.0, None)


def test_subscribers_get_every_frame_in_order(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, proc = cap
    q = c.subscribe()
    for value in (20, 30, 40):
        proc.feed(real_jpeg(value))
    items = [q.get(timeout=3.0) for _ in range(3)]
    assert [i[0] for i in items] == [2, 3, 4]
    index, stamp, jpg = items[0]  # a plain 3-tuple to consumers
    assert isinstance(index, int)
    assert isinstance(stamp, float)
    assert jpg.startswith(SOI)
    assert items[0].number == 2
    assert [i[1] for i in items] == sorted(i[1] for i in items)
    c.unsubscribe(q)
    c.unsubscribe(q)  # unknown queue: ignored
    proc.feed(real_jpeg(50))
    wait_for(lambda: c.count == 5)
    assert q.empty()


def test_history_keeps_every_second_frame(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, proc = cap
    for _ in range(9):  # frames 2..10
        proc.feed(fake_jpeg())
    wait_for(lambda: c.count == 10)
    assert len(c.history) == 5  # frames 2, 4, 6, 8, 10
    times = [t for t, _ in c.history]
    assert times == sorted(times)


def test_history_is_bounded(cap: tuple[capture.Capture, FakePopen]) -> None:
    c, proc = cap
    proc.feed(fake_jpeg() * (2 * capture.HISTORY_LENGTH + 100))
    wait_for(lambda: c.count == 1 + 2 * capture.HISTORY_LENGTH + 100)
    assert len(c.history) == capture.HISTORY_LENGTH
    assert c.history.maxlen == capture.HISTORY_LENGTH


def test_frames_since(cap: tuple[capture.Capture, FakePopen]) -> None:
    c, proc = cap
    proc.feed(fake_jpeg(b"a") * 4)
    wait_for(lambda: c.count == 5)
    times = [t for t, _ in c.history]
    assert c.frames_since(0.0) == b"".join(j for _, j in c.history)
    assert c.frames_since(times[-1]) == c.history[-1][1]
    assert c.frames_since(times[-1] + 1.0) == b""


def test_save_clip_encodes_the_recent_history(
    cap: tuple[capture.Capture, FakePopen],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    c, proc = cap
    calls: list[tuple[bytes, Path]] = []

    def fake_encode(data: bytes, path: Path, **_kwargs: object) -> bool:
        calls.append((data, path))
        return True

    monkeypatch.setattr(capture, "encode_clip", fake_encode)
    assert not c.save_clip(tmp_path / "empty.mp4")  # nothing in the history yet
    proc.feed(fake_jpeg(b"z") * 4)
    wait_for(lambda: c.count == 5)
    assert c.save_clip(tmp_path / "out.mp4", seconds=60.0)
    assert calls[0][1] == tmp_path / "out.mp4"
    assert calls[0][0] == b"".join(j for _, j in c.history)


def test_stream_end_closes_the_capture_and_wakes_waiters(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, proc = cap
    result: list[tuple[int, float, object]] = []
    waiter = threading.Thread(
        target=lambda: result.append(c.frame(newer_than=999, timeout=10.0))
    )
    waiter.start()
    time.sleep(0.05)
    proc.end_stream()
    waiter.join(3.0)
    assert not waiter.is_alive()
    assert result[0][0] == 1  # the last frame, not a made-up one
    assert c.closed
    assert not c.alive


def test_reader_error_closes_the_capture(
    cap: tuple[capture.Capture, FakePopen],
) -> None:
    c, proc = cap
    assert proc.stdout is not None
    proc.stdout.q.put(OSError("pipe broke"))
    wait_for(lambda: c.closed)
    assert not c.alive


# ---------------------------------------------------------------- ffmpeg helpers
class Completed:
    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr


def test_encode_clip_without_data_does_not_run_ffmpeg(tmp_path: Path) -> None:
    assert not capture.encode_clip(b"", tmp_path / "x.mp4")


def test_encode_clip_command_and_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def run(cmd: list[str], **kwargs: Any) -> Completed:
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        return Completed(0)

    monkeypatch.setattr(capture.subprocess, "run", run)
    out = tmp_path / "clip.mp4"
    assert capture.encode_clip(b"jpegs", out)
    assert seen["cmd"][-1] == str(out)
    assert "-threads" not in seen["cmd"]
    assert seen["kwargs"]["input"] == b"jpegs"
    assert seen["kwargs"]["timeout"] == capture.ENCODE_TIMEOUT_S
    assert seen["kwargs"]["creationflags"] == capture.NO_WINDOW
    assert capture.encode_clip(b"jpegs", out, background=True)
    assert seen["cmd"][seen["cmd"].index("-threads") + 1] == "4"
    assert seen["kwargs"]["creationflags"] == capture.NO_WINDOW | capture.IDLE


@pytest.mark.parametrize(
    "failure",
    [subprocess.TimeoutExpired("ffmpeg", 300), FileNotFoundError("ffmpeg")],
)
def test_encode_clip_failures_return_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Exception
) -> None:
    def run(*_args: object, **_kwargs: object) -> Completed:
        raise failure

    monkeypatch.setattr(capture.subprocess, "run", run)
    assert not capture.encode_clip(b"jpegs", tmp_path / "x.mp4")


def test_encode_clip_nonzero_exit_is_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(capture.subprocess, "run", lambda *_a, **_k: Completed(1))
    assert not capture.encode_clip(b"jpegs", tmp_path / "x.mp4")


DSHOW_OUTPUT = """\
[dshow @ 000001] DirectShow video devices (some may be both video and audio devices)
[dshow @ 000001]  "AVerMedia Live Gamer" (video)
[dshow @ 000001]     Alternative name "@device_pnp_\\\\?\\usb#vid"
[dshow @ 000001]  "Integrated Camera" (video)
[dshow @ 000001] DirectShow audio devices
[dshow @ 000001]  "Microphone" (audio)
"""


def test_list_capture_devices_parses_video_devices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        capture.subprocess, "run", lambda *_a, **_k: Completed(1, DSHOW_OUTPUT)
    )
    assert capture.list_capture_devices() == [
        "AVerMedia Live Gamer",
        "Integrated Camera",
    ]


@pytest.mark.parametrize(
    "failure", [FileNotFoundError("ffmpeg"), subprocess.TimeoutExpired("ffmpeg", 10)]
)
def test_list_capture_devices_returns_empty_on_expected_failures(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def run(*_args: object, **_kwargs: object) -> Completed:
        raise failure

    monkeypatch.setattr(capture.subprocess, "run", run)
    assert capture.list_capture_devices() == []


def test_list_capture_devices_does_not_hide_bugs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(*_args: object, **_kwargs: object) -> Completed:
        raise ValueError("bug")

    monkeypatch.setattr(capture.subprocess, "run", run)
    with pytest.raises(ValueError, match="bug"):
        capture.list_capture_devices()
