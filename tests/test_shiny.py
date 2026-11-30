"""Tests for the sparkle detector and the encounter tracker (synthetic frames only)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np
import numpy.typing as npt
import pytest

from sojhunter.vision import shiny

if TYPE_CHECKING:
    from collections.abc import Callable

Image = npt.NDArray[np.uint8]
Boxes = list[tuple[int, ...]]


def _star_points(cx: int, cy: int, r: int) -> npt.NDArray[np.int32]:
    pts = []
    for i in range(10):
        ang = np.pi / 2 + i * np.pi / 5
        rad = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rad * np.cos(ang), cy - rad * np.sin(ang)))
    return np.array(pts, np.int32)


def _diamond(cx: int, cy: int, r: int) -> npt.NDArray[np.int32]:
    return np.array([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], np.int32)


def _wedge(cx: int, cy: int, half: int) -> npt.NDArray[np.int32]:
    """A thin horizontal sliver, widest in the middle (what PA calls a line)."""
    return np.array(
        [(cx - half, cy), (cx, cy - 4), (cx + half, cy), (cx, cy + 5)], np.int32
    )


def sparkle_frame(seed: int, w: int = 1920, h: int = 1080) -> Image:
    """Dark noisy frame with bright shapes in the top-right detection area."""
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 40, (h, w, 3), dtype=np.uint8)
    for _ in range(int(rng.integers(4, 10))):
        cx = int(rng.integers(int(w * 0.55), int(w * 0.95)))
        cy = int(rng.integers(int(h * 0.1), int(h * 0.7)))
        size = int(rng.integers(12, 40))
        shade = int(rng.integers(210, 256))
        colour = (int(rng.integers(150, 256)), shade, shade)
        kind = int(rng.integers(0, 5))
        if kind == 0:
            cv2.circle(img, (cx, cy), size, colour, -1)
        elif kind == 1:
            cv2.fillPoly(img, [_star_points(cx, cy, size)], colour)
        elif kind == 2:
            cv2.polylines(img, [_diamond(cx, cy, size + 10)], True, colour, 5)
        elif kind == 3:
            cv2.fillPoly(img, [_wedge(cx, cy, 150)], colour)
        else:
            cv2.line(img, (cx - size, cy - size), (cx + size, cy + size), colour, 5)
            cv2.line(img, (cx - size, cy + size), (cx + size, cy - size), colour, 5)
    return img


def blank(w: int = 1920, h: int = 1080) -> Image:
    return np.zeros((h, w, 3), np.uint8)


def one_shape(draw: Callable[[Image], object]) -> shiny.SparkleSet:
    img = blank()
    draw(img)
    return shiny.sparkles(img)


WHITE = (255, 255, 255)


# ---------------------------------------------------------------- golden
# Outputs of the reference implementation (PA port as first committed) per seed:
# (alpha, balls, stars, squares, lines), boxes as (x, y, w, h) in frame pixels.
GOLDEN: dict[int, tuple[float, Boxes, Boxes, Boxes, Boxes]] = {
    0: (
        2.0,
        [(1019, 431, 79, 79)],
        [(1478, 131, 54, 51), (1292, 196, 60, 57)],
        [(1102, 372, 91, 91)],
        [(1278, 634, 301, 10)],
    ),
    3: (0.0, [], [], [], []),
    6: (0.9, [(1425, 359, 79, 79)], [(1396, 153, 46, 44)], [], [(1094, 361, 301, 10)]),
    9: (
        1.7,
        [(1279, 131, 75, 75), (1421, 305, 31, 31), (1379, 406, 71, 71)],
        [(1210, 671, 48, 46)],
        [],
        [(1638, 727, 282, 10)],
    ),
    12: (
        1.0,
        [(1411, 366, 81, 81)],
        [],
        [(1256, 601, 105, 105)],
        [(1404, 235, 301, 10), (1077, 714, 301, 10)],
    ),
    15: (
        1.3,
        [(1051, 270, 53, 53), (1240, 523, 77, 77)],
        [(1621, 330, 64, 60)],
        [],
        [(1210, 246, 301, 10), (1346, 277, 301, 10)],
    ),
    18: (
        2.1,
        [(1391, 199, 75, 75)],
        [(1036, 713, 40, 38)],
        [(1723, 510, 71, 71), (1596, 685, 65, 65)],
        [(1214, 316, 301, 10), (1064, 684, 301, 10)],
    ),
    21: (
        1.5,
        [(1559, 259, 49, 49)],
        [(1305, 110, 56, 53)],
        [(1488, 512, 99, 99)],
        [(1131, 297, 301, 10)],
    ),
    24: (
        0.4,
        [(1208, 686, 61, 61)],
        [],
        [],
        [(1317, 313, 301, 10), (1175, 577, 301, 10)],
    ),
    27: (
        1.2,
        [(1129, 119, 31, 31), (1266, 357, 83, 83), (1048, 675, 69, 69)],
        [],
        [],
        [],
    ),
    30: (0.9, [(1245, 482, 85, 85)], [(1647, 340, 46, 44)], [], []),
    33: (
        1.4,
        [(1633, 586, 85, 85)],
        [(1531, 590, 26, 24), (1324, 690, 68, 64)],
        [],
        [(1608, 564, 301, 10)],
    ),
    36: (1.2, [(1046, 459, 59, 59)], [(1176, 219, 50, 48)], [(1771, 140, 63, 63)], []),
    39: (
        2.1,
        [(1571, 226, 69, 69)],
        [(1404, 703, 38, 35)],
        [(1524, 410, 77, 77), (1209, 700, 91, 91)],
        [(1052, 148, 301, 10), (1534, 624, 301, 10)],
    ),
}


@pytest.mark.parametrize("seed", sorted(GOLDEN))
def test_sparkles_golden(seed: int) -> None:
    """Pins the detector's output on seeded synthetic frames.

    The detector is an exact port of Pokemon Automation's, so any change here
    means the port drifted (or the OpenCV drawing primitives changed).
    """
    alpha, balls, stars, squares, lines = GOLDEN[seed]
    result = shiny.sparkles(sparkle_frame(seed))
    assert round(result.alpha, 6) == alpha
    assert result.balls == balls
    assert result.stars == stars
    assert result.squares == squares
    assert result.lines == lines


# ---------------------------------------------------------------- shapes
def test_black_frame_has_no_sparkles() -> None:
    result = shiny.sparkles(blank())
    assert result.alpha == 0
    assert (result.balls, result.stars, result.squares, result.lines) == (
        [],
        [],
        [],
        [],
    )


def test_small_black_frame() -> None:
    assert shiny.sparkles(blank(1280, 720)).alpha == 0


def test_star_shape_is_a_star() -> None:
    result = one_shape(lambda i: cv2.fillPoly(i, [_star_points(1500, 300, 40)], WHITE))
    assert len(result.stars) == 1
    assert result.alpha == pytest.approx(shiny.STAR_ALPHA)


def test_diamond_outline_is_a_square() -> None:
    result = one_shape(
        lambda i: cv2.polylines(i, [_diamond(1500, 300, 45)], True, WHITE, 5)
    )
    assert len(result.squares) == 1
    assert result.alpha == pytest.approx(shiny.SQUARE_ALPHA)


def test_cross_is_a_ball() -> None:
    def draw(img: Image) -> None:
        cv2.line(img, (1470, 270), (1530, 330), WHITE, 5)
        cv2.line(img, (1470, 330), (1530, 270), WHITE, 5)

    result = one_shape(draw)
    assert len(result.balls) == 1
    assert result.alpha == pytest.approx(shiny.BALL_ALPHA)


def test_shapes_outside_the_detection_box_are_ignored() -> None:
    # The box starts at x = 50 % and y = 5 %: this star is on the left of it.
    result = one_shape(lambda i: cv2.fillPoly(i, [_star_points(300, 300, 40)], WHITE))
    assert result.alpha == 0


def test_dim_shapes_are_ignored() -> None:
    dim = (0x90, 0x90, 0x90)  # below the lowest threshold (0xA0)
    result = one_shape(lambda i: cv2.fillPoly(i, [_star_points(1500, 300, 40)], dim))
    assert result.alpha == 0


def test_find_objects_filters_by_area_and_reports_geometry() -> None:
    binary = np.zeros((100, 200), np.bool_)
    binary[10:20, 30:60] = True  # 10 x 30
    binary[50:52, 100:102] = True  # 4 px
    objs = list(shiny.find_objects(binary, 20))
    assert len(objs) == 1
    obj = objs[0]
    assert (obj.min_x, obj.min_y, obj.width, obj.height, obj.area) == (
        30,
        10,
        30,
        10,
        300,
    )
    assert obj.cx == pytest.approx(14.5)
    assert obj.cy == pytest.approx(4.5)


def test_is_line_on_wedge_and_not_on_block() -> None:
    img = blank()
    cv2.fillPoly(img, [_wedge(1500, 300, 150)], WHITE)
    mask = np.minimum(img[..., 2], img[..., 1]) >= 0xA0
    (wedge,) = shiny.find_objects(mask, 20)
    assert shiny.is_line(wedge)
    block = np.zeros((200, 400), np.bool_)
    block[50:150, 50:350] = True
    (obj,) = shiny.find_objects(block, 20)
    assert not shiny.is_line(obj)
    assert not shiny.is_square(obj)  # no hole


def test_radial_ignores_tiny_and_huge_blobs() -> None:
    tiny = np.zeros((20, 20), np.bool_)
    tiny[5:8, 5:8] = True  # area 9 < 20
    (obj,) = shiny.find_objects(tiny, 1)
    radial = shiny.Radial(obj, 1920 * 1080)
    assert not radial.is_ball()
    assert not radial.is_star()
    big = np.ones((400, 400), np.bool_)  # far above the size limit
    (huge,) = shiny.find_objects(big, 1)
    assert not shiny.Radial(huge, 1920 * 1080).is_ball()


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0.5, 1.0), (-0.5, -1.0), (2.5, 3.0), (-2.5, -3.0), (1.4, 1.0)],
)
def test_cround_matches_cpp_round(value: float, expected: float) -> None:
    assert shiny._cround(value) == expected


# ---------------------------------------------------------------- scoring
def test_sparkle_set_alpha_formula() -> None:
    box = (0, 0, 1, 1)
    s = shiny.SparkleSet(balls=[box], stars=[box, box], squares=[box], lines=[box] * 3)
    # lines add at most as much as the squares themselves
    assert s.alpha_square == pytest.approx(0.6)
    assert s.alpha_star == pytest.approx(1.0)
    assert s.alpha == pytest.approx(0.4 + 1.0 + 0.6)
    assert "alpha=2.0" in str(s)


def test_lines_alone_score_nothing() -> None:
    assert shiny.SparkleSet(lines=[(0, 0, 1, 1)]).alpha == 0


def _tracker_with_gap(gap_ms: float | None, balls: int = 2) -> shiny.EncounterTracker:
    tracker = shiny.EncounterTracker(0.0)
    tracker.add_sparkles(shiny.SparkleSet(balls=[(0, 0, 1, 1)] * balls), 7)
    tracker.wild_gap_ms = gap_ms
    return tracker


@pytest.mark.parametrize(
    ("gap_ms", "shiny_expected"),
    [
        (None, False),
        (1999.9, False),
        (2000.0, True),
        (2300.0, True),
        (2800.0, True),
        (2800.1, False),
    ],
)
def test_gap_bonus_boundaries(gap_ms: float | None, shiny_expected: bool) -> None:
    verdict = _tracker_with_gap(gap_ms).verdict()  # 2 balls = 0.8; the bonus adds 1.2
    assert verdict.shiny is shiny_expected
    assert verdict.kind == ("unknown_shiny" if shiny_expected else "not_shiny")


def test_verdict_kinds() -> None:
    star = shiny.EncounterTracker(0.0)
    star.add_sparkles(shiny.SparkleSet(stars=[(0, 0, 1, 1)] * 4), 3)
    assert star.verdict().kind == "star"
    assert star.verdict().best_frame == 3
    square = shiny.EncounterTracker(0.0)
    square.add_sparkles(shiny.SparkleSet(squares=[(0, 0, 1, 1)] * 8), 4)
    assert square.verdict().kind == "square"
    mixed = shiny.EncounterTracker(0.0)
    mixed.add_sparkles(
        shiny.SparkleSet(stars=[(0, 0, 1, 1)] * 2, squares=[(0, 0, 1, 1)] * 5), 5
    )
    assert (
        mixed.verdict().kind == "unknown_shiny"
    )  # square alpha is not > 2x star alpha
    quiet = shiny.EncounterTracker(0.0)
    assert quiet.verdict().kind == "not_shiny"
    assert quiet.verdict().best_frame is None


def test_verdict_string() -> None:
    text = str(_tracker_with_gap(2300.0).verdict())
    assert "unknown_shiny" in text
    assert "gap 2300ms" in text
    assert "gap ?" in str(_tracker_with_gap(None).verdict())


def test_tracker_dialog_flow_measures_the_wild_gap() -> None:
    tracker = shiny.EncounterTracker(0.0)
    assert not tracker.in_wild_animation
    tracker.dialog(on=True, t=1.0)  # "A wild ... appeared!"
    assert tracker.in_wild_animation
    tracker.dialog(on=False, t=2.0)
    tracker.dialog(on=True, t=4.5)  # "Go! ..."
    assert tracker.wild_gap_ms == pytest.approx(2500.0)
    assert not tracker.in_wild_animation
    tracker.dialog(on=True, t=9.0)  # repeated state: ignored
    assert tracker.state == shiny.EncounterTracker.YOURS


def test_tracker_battle_menu_closes_the_gap_only_in_the_wild_state() -> None:
    tracker = shiny.EncounterTracker(0.0)
    tracker.battle_menu(5.0)
    assert tracker.wild_gap_ms is None
    tracker.dialog(on=True, t=1.0)
    tracker.dialog(on=False, t=2.0)
    tracker.battle_menu(4.0)
    assert tracker.wild_gap_ms == pytest.approx(2000.0)


def test_tracker_keeps_best_scores_and_counts_frames() -> None:
    tracker = shiny.EncounterTracker(0.0)
    tracker.add_sparkles(shiny.SparkleSet(stars=[(0, 0, 1, 1)]), 1)
    tracker.add_sparkles(shiny.SparkleSet(squares=[(0, 0, 1, 1)] * 3), 2)
    tracker.add_sparkles(shiny.SparkleSet(), 3)
    assert tracker.frames_checked == 3
    assert tracker.best_star == pytest.approx(0.5)
    assert tracker.best_square == pytest.approx(0.9)
    assert tracker.best_frame == 2
