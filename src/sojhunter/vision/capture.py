"""Live frames from the capture card.

OpenCV's DirectShow backend crashes on this card, so ffmpeg reads it in MJPEG
mode and passes the JPEGs through untouched (-c:v copy). We keep only the newest
JPEG and decode it when someone asks for a frame, so the cost scales with how
often we look, not with the card's 60 fps.
"""

from __future__ import annotations

import collections
import logging
import queue
import subprocess
import threading
import time
from typing import TYPE_CHECKING, NamedTuple, Self, cast

import cv2
import numpy as np
import numpy.typing as npt

from sojhunter.paths import ffmpeg
from sojhunter.winutil import ABOVE_NORMAL, IDLE, NO_WINDOW

if TYPE_CHECKING:
    import os
    from types import TracebackType

log = logging.getLogger(__name__)

#: A decoded BGR frame.
Image = npt.NDArray[np.uint8]

SOI = b"\xff\xd8"  # JPEG start of image
EOI = b"\xff\xd9"  # JPEG end of image
READ_CHUNK = 1 << 17  # bytes asked of ffmpeg's pipe per read
HISTORY_STRIDE = 2  # keep every 2nd frame: 60 fps in, 30 fps clips out
HISTORY_LENGTH = 600  # 600 frames at 30 fps = the last 20 s (~150 MB of JPEGs)
CLIP_FPS = 30
LIST_DEVICES_TIMEOUT_S = 10.0
ENCODE_TIMEOUT_S = 300.0  # generous: a 20 s clip encodes in a few seconds
STOP_WAIT_S = 5.0  # for ffmpeg to die after kill()
READER_JOIN_S = 2.0


class FramePacket(NamedTuple):
    """One frame as delivered to subscribers."""

    number: int  # 1-based count of frames since start
    time: float  # time.monotonic() when the frame was complete
    jpeg: bytes


