"""Hunt profiles: what is being hunted and how its battle intro normally looks.

A profile is one target with one lead Pokémon, e.g. "Cobalion - Tornadus".
It stores the encounter count and the calibrated dialog timings that the judge compares
every encounter with (see encounter.py). A new profile has no timings: its first
CALIBRATION_ENCOUNTERS normal encounters measure them.

Stored as data/profiles/<id>.json.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import statistics
import tempfile
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, TypedDict

from sojhunter.hunt.encounter import CORE, TOLERANCE, Baseline, Timings
from sojhunter.i18n import t
from sojhunter.paths import DATA

log = logging.getLogger(__name__)

DIR = DATA / "profiles"
CALIBRATION_ENCOUNTERS = 5
LEGACY_STATS = DATA / "stats.json"  # counter of the single-target app this grew out of
MIN_SAMPLES_TO_CHECK = 3  # calibration samples before they are compared with each other
REPLACE_ATTEMPTS = 5
REPLACE_RETRY_S = 0.02
_ID_RE = re.compile(r"^[a-z0-9-]+$")
_save_lock = threading.Lock()  # profiles are saved from the hunt and from the UI thread


def _replace(tmp: Path, path: Path) -> None:
    """Move `tmp` over `path`.

    Retries briefly if another program (an editor, a virus scanner) has the old file open:
    Windows refuses to replace it meanwhile.
    """
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            tmp.replace(path)
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(REPLACE_RETRY_S)
        else:
            return


class SessionRecord(TypedDict):
    """One finished hunt, as stored in the profile."""

    end: str  # ISO time
    encounters: int
    stop: str  # the stop kind
    reason: str


class ProfileSummary(TypedDict):
    """What the profile list in the UI shows."""

    id: str
    name: str
    target: str
    encounters: int
    calibrated: bool
    calibrated_at: str | None


def slugify(name: str) -> str:
    """A file-name-safe id for `name`: lowercase ASCII letters and digits joined by dashes."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-") or "profile"


def profile_path(profile_id: str) -> Path:
    """The JSON file of a profile.

    Raises:
        ValueError: If the id has anything but lowercase letters, digits and dashes (so it
            can never point outside the profiles folder).
    """
    if not _ID_RE.fullmatch(profile_id):
        raise ValueError(f"invalid profile id: {profile_id!r}")
    return DIR / f"{profile_id}.json"


@dataclass
class Profile:
    """One hunt target with one lead Pokémon: its counter, sessions and calibrated timings."""

    id: str
    name: str
    target: str = ""
    timings: Baseline | None = None  # None until calibrated
    calibrated: str | None = None  # ISO time of the calibration
    encounters: int = 0
    sessions: list[SessionRecord] = field(default_factory=list)

    @property
    def path(self) -> Path:
        return profile_path(self.id)

    def save(self) -> None:
        """Write the profile atomically: a crash never leaves a half-written count behind.

        Safe to call from several threads: writes are serialised and each uses its own
        temporary file.
        """
        with _save_lock:
            path = self.path
            DIR.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=DIR, prefix=f".{self.id}-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(self), indent=1, ensure_ascii=False))
                _replace(Path(tmp), path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise

    @property
    def unused(self) -> bool:
        """Never hunted with: no encounters, no calibration, no sessions."""
        return not self.encounters and self.timings is None and not self.sessions

    def summary(self) -> ProfileSummary:
        """The fields the UI lists."""
        return {
            "id": self.id,
            "name": self.name,
            "target": self.target,
            "encounters": self.encounters,
            "calibrated": self.timings is not None,
            "calibrated_at": self.calibrated,
        }

    @classmethod
    def load(cls, profile_id: str) -> Profile:
        """Read a profile. Keys this version doesn't know are ignored.

        Raises:
            ValueError: If the id is invalid or the file isn't valid JSON.
            OSError: If the file can't be read.
            TypeError: If the file isn't a JSON object or lacks a required key (id, name).
        """
        path = profile_path(profile_id)
        with _save_lock:  # on Windows a file can't be replaced while someone reads it
            data: Any = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("profile file is not a JSON object")
        known_keys = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known_keys})


def all_profiles() -> list[Profile]:
    """Every readable profile, sorted by id. Corrupt files are skipped with a warning."""
    out = []
    for p in sorted(DIR.glob("*.json"), key=lambda p: p.stem):
        try:
            out.append(Profile.load(p.stem))
        except (ValueError, OSError, TypeError) as e:
            log.warning("skipping unreadable profile %s: %s", p.name, e)
    return out


def create(name: str = "", target: str = "") -> Profile:
    """Make and save a new profile; its id is the name's slug, numbered if already taken."""
    name = name.strip() or t("profile.default_name")
    base = slugify(name)
    pid, n = base, 2
    while profile_path(pid).exists():
        pid, n = f"{base}-{n}", n + 1
    prof = Profile(id=pid, name=name, target=target.strip())
    prof.save()
    return prof


def current(profile_id: str | None) -> Profile:
    """The chosen profile, else the first one, else a new one (taking over a legacy counter)."""
    if profile_id:
        try:
            return Profile.load(profile_id)
        except (ValueError, OSError, TypeError) as e:
            log.warning("profile %r not available (%s): using another", profile_id, e)
    existing = all_profiles()
    if existing:
        return existing[0]
    prof = create()
    if LEGACY_STATS.exists():
        try:
            legacy = json.loads(LEGACY_STATS.read_text(encoding="utf-8"))
            prof.encounters = int(legacy.get("encounters", 0))
            prof.sessions = list(legacy.get("sessions", []))
            prof.save()
        except (ValueError, OSError, TypeError, AttributeError) as e:
            log.warning("could not take over %s: %s", LEGACY_STATS.name, e)
    return prof


class Calibration:
    """Collects the timings of normal encounters until there are enough to trust."""

    def __init__(self, needed: int = CALIBRATION_ENCOUNTERS) -> None:
        self.needed = needed
        self.samples: list[Timings] = []

    @property
    def done(self) -> bool:
        """True once `needed` samples have been collected."""
        return len(self.samples) >= self.needed

    def add(self, timings: Timings) -> str | None:
        """Add one normal encounter.

        Returns:
            A problem (the hunt should stop) if the samples disagree with each other,
            which a calibration must never paper over; otherwise None.
        """
        self.samples.append(dict(timings))
        if len(self.samples) < MIN_SAMPLES_TO_CHECK:
            return None
        for k in CORE:
            med = statistics.median(s[k] for s in self.samples)
            for s in self.samples:
                if abs(s[k] - med) > TOLERANCE:
                    return t(
                        "profile.calibration_unsteady",
                        timing=k,
                        value=f"{s[k]:.2f}",
                        median=f"{med:.2f}",
                    )
        return None

    def baseline(self) -> Baseline:
        """Median of each interval; ``to_menu`` is None if every sample had weather."""
        base: Baseline = {
            k: round(statistics.median(s[k] for s in self.samples), 3) for k in CORE
        }
        # Time to the menu only from encounters without extra dialogs (weather), if any.
        clear = [s["to_menu"] for s in self.samples if "extra1" not in s]
        base["to_menu"] = round(statistics.median(clear), 3) if clear else None
        return base

    def finish(self, prof: Profile) -> None:
        """Store the baseline in the profile and save it."""
        prof.timings = self.baseline()
        prof.calibrated = dt.datetime.now().isoformat(timespec="seconds")
        prof.save()
