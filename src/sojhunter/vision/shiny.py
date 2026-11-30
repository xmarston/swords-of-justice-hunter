"""Shiny detection for wild encounters in Sword/Shield.

Port of Pokémon Automation's battle shiny detector (v0.59.13):
  * Sparkle shapes (balls, stars, squares, lines) are searched in the top-right
    part of the screen while the wild Pokémon's intro plays, i.e. between the
    first battle dialog ("A wild ... appeared!") and the second one
    ("Go! ...").
  * Each frame gets an "alpha" score; the best frame counts.
  * A shiny's intro animation delays the second dialog, so a long gap adds a
    bonus.
The geometry code follows PA's closely (including its quirks) because those
are the rules that have been tuned on real shinies.

Policy on top of PA: the hunter only runs away when the encounter looked
completely normal. Anything odd is treated as "maybe shiny" and stops it.

Derived from Pokémon Automation (https://github.com/PokemonAutomation/Arduino-Source),
MIT License, Copyright (c) 2021 Alexander J. Yee. See NOTICE.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, overload

import cv2
import numpy as np
import numpy.typing as npt

if TYPE_CHECKING:
    from collections.abc import Iterator

#: A BGR (or single-channel) uint8 image.
Image = npt.NDArray[np.uint8]
#: A boolean mask.
Mask = npt.NDArray[np.bool_]
#: A bounding box in pixels: x, y, width, height.
PixelBox = tuple[int, int, int, int]
#: A fractional region of the frame: x, y, width, height.
FractionBox = tuple[float, float, float, float]

# --- PA settings (PokemonSwSh_Settings.cpp / ShinyEncounterDetector.cpp) -------
DETECTION_BOX: FractionBox = (0.5, 0.05, 0.5, 0.70)  # x, y, w, h fractions
THRESHOLDS = (0xA0, 0xB0, 0xC0, 0xD0)  # R and G both >= this
BALL_ALPHA, STAR_ALPHA, SQUARE_ALPHA, LINE_ALPHA = 0.4, 0.5, 0.3, 0.3
DIALOG_ALPHA = 1.2
ALPHA_THRESHOLD = 2.0
SHINY_DIALOG_DELAY_MS = 2300  # bonus window: [-300, +500] ms around it
STAR_ANGLE_TOL = 10.0
SQUARE_MAX_DEVIATION = 0.04
LINE_MIN_WIDTH = 100

DEG = 57.29577951308232  # degrees per radian, as PA writes it
#: Reference frame area the ball/star size limit is scaled from (PA's 1080p).
REFERENCE_AREA = 1920 * 1080


def _cround(x: float) -> float:
    """C++ std::round (halves away from zero)."""
    return math.copysign(math.floor(abs(x) + 0.5), x)


# ----------------------------------------------------------------------------- objects
@dataclass
class Obj:
    """One 4-connected blob, in its own bounding box (PA's WaterfillObject).

    Attributes:
        mask: Boolean ``h x w`` array holding only this object's pixels.
        min_x: Left edge of the bounding box in the searched image.
        min_y: Top edge of the bounding box in the searched image.
        area: Number of pixels in the blob.
        cx: Centre of gravity, x, in the bounding box's own coordinates.
        cy: Centre of gravity, y, in the bounding box's own coordinates.
    """

    mask: Mask
    min_x: int
    min_y: int
    area: int
    cx: float  # centre of gravity, local coords
    cy: float

    @property
    def width(self) -> int:
        """Bounding box width in pixels."""
        return int(self.mask.shape[1])

    @property
    def height(self) -> int:
        """Bounding box height in pixels."""
        return int(self.mask.shape[0])


def find_objects(binary: Mask, min_area: int) -> Iterator[Obj]:
    """Yield every 4-connected blob of ``binary`` with at least ``min_area`` pixels."""
    n, labels, st, cents = cv2.connectedComponentsWithStats(
        binary.view(np.uint8), connectivity=4
    )
    for i in range(1, n):
        x, y, w, h, area = st[i]
        if area < min_area:
            continue
        mask = labels[y : y + h, x : x + w] == i
        yield Obj(
            mask,
            int(x),
            int(y),
            int(area),
            float(cents[i][0] - x),
            float(cents[i][1] - y),
        )


def _regions(mask: Mask) -> list[tuple[int, float, float]]:
    """Sub-blobs of a mask as (area, cx, cy), in PA's order (by area, ascending)."""
    n, _labels, st, cents = cv2.connectedComponentsWithStats(
        mask.view(np.uint8), connectivity=4
    )
    regs = [
        (int(st[i][4]), float(cents[i][0]), float(cents[i][1])) for i in range(1, n)
    ]
    regs.sort(key=lambda r: r[0])  # stable: ties keep raster order
    return regs


# ----------------------------------------------------------------------------- radial: balls and stars
class Radial:
    """Ring analysis of a blob, used to tell balls from stars.

    Port of PA's radial-symmetry check: the outer 15 % of the blob (by distance
    from its centre) is split into sub-regions whose angles are then compared.
    """

    def __init__(self, obj: Obj, screen_area: int) -> None:
        self.obj = obj
        self.regions: list[tuple[int, float, float]] = []
        self.ring: Mask = np.zeros((0, 0), np.bool_)  # only used once regions exist
        self.cx = 0
        self.cy = 0
        if obj.area < 20:
            return
        if obj.area * REFERENCE_AREA > 10000 * screen_area:
            return
        stop = int(0.85 * obj.area)
        cx, cy = int(obj.cx), int(obj.cy)
        h, w = obj.mask.shape
        yy, xx = np.mgrid[0:h, 0:w]
        d2 = (xx - cx) ** 2 + (yy - cy) ** 2
        vals, counts = np.unique(d2[obj.mask], return_counts=True)
        idx = int(np.searchsorted(np.cumsum(counts), stop))
        th = int(vals[idx]) if idx < len(vals) else 0
        self.ring = obj.mask & (d2 >= th)
        self.regions = _regions(self.ring)
        self.cx, self.cy = cx, cy

    def _angles(self, count: int) -> list[float]:
        out: set[float] = set()
        for _, rx, ry in self.regions[:count]:
            a = math.atan2(int(ry) - self.cy, int(rx) - self.cx) * DEG
            out.add(a + 360 if a < 0 else a)
        return sorted(out)

    def is_ball(self) -> bool:
        """Whether the ring has four sub-regions on the diagonals of a round blob."""
        if len(self.regions) < 4:
            return False
        o = self.obj
        if o.area * 3 > o.width * o.height * 2:
            return False
        for a in self._angles(4):
            n = a - 45
            if abs(n - 90 * _cround(n / 90)) > STAR_ANGLE_TOL:
                return False
        ys, xs = np.nonzero(self.ring)
        distance = math.sqrt(self.cx * self.cx + self.cy * self.cy)
        dist = np.abs(np.abs(ys - self.cy) - np.abs(xs - self.cx))
        return not bool((dist > 2 + distance / 5).any())

    def is_star(self) -> bool:
        """Whether the ring has five sub-regions spaced 72 degrees apart."""
        if len(self.regions) < 5:
            return False
        w, h = self.obj.width, self.obj.height
        if w * h < 100 or w > 2 * h or h > 2 * w:
            return False
        angles = self._angles(5)
        for base in angles:
            bad, points = 0, 0
            for t in angles:
                n = t - base
                q = int(_cround(n / 72))
                points |= 1 << (
                    (q if q >= 0 else q + 2**64) % 5
                )  # size_t cast, as in PA
                if abs(n - 72 * q) > STAR_ANGLE_TOL:
                    bad += 1
            if points & 0x1F != 0x1F:
                continue
            if bad <= 0:
                return True
        return False


# ----------------------------------------------------------------------------- line
def is_line(obj: Obj, min_pixel_width: int = LINE_MIN_WIDTH) -> bool:
    """Whether the blob is a long thin sliver, widest near its middle."""
    w, h = obj.width, obj.height
    if w < 5 or h < 5 or w < min_pixel_width:
        return False
    if w * w < obj.area * 50 or w < h * 10:
        return False
    m = obj.mask
    row_ok = False
    for r in range(h):
        # PA only looks at the run that reaches the end of the row.
        row = m[r]
        if row[-1]:
            zeros = np.nonzero(~row)[0]
            length = w - (zeros[-1] + 1 if len(zeros) else 0)
            if length >= min_pixel_width:
                row_ok = True
    if not row_ok:
        return False
    heights = m.sum(0)
    col = int(np.argmax(heights))
    left, right = col, w - col
    return not (left * 10 < right or right * 10 < left)


# ----------------------------------------------------------------------------- square
@overload
def _norm360(a: float) -> float: ...
@overload
def _norm360(a: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]: ...
def _norm360(a: float | npt.NDArray[np.float64]) -> float | npt.NDArray[np.float64]:
    return np.mod(a, 360.0)


def is_square(  # noqa: C901, PLR0911, PLR0912, PLR0915 - exact port of PA's geometry; not split
    obj: Obj, max_deviation: float = SQUARE_MAX_DEVIATION
) -> bool:
    """Whether the blob is a hollow, possibly rotated, square outline.

    Port of PA's ``FilterByHollowSquare``-style geometry: find the four corners
    as locally furthest points, fit the four edges and compare the residual with
    ``max_deviation``.
    """
    w, h = obj.width, obj.height
    if w < 10 or h < 10:
        return False
    m = obj.mask
    box_area = w * h
    cx, cy = int(obj.cx + obj.min_x) - obj.min_x, int(obj.cy + obj.min_y) - obj.min_y

    # --- hole check
    inv = (~m).view(np.uint8)
    _n, labels, st, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    border = np.unique(
        np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    )
    border = border[border != 0]
    background = np.isin(labels, border)
    bg_area = int(background.sum())
    lab = labels[cy, cx]
    if lab == 0 or lab in border:
        return False
    hole = int(st[lab][4])
    if hole < 20:
        return False
    total_hole = box_area - bg_area - obj.area
    if (total_hole - hole) * 4 > total_hole:
        return False

    # --- locally furthest points
    ys, xs = np.nonzero(m)  # raster order, like PA
    pad = np.pad(m, 1)

    def nb(dy: int, dx: int) -> Mask:
        return pad[ys + 1 + dy, xs + 1 + dx]

    dx0, dy0 = xs - cx, ys - cy
    my = dx0 * dx0 + dy0 * dy0
    skip = np.zeros(len(xs), bool)
    skip |= ((dx0 + 1) ** 2 > dx0**2) & nb(0, 1)
    skip |= ((dx0 - 1) ** 2 > dx0**2) & nb(0, -1)
    skip |= ((dy0 + 1) ** 2 > dy0**2) & nb(1, 0)
    skip |= ((dy0 - 1) ** 2 > dy0**2) & nb(-1, 0)
    for ddx, ddy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        skip |= ((dx0 + ddx) ** 2 + (dy0 + ddy) ** 2 > my) & nb(ddy, ddx)
    keep = ~skip
    px, py = xs[keep], ys[keep]
    if len(px) < 4:
        return False
    dist = np.sqrt(my[keep].astype(np.float64))
    ang = np.degrees(np.arctan2(py - cy, px - cx))

    by_angle: dict[
        float, int
    ] = {}  # first point per exact angle wins (std::map::emplace)
    far0 = None
    best = 0.0
    for i in range(len(px)):
        a = float(ang[i])
        if a not in by_angle:
            by_angle[a] = i
        if best < dist[i]:
            best = float(dist[i])
            far0 = i
    if len(by_angle) < 4 or far0 is None:
        return False
    # (PA's merge_nearby_points() works on a copy, so it changes nothing.)

    # --- opposite corner
    a0 = float(ang[far0])
    best_opp, far1 = 0.0, None
    for a in sorted(by_angle):
        d = a - a0
        if d >= 180:
            d -= 360
        if d <= -180:
            d += 360
        d = abs(d)
        if best_opp < d:
            best_opp, far1 = d, by_angle[a]
    if far1 is None or best_opp < 160:
        return False
    f1a = float(_norm360(ang[far1] - a0))

    edge0: dict[float, int] = {}
    edge1: dict[float, int] = {}
    for a in sorted(by_angle):
        i = by_angle[a]
        if (px[i], py[i]) in ((px[far0], py[far0]), (px[far1], py[far1])):
            continue
        d = float(_norm360(a - a0))
        (edge0 if d < f1a else edge1)[d] = i

    # --- edge pixels, sorted by angle relative to the far corner
    if bg_area == 0:
        on = np.zeros_like(m)
        on[0, :] = on[-1, :] = on[:, 0] = on[:, -1] = True
        sel = m & on
    else:
        bpad = np.pad(background, 1)
        touch = bpad[1:-1, :-2] | bpad[1:-1, 2:] | bpad[:-2, 1:-1] | bpad[2:, 1:-1]
        on = np.zeros_like(m)
        on[0, :] = on[-1, :] = on[:, 0] = on[:, -1] = True
        sel = m & (on | touch)
    ey, ex = np.nonzero(sel)
    if len(ex) == 0:
        return False
    ea = _norm360(np.degrees(np.arctan2(ey - cy, ex - cx)) - a0)
    order = np.argsort(ea, kind="stable")
    ea, ex, ey = ea[order], ex[order].astype(np.float64), ey[order].astype(np.float64)

    def ssq(lo_a: float, lo_i: int, hi_a: float, hi_i: int) -> float:
        i0, i1 = np.searchsorted(ea, lo_a, "left"), np.searchsorted(ea, hi_a, "left")
        if i1 <= i0:
            return 0.0
        x0, y0, x1, y1 = (
            float(px[lo_i]),
            float(py[lo_i]),
            float(px[hi_i]),
            float(py[hi_i]),
        )
        xs_, ys_ = ex[i0:i1], ey[i0:i1]
        if x0 == x1:
            return float(((xs_ - x0) ** 2).sum())
        slope = (y1 - y0) / (x1 - x0)
        top = slope * (xs_ - x0) - (ys_ - y0)
        return float((top * top).sum() / (slope * slope + 1))

    def tri(i: int, j: int) -> float:
        x1, y1, x2, y2 = int(px[i]), int(py[i]), int(px[j]), int(py[j])
        return ((cx - x2) * (y1 - cy) - (cx - x1) * (y2 - cy)) * 0.5

    scale = 1.0 / (w + h)
    actual = w * h - bg_area
    e1_keys = sorted(edge1)
    for k0 in sorted(edge0):
        n0 = edge0[k0]
        lo, hi = max(k0 + 160, f1a), min(k0 + 200, 360.0)
        cands = [k for k in e1_keys if lo <= k <= hi]
        if not cands:
            continue
        s0 = ssq(0, far0, k0, n0)
        s1 = ssq(k0, n0, f1a, far1)
        ar0, ar1 = tri(far0, n0), tri(n0, far1)
        for k1 in cands:
            n1 = edge1[k1]
            s2 = ssq(f1a, far1, k1, n1)
            s3 = ssq(k1, n1, 360.0, far0)
            ar2, ar3 = tri(far1, n1), tri(n1, far0)
            dev = math.sqrt((s0 + s1 + s2 + s3) / len(ex)) * scale
            if dev > max_deviation:
                continue
            if actual < ar0 + ar1 + ar2 + ar3:
                continue
            return True
    return False


# ----------------------------------------------------------------------------- per frame
@dataclass
class SparkleSet:
    """The shapes found in one frame (boxes in frame pixels) and their score."""

    balls: list[PixelBox] = field(default_factory=list)
    stars: list[PixelBox] = field(default_factory=list)
    squares: list[PixelBox] = field(default_factory=list)
    lines: list[PixelBox] = field(default_factory=list)

    @property
    def alpha_square(self) -> float:
        """Score of squares, plus lines up to the squares' own score."""
        sq = SQUARE_ALPHA * len(self.squares)
        return sq + min(LINE_ALPHA * len(self.lines), sq)

    @property
    def alpha_star(self) -> float:
        """Score of the stars."""
        return STAR_ALPHA * len(self.stars)

    @property
    def alpha(self) -> float:
        """Total score of the frame."""
        return BALL_ALPHA * len(self.balls) + self.alpha_star + self.alpha_square

    def __str__(self) -> str:
        return (
            f"alpha={self.alpha:.1f} balls={len(self.balls)} stars={len(self.stars)} "
            f"squares={len(self.squares)} lines={len(self.lines)}"
        )


def sparkles(frame_bgr: Image) -> SparkleSet:
    """Best sparkle set over PA's four brightness thresholds, boxes in frame pixels."""
    frame_h, frame_w = frame_bgr.shape[:2]
    x, y, w, h = DETECTION_BOX
    x0, y0 = int(x * frame_w), int(y * frame_h)
    crop = frame_bgr[y0 : int((y + h) * frame_h), x0 : int((x + w) * frame_w)]
    rg = np.minimum(crop[..., 2], crop[..., 1])  # pixel passes if R and G >= threshold
    best = SparkleSet()
    for th in THRESHOLDS:
        s = SparkleSet()
        for o in find_objects(rg >= th, 20):
            box = (x0 + o.min_x, y0 + o.min_y, o.width, o.height)
            r = Radial(o, frame_w * frame_h)
            if r.is_ball():
                s.balls.append(box)
            elif r.is_star():
                s.stars.append(box)
            elif is_line(o):
                s.lines.append(box)
            elif is_square(o):
                s.squares.append(box)
        if best.alpha < s.alpha:
            best = s
    return best


# ----------------------------------------------------------------------------- whole encounter
@dataclass
class Verdict:
    """The outcome of one encounter.

    Attributes:
        shiny: Whether the encounter should be treated as (maybe) shiny.
        kind: ``"not_shiny"``, ``"star"``, ``"square"`` or ``"unknown_shiny"``.
        alpha: Final score, including the dialog-delay bonus.
        sparkle_alpha: Best single-frame score, without the bonus.
        star_alpha: Best star score over all frames.
        square_alpha: Best square (plus line) score over all frames.
        wild_gap_ms: Time between the two battle dialogs, if it was measured.
        best_frame: Identifier of the frame with the best star/square score.
    """

    shiny: bool
    kind: str
    alpha: float
    sparkle_alpha: float
    star_alpha: float
    square_alpha: float
    wild_gap_ms: float | None
    best_frame: float | None

    def __str__(self) -> str:
        gap = f"{self.wild_gap_ms:.0f}ms" if self.wild_gap_ms is not None else "?"
        return (
            f"{self.kind} alpha={self.alpha:.2f} (sparkles {self.sparkle_alpha:.2f}, "
            f"star {self.star_alpha:.2f}, square {self.square_alpha:.2f}, gap {gap})"
        )


class EncounterTracker:
    """Tracks one encounter's dialogs and sparkles and rules on it.

    Feed every frame from the start of the battle until the battle menu shows.
    Mirrors PA's EncounterDialogTracker + ShinySparkleAggregator.
    """

    BEFORE: ClassVar[int] = 0
    WILD: ClassVar[int] = 1
    YOURS: ClassVar[int] = 2
    POST: ClassVar[int] = 3

    def __init__(self, start_time: float) -> None:
        self.state = self.BEFORE
        self.dialog_on = False
        self.end_dialog = start_time
        self.wild_gap_ms: float | None = None
        self.best_overall = 0.0
        self.best_star = 0.0
        self.best_square = 0.0
        self.best_type = 0.0
        self.best_frame: float | None = None
        self.frames_checked = 0

    def dialog(self, on: bool, t: float) -> None:  # noqa: FBT001 - called positionally by the runner
        """Report whether the battle dialog box is showing at time ``t`` (seconds)."""
        if on == self.dialog_on:
            return
        self.dialog_on = on
        if not on:
            self.end_dialog = t
            return
        gap = (t - self.end_dialog) * 1000
        if self.state == self.WILD:
            self.wild_gap_ms = gap
        if self.state < self.POST:
            self.state += 1

    @property
    def in_wild_animation(self) -> bool:
        """True between the first dialog ("A wild ... appeared!") and the second."""
        return self.state == self.WILD

    def add_sparkles(self, s: SparkleSet, frame_id: float | None = None) -> None:
        """Fold one frame's sparkle set into the best scores."""
        self.frames_checked += 1
        self.best_overall = max(self.best_overall, s.alpha)
        self.best_star = max(self.best_star, s.alpha_star)
        self.best_square = max(self.best_square, s.alpha_square)
        t = max(s.alpha_star, s.alpha_square)
        if self.best_type < t:
            self.best_type, self.best_frame = t, frame_id

    def battle_menu(self, t: float) -> None:
        """Report that the battle menu appeared at time ``t``, closing the wild gap."""
        if self.state == self.WILD:
            self.wild_gap_ms = (t - self.end_dialog) * 1000

    def verdict(self) -> Verdict:
        """Combine the best scores and the dialog gap into a final decision."""
        alpha = self.best_overall
        g = self.wild_gap_ms
        if (
            g is not None
            and SHINY_DIALOG_DELAY_MS - 300 <= g <= SHINY_DIALOG_DELAY_MS + 500
        ):
            alpha += DIALOG_ALPHA
        if alpha < ALPHA_THRESHOLD:
            kind = "not_shiny"
        elif self.best_star > 0 and self.best_star > self.best_square:
            kind = "star"
        elif self.best_square > 0 and self.best_square > self.best_star * 2:
            kind = "square"
        else:
            kind = "unknown_shiny"
        return Verdict(
            kind != "not_shiny",
            kind,
            alpha,
            self.best_overall,
            self.best_star,
            self.best_square,
            g,
            self.best_frame,
        )
