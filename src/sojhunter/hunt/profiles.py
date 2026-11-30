"""Hunt profiles: what is being hunted and how its battle intro normally looks.

A profile is one target with one lead Pokémon, e.g. "Cobalion – Tornadus".
It stores the encounter count and the calibrated dialog timings that the judge compares
every encounter with (see encounter.py). A new profile has no timings: its first
CALIBRATION_ENCOUNTERS normal encounters measure them.

Stored as data/profiles/<id>.json.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import statistics
import unicodedata
from dataclasses import asdict, dataclass, field

from sojhunter.i18n import t
from sojhunter.paths import DATA
from sojhunter.hunt.encounter import CORE, TOLERANCE

DIR = DATA / "profiles"
CALIBRATION_ENCOUNTERS = 5
LEGACY_STATS = DATA / "stats.json"  # counter of the single-target app this grew out of


def slugify(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-") or "profile"


@dataclass
class Profile:
    id: str
    name: str
    target: str = ""
    timings: dict[str, float] | None = None  # None until calibrated
    calibrated: str | None = None  # ISO time of the calibration
    encounters: int = 0
    sessions: list[dict] = field(default_factory=list)

    @property
    def path(self):
        return DIR / f"{self.id}.json"

    def save(self):
        DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(asdict(self), indent=1, ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(self.path)  # never leave a half-written count behind

    @property
    def unused(self) -> bool:
        """Never hunted with: no encounters, no calibration, no sessions."""
        return not self.encounters and self.timings is None and not self.sessions

    def summary(self) -> dict:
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
        data = json.loads((DIR / f"{profile_id}.json").read_text(encoding="utf-8"))
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def all_profiles() -> list[Profile]:
    out = []
    for p in sorted(DIR.glob("*.json"), key=lambda p: p.stem):
        try:
            out.append(Profile.load(p.stem))
        except (ValueError, OSError, TypeError):
            continue
    return out


def create(name: str = "", target: str = "") -> Profile:
    name = name.strip() or t("profile.default_name")
    base = slugify(name)
    pid, n = base, 2
    while (DIR / f"{pid}.json").exists():
        pid, n = f"{base}-{n}", n + 1
    prof = Profile(id=pid, name=name, target=target.strip())
    prof.save()
    return prof


def current(profile_id: str | None) -> Profile:
    """The chosen profile, else the first one, else a new one (taking over a legacy counter)."""
    if profile_id:
        try:
            return Profile.load(profile_id)
        except (ValueError, OSError, TypeError):
            pass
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
        except (ValueError, OSError, TypeError):
            pass
    return prof


class Calibration:
    """Collects the timings of normal encounters until there are enough to trust."""

    def __init__(self, needed: int = CALIBRATION_ENCOUNTERS):
        self.needed = needed
        self.samples: list[dict[str, float]] = []

    @property
    def done(self) -> bool:
        return len(self.samples) >= self.needed

    def add(self, timings: dict[str, float]) -> str | None:
        """Add one normal encounter. Returns a problem (the hunt should stop) if the samples
        disagree with each other, which a calibration must never paper over.
        """
        self.samples.append(dict(timings))
        if len(self.samples) < 3:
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

    def baseline(self) -> dict[str, float]:
        base = {
            k: round(statistics.median(s[k] for s in self.samples), 3) for k in CORE
        }
        # Time to the menu only from encounters without extra dialogs (weather), if any.
        clear = [s["to_menu"] for s in self.samples if "extra1" not in s]
        base["to_menu"] = round(statistics.median(clear), 3) if clear else None
        return base

    def finish(self, prof: Profile):
        prof.timings = self.baseline()
        prof.calibrated = dt.datetime.now().isoformat(timespec="seconds")
        prof.save()
