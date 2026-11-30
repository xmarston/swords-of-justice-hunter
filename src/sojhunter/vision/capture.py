"""Live frames from the capture card.

OpenCV's DirectShow backend crashes on this card, so ffmpeg reads it in MJPEG
mode and passes the JPEGs through untouched (-c:v copy). We keep only the newest
JPEG and decode it when someone asks for a frame, so the cost scales with how
often we look, not with the card's 60 fps.
"""

from __future__ import annotations

import collections
import queue
import subprocess
import threading
import time

import cv2
import numpy as np

from sojhunter.paths import ffmpeg
from sojhunter.winutil import ABOVE_NORMAL, IDLE, NO_WINDOW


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
            timeout=10,
            creationflags=NO_WINDOW,
        ).stderr
    except Exception:
        return []
    return [
        line.split('"')[1]
        for line in out.splitlines()
        if "(video)" in line and '"' in line
    ]


def encode_clip(data: bytes, path, background: bool = False) -> bool:
    """Write concatenated 30 fps JPEGs to an .mp4. In the background: idle priority, 4 threads."""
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
        "30",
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
        return subprocess.run(cmd, input=data, creationflags=flags).returncode == 0
    except OSError:
        return False


class Capture:
    def __init__(
        self, device: str, width: int = 1920, height: int = 1080, fps: int = 60
    ):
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
        self.proc: subprocess.Popen | None = None
        self.cond = threading.Condition()
        self.jpg: bytes | None = None
        self.stamp = 0.0
        self.count = 0
        self._decoded = (-1, None)
        self._subs: list[queue.Queue] = []
        # Rolling buffer for "what just happened" clips: every 2nd frame (30 fps), last 20 s (~150 MB).
        self.history: collections.deque = collections.deque(maxlen=600)

    # -- lifecycle --
    def start(self, timeout: float = 10.0):
        # Above normal: the capture stamps the frames the judge times, so it must not lag.
        self.proc = subprocess.Popen(
            self.cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=NO_WINDOW | ABOVE_NORMAL,
        )
        threading.Thread(target=self._reader, daemon=True).start()
        with self.cond:
            if not self.cond.wait_for(lambda: self.count > 0, timeout=timeout):
                self.stop()
                raise RuntimeError(
                    "capture card produced no frames (is another program using it?)"
                )
        return self

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _reader(self):
        buf = bytearray()
        out = self.proc.stdout
        while True:
            chunk = out.read(1 << 17)
            if not chunk:
                return
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8")
                if s < 0:
                    buf.clear()
                    break
                e = buf.find(b"\xff\xd9", s + 2)
                if e < 0:
                    if s:
                        del buf[:s]
                    break
                jpg = bytes(buf[s : e + 2])
                del buf[: e + 2]
                with self.cond:
                    self.jpg = jpg
                    self.stamp = time.monotonic()
                    self.count += 1
                    item = (self.count, self.stamp, jpg)
                    for q in self._subs:
                        q.put(item)
                    if self.count % 2 == 0:
                        self.history.append((self.stamp, jpg))
                    self.cond.notify_all()

    # -- every frame, in order --
    def subscribe(self) -> queue.Queue:
        """Queue that receives (index, monotonic_time, jpeg) for every frame from now on."""
        q = queue.Queue()
        with self.cond:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self.cond:
            if q in self._subs:
                self._subs.remove(q)

    def frames_since(self, t0: float) -> bytes:
        """The rolling buffer's JPEGs from monotonic time t0 on (at most its last 20 s)."""
        with self.cond:
            items = list(self.history)
        return b"".join(j for t, j in items if t >= t0)

    def save_clip(self, path, seconds: float = 20.0) -> bool:
        """Write the last `seconds` of the rolling buffer to an .mp4 (30 fps)."""
        with self.cond:
            last = self.history[-1][0] if self.history else None
        if last is None:
            return False
        return encode_clip(self.frames_since(last - seconds), path)

    # -- access --
    def latest_jpeg(self) -> tuple[int, float, bytes | None]:
        with self.cond:
            return self.count, self.stamp, self.jpg

    def frame(self, newer_than: int = -1, timeout: float = 1.0):
        """Decoded BGR frame. If newer_than is given, waits for a frame after that index.
        Returns (index, monotonic_time, image).
        """
        with self.cond:
            self.cond.wait_for(lambda: self.count > newer_than, timeout=timeout)
            idx, stamp, jpg = self.count, self.stamp, self.jpg
        if self._decoded[0] == idx:
            return idx, stamp, self._decoded[1]
        img = (
            cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            if jpg
            else None
        )
        self._decoded = (idx, img)
        return idx, stamp, img