def list_capture_devices() -> list[str]:
    """DirectShow video devices, as ffmpeg names them."""
    try:
        out = subprocess.run(
            [
                ffmpeg(),
                "-hide_banner",
                "-f",
                "dshow",
                "-list_devices",
                "true",
                "-i",
                "dummy",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LIST_DEVICES_TIMEOUT_S,
            creationflags=NO_WINDOW,
            check=False,
        ).stderr
    except (OSError, subprocess.SubprocessError):
        log.warning("could not list capture devices", exc_info=True)
        return []
    return [
        line.split('"')[1]
        for line in out.splitlines()
        if "(video)" in line and '"' in line
    ]


def encode_clip(
    data: bytes, path: str | os.PathLike[str], *, background: bool = False
) -> bool:
    """Write concatenated 30 fps JPEGs to an .mp4.

    Args:
        data: JPEG frames, back to back.
        path: Output file.
        background: Run at idle priority with 4 threads, so the hunt is not slowed.

    Returns:
        True if ffmpeg succeeded; False on no data, ffmpeg failure or timeout.
    """
    if not data:
        return False
    cmd = [
        ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "image2pipe",
        "-framerate",
        str(CLIP_FPS),
        "-c:v",
        "mjpeg",
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        *(["-threads", "4"] if background else []),
        str(path),
    ]
    flags = NO_WINDOW | (IDLE if background else 0)
    try:
        return (
            subprocess.run(
                cmd,
                input=data,
                creationflags=flags,
                timeout=ENCODE_TIMEOUT_S,
                check=False,
            ).returncode
            == 0
        )
    except subprocess.TimeoutExpired:
        log.warning("ffmpeg took more than %.0f s to encode %s", ENCODE_TIMEOUT_S, path)
        return False
    except OSError:
        log.warning("could not run ffmpeg to encode %s", path, exc_info=True)
        return False


class MjpegSplitter:
    """Cuts a byte stream of back-to-back JPEGs into single JPEGs.

    Chunks may end anywhere: in the middle of a marker, between frames or
    inside junk. A frame runs from an SOI (FF D8) to the next EOI (FF D9).
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        """Add a chunk; return the frames it completed, oldest first."""
        self._buf += chunk
        frames: list[bytes] = []
        buf = self._buf
        while True:
            start = buf.find(SOI)
            if start < 0:
                # No frame begins here. A trailing FF may be the first half of
                # the next SOI, so keep it.
                keep = buf[-1:] if buf.endswith(b"\xff") else b""
                buf.clear()
                buf += keep
                break
            end = buf.find(EOI, start + 2)
            if end < 0:
                if start:
                    del buf[:start]
                break
            frames.append(bytes(buf[start : end + 2]))
            del buf[: end + 2]
        return frames


class Capture:
    """Reads the capture card through ffmpeg and serves the newest frames.

    A reader thread splits ffmpeg's MJPEG output into frames. Consumers can
    poll the newest frame (`latest_jpeg`, `frame`), receive every frame in
    order (`subscribe`) or cut a clip out of the rolling `history`.

    If ffmpeg dies or its pipe fails, `alive` turns False and every waiter is
    woken, so nobody keeps working on a frozen last frame.
    """

    def __init__(
        self, device: str, width: int = 1920, height: int = 1080, fps: int = 60
    ) -> None:
        if not device:
            raise RuntimeError("no capture card chosen")
        self.cmd = [
            ffmpeg(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "dshow",
            "-rtbufsize",
            "256M",
            "-vcodec",
            "mjpeg",
            "-video_size",
            f"{width}x{height}",
            "-framerate",
            str(fps),
            "-i",
            f"video={device}",
            "-c:v",
            "copy",
            "-f",
            "image2pipe",
            "pipe:1",
        ]
        self.proc: subprocess.Popen[bytes] | None = None
        self.cond = threading.Condition()
        self.jpg: bytes | None = None
        self.stamp = 0.0
        self.count = 0
        self.closed = False  # set when the stream ends or stop() is called
        self._decoded: tuple[int, Image | None] = (-1, None)
        self._subs: list[queue.Queue[FramePacket]] = []
        self._reader_thread: threading.Thread | None = None
        # Rolling buffer for "what just happened" clips: every 2nd frame (30 fps).
        self.history: collections.deque[tuple[float, bytes]] = collections.deque(
            maxlen=HISTORY_LENGTH
        )

    # -- lifecycle --
    def start(self, timeout: float = 10.0) -> Self:
        """Launch ffmpeg and wait for the first frame.

        Raises:
            RuntimeError: If already started, or no frame arrives within ``timeout``.
        """
        if self.proc is not None:
            raise RuntimeError("capture already started")
        # Above normal: the capture stamps the frames the judge times, so it must not lag.
        self.proc = subprocess.Popen(
            self.cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=NO_WINDOW | ABOVE_NORMAL,
        )
        self._reader_thread = threading.Thread(
            target=self._reader, name="capture-reader", daemon=True
        )
        self._reader_thread.start()
        with self.cond:
            got_frame = self.cond.wait_for(
                lambda: self.count > 0 or self.closed, timeout=timeout
            )
            ok = got_frame and self.count > 0
        if not ok:
            self.stop()
            raise RuntimeError(
                "capture card produced no frames (is another program using it?)"
            )
        return self

    def stop(self) -> None:
        """Kill ffmpeg and release the pipe. Safe to call more than once."""
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                log.warning("ffmpeg did not exit %.0f s after kill", STOP_WAIT_S)
        thread = self._reader_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=READER_JOIN_S)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                log.debug("closing ffmpeg's stdout failed", exc_info=True)
        self._mark_closed()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()

    @property
    def alive(self) -> bool:
        """True while ffmpeg runs and the stream has not ended."""
        return self.proc is not None and not self.closed and self.proc.poll() is None

    def _mark_closed(self) -> None:
        with self.cond:
            self.closed = True
            self.cond.notify_all()

    def _reader(self) -> None:
        try:
            self._read_loop()
        except Exception:
            log.exception("capture reader failed")
        finally:
            log.info("capture stream ended")
            self._mark_closed()

    def _read_loop(self) -> None:
        proc = self.proc
        out = proc.stdout if proc is not None else None
        if out is None:
            return
        splitter = MjpegSplitter()
        while True:
            chunk = out.read(READ_CHUNK)
            if not chunk:
                return
            for jpg in splitter.feed(chunk):
                self._publish(jpg)

    def _publish(self, jpg: bytes) -> None:
        with self.cond:
            self.jpg = jpg
            self.stamp = time.monotonic()
            self.count += 1
            packet = FramePacket(self.count, self.stamp, jpg)
            for q in self._subs:
                q.put(packet)
            if self.count % HISTORY_STRIDE == 0:
                self.history.append((self.stamp, jpg))
            self.cond.notify_all()

    # -- every frame, in order --
    def subscribe(self) -> queue.Queue[FramePacket]:
        """Queue that receives (index, monotonic_time, jpeg) for every frame from now on."""
        q: queue.Queue[FramePacket] = queue.Queue()
        with self.cond:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[FramePacket]) -> None:
        """Stop feeding a queue from `subscribe`."""
        with self.cond:
            if q in self._subs:
                self._subs.remove(q)

    def frames_since(self, t0: float) -> bytes:
        """The rolling buffer's JPEGs from monotonic time t0 on (at most its last 20 s)."""
        with self.cond:
            items = list(self.history)
        return b"".join(j for t, j in items if t >= t0)

    def save_clip(self, path: str | os.PathLike[str], seconds: float = 20.0) -> bool:
        """Write the last `seconds` of the rolling buffer to an .mp4 (30 fps)."""
        with self.cond:
            last = self.history[-1][0] if self.history else None
        if last is None:
            return False
        return encode_clip(self.frames_since(last - seconds), path)

    # -- access --
    def latest_jpeg(self) -> tuple[int, float, bytes | None]:
        """The newest frame as (index, monotonic_time, jpeg); jpeg is None before the first."""
        with self.cond:
            return self.count, self.stamp, self.jpg

    def frame(
        self, newer_than: int = -1, timeout: float = 1.0
    ) -> tuple[int, float, Image | None]:
        """Decoded BGR frame as (index, monotonic_time, image).

        Waits up to ``timeout`` seconds for a frame with an index above
        ``newer_than``. Returns early, with the newest frame so far, if the
        stream ends. The image is None while no frame has arrived.
        """
        with self.cond:
            self.cond.wait_for(
                lambda: self.count > newer_than or self.closed, timeout=timeout
            )
            idx, stamp, jpg = self.count, self.stamp, self.jpg
        decoded_idx, decoded = self._decoded
        if decoded_idx == idx:
            return idx, stamp, decoded
        img = (
            cast("Image", cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR))
            if jpg
            else None
        )
        self._decoded = (idx, img)
        return idx, stamp, img
