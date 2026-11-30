"""JPEG helpers for what the UI and Discord show of the capture card."""

from __future__ import annotations

from typing import cast

import cv2
import numpy as np
import numpy.typing as npt

Image = npt.NDArray[np.uint8]

VIEW_WIDTH = 960  # px: live view and snapshot are scaled to this width (16:9)
VIEW_JPEG_QUALITY = 75
ALERT_JPEG_QUALITY = 85  # the screenshot in a Discord alert


def decode_half(jpg: bytes) -> Image | None:
    """Decode a JPEG at half size (much faster), or None if it is not a picture."""
    if not jpg:
        return None
    try:
        img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
    except cv2.error:
        return None
    return None if img is None else cast("Image", img)


def encode_jpeg(img: Image, quality: int) -> bytes | None:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


def alert_snapshot(jpg: bytes) -> bytes | None:
    """A half-size copy of a full-size frame, small enough for a Discord embed."""
    img = decode_half(jpg)
    return None if img is None else encode_jpeg(img, ALERT_JPEG_QUALITY)


def view_frame(jpg: bytes, width: int = VIEW_WIDTH) -> bytes | None:
    """A frame for the browser: half-size decode, then scaled to `width` x 16:9."""
    img = decode_half(jpg)
    if img is None:
        return None
    if img.shape[1] != width:
        scaled = cv2.resize(img, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
        img = cast("Image", scaled)
    return encode_jpeg(img, VIEW_JPEG_QUALITY)
