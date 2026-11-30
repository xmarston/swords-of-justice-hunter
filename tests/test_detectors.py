"""Tests for the screen-state detectors, on synthetic frames."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import numpy.typing as npt
import pytest

from sojhunter.vision import detectors as d

Image = npt.NDArray[np.uint8]
Box = tuple[float, float, float, float]
SIZES = [(640, 360), (1280, 720), (1920, 1080)]
GREY = 128


def blank(w: int = 640, h: int = 360, value: int = GREY) -> Image:
    return np.full((h, w, 3), value, np.uint8)


def paint(img: Image, box: Box, bgr: tuple[int, int, int] | int) -> None:
    h, w = img.shape[:2]
    x, y, bw, bh = box
    img[int(y * h) : int((y + bh) * h), int(x * w) : int((x + bw) * w)] = bgr


def xmenu_frame(slot: int | None, w: int = 640, h: int = 360) -> Image:
    img = blank(w, h)
    for x, y in d.XMENU_RED_POINTS:
        paint(img, (x, y, 0.03, 0.025), (40, 40, 220))
    centres = [(cx, cy) for cy in d.XMENU_ROWS for cx in d.XMENU_COLS]
    for i, (cx, cy) in enumerate(centres):
        shade = 70 if i == slot else 255
        paint(img, (cx - 0.040 - 0.006, cy - 0.015, 0.012, 0.03), shade)
    return img


def battle_frame(selected: int | None, w: int = 640, h: int = 360) -> Image:
    img = blank(w, h)
    for i, y in enumerate(d.BATTLE_ROWS):
        paint(img, (0.83, y - 0.034, 0.05, 0.010), 20 if i == selected else 250)
    return img


def dialog_frame(w: int = 640, h: int = 360) -> Image:
    img = blank(w, h)
    paint(img, (0.50, 0.89, 0.40, 0.07), 60)
    paint(img, (0.01, 0.82, 0.03, 0.07), 55)
    paint(img, (0.97, 0.87, 0.02, 0.09), 55)
    return img


def camp_frame(selected: str | None, w: int = 640, h: int = 360) -> Image:
    img = blank(w, h)
    paint(img, (0.0, 0.982, 0.55, 0.018), 0)
    for name, (cx, cy) in d.CAMP_ICONS.items():
        shade = 60 if name == selected else 250
        paint(img, (cx - 0.024 - 0.004, cy - 0.015, 0.008, 0.03), shade)
    return img


def overworld_frame(w: int = 640, h: int = 360) -> Image:
    img = blank(w, h)
    paint(img, (0.0031, 0.9259, 0.0063, 0.0093), 250)
    for box in ((0.0224, 0.9472, 0.0031, 0.0056), (0.0224, 0.9815, 0.0026, 0.0074)):
        paint(img, box, (250, 60, 20))
    paint(img, (0.0406, 0.9074, 0.0026, 0.0046), 0)
    return img


def options_frame(w: int = 640, h: int = 360) -> Image:
    img = blank(w, h)
    paint(img, (0.02, 0.30, 0.06, 0.40), (251, 143, 166))
    return img


def ball_list_frame(icon: tuple[int, int, int], w: int = 640, h: int = 360) -> Image:
    img = blank(w, h, value=30)  # a dark battle background behind the panel
    for box in d.BALL_LIST_BLACK:
        paint(img, box, 1)
    for box in d.BALL_LIST_WHITE:
        paint(img, box, 254)
    paint(img, d.BALL_ICON, icon)
    return img


MASTER_ICON = (175, 51, 161)  # BGR, measured on a real frame
OTHER_ICONS = [(86, 141, 199), (168, 119, 109), (115, 160, 161)]  # Poké, Great, Ultra


def classify_frames() -> dict[str, Image]:
    """Named frames covering every state the classifier reports."""
    frames: dict[str, Image] = {
        "black": blank(value=0),
        "white": blank(value=255),
        "other": blank(),
        "dialog": dialog_frame(),
        "options": options_frame(),
        "overworld": overworld_frame(),
        "camp": camp_frame(None),
        "xmenu-unknown": xmenu_frame(None),
    }
    for slot in range(d.XMENU_SLOT_COUNT):
        frames[f"xmenu-{slot}"] = xmenu_frame(slot)
    for i in range(4):
        frames[f"battle-{i}"] = battle_frame(i)
    for name in d.CAMP_ICONS:
        frames[f"camp-{name}"] = camp_frame(name)
    return frames


def test_black_and_white() -> None:
    assert d.is_black(blank(value=0))
    assert not d.is_white(blank(value=0))
    assert d.is_white(blank(value=255))
    assert not d.is_black(blank(value=255))
    assert not d.is_black(blank())
    assert not d.is_white(blank())


def test_noise_is_neither_black_nor_white() -> None:
    noise = np.random.default_rng(1).integers(0, 256, (360, 640, 3), dtype=np.uint8)
    assert not d.is_black(noise)
    assert not d.is_white(noise)


@pytest.mark.parametrize("slot", range(d.XMENU_SLOT_COUNT))
def test_xmenu_cursor_reports_slot(slot: int) -> None:
    assert d.xmenu_cursor(xmenu_frame(slot)) == str(slot)


def test_xmenu_without_selection_is_unknown() -> None:
    assert d.xmenu_cursor(xmenu_frame(None)) == "unknown"


def test_xmenu_requires_red_background() -> None:
    assert d.xmenu_cursor(blank()) is None


@pytest.mark.parametrize(("w", "h"), SIZES)
def test_xmenu_is_resolution_independent(w: int, h: int) -> None:
    assert d.xmenu_cursor(xmenu_frame(8, w, h)) == "8"
    assert str(d.classify(xmenu_frame(3, w, h))) == "xmenu:3"


@pytest.mark.parametrize("index", range(4))
def test_battle_menu_cursor(index: int) -> None:
    assert d.battle_menu_cursor(battle_frame(index)) == d.BATTLE_ITEMS[index]


def test_battle_menu_needs_exactly_one_dark_pill() -> None:
    assert d.battle_menu_cursor(battle_frame(None)) is None
    img = battle_frame(0)
    paint(img, (0.83, d.BATTLE_ROWS[1] - 0.034, 0.05, 0.010), 20)
    assert d.battle_menu_cursor(img) is None


@pytest.mark.parametrize(("w", "h"), SIZES)
def test_battle_menu_is_resolution_independent(w: int, h: int) -> None:
    assert str(d.classify(battle_frame(2, w, h))) == "battle_menu:bag"


def test_battle_dialog_detected_and_rejected() -> None:
    assert d.battle_dialog(dialog_frame())
    assert not d.battle_dialog(blank(value=255))
    coloured = dialog_frame()
    paint(coloured, (0.50, 0.89, 0.40, 0.07), (200, 40, 40))
    assert not d.battle_dialog(coloured)


def test_is_grey_rules() -> None:
    dark = np.array([30.0, 30.0, 30.0], np.float32)
    assert d._is_grey(dark, 1.0, 200, 10)
    assert not d._is_grey(dark, 11.0, 200, 10)  # too noisy
    assert not d._is_grey(np.array([90.0, 90.0, 90.0], np.float32), 1.0, 200, 10)
    tinted = np.array([150.0, 30.0, 10.0], np.float32)
    assert not d._is_grey(tinted, 1.0, 400, 10)  # bright enough to see the colour
    assert d._is_grey(
        np.array([10.0, 20.0, 30.0], np.float32), 1.0, 200, 10
    )  # sum < 100


@pytest.mark.parametrize("name", list(d.CAMP_ICONS))
def test_camp_cursor(name: str) -> None:
    assert d.camp_menu_cursor(camp_frame(name)) == name
    assert str(d.classify(camp_frame(name))) == f"camp_menu:{name}"


def test_camp_without_cursor() -> None:
    assert d.camp_menu_cursor(camp_frame(None)) is None
    assert str(d.classify(camp_frame(None))) == "camp"


def test_other_states() -> None:
    assert str(d.classify(overworld_frame())) == "overworld"
    assert str(d.classify(options_frame())) == "options"
    assert str(d.classify(dialog_frame())) == "battle_dialog"
    assert str(d.classify(blank())) == "other"
    assert str(d.classify(blank(value=0))) == "black"
    assert str(d.classify(blank(value=255))) == "white"


def test_overworld_survives_dimming() -> None:
    img = overworld_frame()
    dimmed = (img.astype(np.float32) * 0.4).astype(np.uint8)
    assert d.overworld(dimmed)


def test_state_str() -> None:
    assert str(d.State("battle_menu", "fight")) == "battle_menu:fight"
    assert str(d.State("other")) == "other"
    assert d.State("a") == d.State("a", None)


def test_is_red() -> None:
    assert d.is_red((40, 40, 220))
    assert not d.is_red((40, 200, 220))


def test_slot_count() -> None:
    assert d.XMENU_SLOT_COUNT == 10


# ----------------------------------------------------------------------------- ball list
@pytest.mark.parametrize(("w", "h"), SIZES)
def test_ball_list_knows_the_master_ball(w: int, h: int) -> None:
    assert d.ball_list(ball_list_frame(MASTER_ICON, w, h)) == "master"
    assert str(d.classify(ball_list_frame(MASTER_ICON, w, h))) == "ball_list:master"


@pytest.mark.parametrize("icon", OTHER_ICONS)
def test_any_other_ball_is_other(icon: tuple[int, int, int]) -> None:
    assert d.ball_list(ball_list_frame(icon)) == "other"


def test_no_other_screen_reads_as_the_ball_list() -> None:
    for name, img in classify_frames().items():
        assert d.ball_list(img) is None, name


def test_the_ball_list_wins_over_the_battle_menu_behind_it() -> None:
    # Dark background where the FIGHT pill was, white panel over the other three.
    img = ball_list_frame(MASTER_ICON)
    for i, y in enumerate(d.BATTLE_ROWS):
        paint(img, (0.83, y - 0.034, 0.05, 0.010), 20 if i == 0 else 250)
    assert d.battle_menu_cursor(img) == "fight"
    assert str(d.classify(img)) == "ball_list:master"


FRAMES = Path(__file__).parent / "frames"


@pytest.mark.parametrize(
    ("name", "screen"),
    [
        ("battle_menu_fight", "battle_menu:fight"),
        ("ball_list_poke", "ball_list:other"),
        ("ball_list_great", "ball_list:other"),
        ("ball_list_ultra", "ball_list:other"),
        # This one used to read as the battle menu (FIGHT selected).
        ("ball_list_master", "ball_list:master"),
    ],
)
def test_real_catch_frames(name: str, screen: str) -> None:
    img = cv2.imread(str(FRAMES / f"{name}.jpg"))
    assert img is not None
    assert str(d.classify(img)) == screen
