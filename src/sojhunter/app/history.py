"""The encounter history: the last rows shown in the UI, appended to data/encounters.jsonl."""

from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import threading
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict

if TYPE_CHECKING:
    import pathlib

log = logging.getLogger(__name__)

HISTORY_KEEP = 50  # rows kept in memory (and read back at start-up)
RECENT_SHOWN = 12  # rows the UI lists


class EncounterRecord(TypedDict):
    """One row of the history, as written to encounters.jsonl and sent to the UI."""

    n: int
    profile: str
    time: str
    date: str
    flee: bool
    sparkle: float
    pa_alpha: float
    gap: float | None
    reasons: list[str]
    clip: NotRequired[str]  # the near-miss clip kept for this encounter


class _Verdict(Protocol):
    alpha: float


class EncounterResult(Protocol):
    """What the history needs of the hunter's verdict on an encounter."""

    flee: bool
    max_sparkle: float
    verdict: _Verdict
    timings: dict[str, float]
    reasons: list[str]


def make_record(
    n: int, profile_id: str, result: EncounterResult, clip: str | None
) -> EncounterRecord:
    """The history row for encounter number `n`."""
    rec: EncounterRecord = {
        "n": n,
        "profile": profile_id,
        "time": dt.datetime.now().strftime("%H:%M:%S"),
        "date": dt.date.today().isoformat(),
        "flee": result.flee,
        "sparkle": round(result.max_sparkle, 2),
        "pa_alpha": round(result.verdict.alpha, 2),
        "gap": round(result.timings["gap"], 3) if "gap" in result.timings else None,
        "reasons": result.reasons,
    }
    if clip:
        rec["clip"] = clip
    return rec


class EncounterHistory:
    """The newest encounters, safe to read from the web threads while the hunt appends."""

    def __init__(self, path: pathlib.Path) -> None:
        self.path = path
        self._rows: collections.deque[EncounterRecord] = collections.deque(
            maxlen=HISTORY_KEEP
        )
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            log.exception("cannot read %s", self.path)
            return
        for line in lines[-HISTORY_KEEP:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                self._rows.append(row)  # type: ignore[arg-type]

    def append(self, rec: EncounterRecord) -> None:
        """Remember `rec` and add it to the file; a file that cannot be written is logged."""
        with self._lock:
            self._rows.append(rec)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                log.exception("cannot write %s", self.path)

    def recent(self, count: int = RECENT_SHOWN) -> list[EncounterRecord]:
        """The last `count` rows, newest first."""
        with self._lock:
            return list(self._rows)[-count:][::-1]
