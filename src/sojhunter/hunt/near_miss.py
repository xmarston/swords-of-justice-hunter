"""Near-miss clips: normal encounters whose sparkle score came close to the stop threshold.

Their battle intro is kept as a short video to see what raised the score (snow, the lead's
own effects...). Clips are written in a background thread under a ``.partial.mp4`` name and
renamed when finished, so a half-written clip is never listed or played. Only the newest
``NEAR_MISS_KEEP`` clips are kept.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import threading
from typing import TYPE_CHECKING, TypedDict

from sojhunter.vision.capture import encode_clip

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

NEAR_MISS_KEEP = 30  # newest clips kept; older ones are deleted
NEAR_MISS_LEAD = 1.0  # seconds of video before the white flash

NEAR_MISS_RE = re.compile(r"^(\d{8})-(\d{6})-near-miss-(\d+)-(\d+\.\d+)\.mp4$")
_PARTIAL_GLOB = "*.partial.mp4"
_THREAD_NAME = "near-miss-save"


class NearMissInfo(TypedDict):
    """One finished clip, as the UI lists it."""

    name: str
    n: int  # encounter number
    score: float  # the highest sparkle score of the encounter
    time: str  # ISO time the clip was saved


def near_miss_name(n: int, alpha: float) -> str:
    """File name of the clip of encounter `n`, which scored `alpha`; starts with the time."""
    return f"{dt.datetime.now():%Y%m%d-%H%M%S}-near-miss-{n}-{alpha:.2f}.mp4"


def list_near_misses(folder: Path) -> list[NearMissInfo]:
    """The finished near-miss clips, newest first: name, encounter number, score and time."""
    out: list[NearMissInfo] = []
    for f in folder.glob("*-near-miss-*.mp4"):
        m = NEAR_MISS_RE.match(f.name)
        if not m:
            continue  # e.g. one still being written (.partial.mp4)
        d, t, n, score = m.groups()
        out.append(
            {
                "name": f.name,
                "n": int(n),
                "score": float(score),
                "time": f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:{t[2:4]}:{t[4:]}",
            }
        )
    return sorted(out, key=lambda c: c["name"], reverse=True)


def prune_near_misses(folder: Path, keep: int = NEAR_MISS_KEEP) -> list[Path]:
    """Delete all but the newest `keep` near-miss clips (names start with their time).

    Returns:
        The clips that were selected for deletion.
    """
    done = sorted(
        f for f in folder.glob("*-near-miss-*.mp4") if NEAR_MISS_RE.match(f.name)
    )
    old = done[:-keep] if keep else []
    for f in old:
        try:
            f.unlink()
        except OSError:
            log.warning("could not delete old near-miss clip %s", f.name)
    return old


def remove_partials(folder: Path) -> list[Path]:
    """Delete clips left half-written by a crash or a forced exit. Call when a hunt starts."""
    removed = []
    for f in folder.glob(_PARTIAL_GLOB):
        try:
            f.unlink()
        except OSError:
            log.warning("could not delete stale partial clip %s", f.name)
        else:
            removed.append(f)
    return removed


def save_near_miss(data: bytes, path: Path) -> None:
    """Encode `data` (JPEGs) to `path`, written under another name first. Runs in a thread."""
    part = path.with_name(path.stem + ".partial.mp4")
    try:
        if encode_clip(data, part, background=True):
            part.replace(path)
            log.info("near-miss clip saved: %s", path.name)
        else:
            log.warning("near-miss clip failed: %s", path.name)
    except OSError as e:
        log.warning("near-miss clip failed: %s: %s", path.name, e)
    finally:
        part.unlink(missing_ok=True)
    prune_near_misses(path.parent)


def start_save(data: bytes, path: Path) -> threading.Thread:
    """Save the clip in a named daemon thread, so the hunt never waits for the encoder."""
    thread = threading.Thread(
        target=save_near_miss, args=(data, path), daemon=True, name=_THREAD_NAME
    )
    thread.start()
    return thread
