"""Screen-state detectors for Pokémon Sword/Shield (any 16:9 capture, any game language).

All regions are fractions of the frame (x, y, w, h), so any 16:9 resolution works.
Each detector looks at a few small patches and simple colour statistics; nothing
here depends on text, so the language only matters for the layout (which is the
same in every language).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

#: A BGR uint8 frame (any 16:9 resolution).
Image = npt.NDArray[np.uint8]
#: A float colour triple (B, G, R), e.g. a mean over a patch.
Colour = npt.NDArray[np.floating]
#: A fractional region of the frame: x, y, width, height.
Box = tuple[float, float, float, float]

# Thresholds below were measured on Sword/Shield captures (8-bit BGR, 0-255 per channel).
# Brightness of an idle (white) and a selected (black) menu icon / pill:
SELECTED_MAX = 130  # a selected X-menu or camp icon pulses at 60-90
IDLE_MIN = 170  # idle icons measure 200+
PILL_SELECTED_MAX = 90  # battle command pills: black when selected
PILL_IDLE_MIN = 180  # ...white when idle
BLACK_SUM_MAX = 40  # whole-screen black: mean B+G+R below this
BLACK_STD_MAX = 15
WHITE_SUM_MIN = 600  # whole-screen white: mean B+G+R above this
WHITE_STD_MAX = 20
BOTTOM_BAR_SUM_MAX = 30  # the thin hint bar along the bottom edge is black
RED_R_MIN, RED_G_MAX, RED_B_MAX = 170, 80, 110  # the X menu's red background
XMENU_RED_POINTS_MIN = 4  # of 5 sampled points must be red
OPTIONS_B_MIN, OPTIONS_BG_GAP_MIN, OPTIONS_R_MIN = 220, 70, 130
OPTIONS_STD_MAX = 40


# ----------------------------------------------------------------------------- helpers
def crop(img: Image, box: Box) -> Image:
    """The part of ``img`` inside a fractional ``(x, y, w, h)`` box."""
    h, w = img.shape[:2]
    x, y, bw, bh = box
    return img[int(y * h) : int((y + bh) * h), int(x * w) : int((x + bw) * w)]


def stats(img: Image, box: Box) -> tuple[Colour, float]:
    """(mean BGR as float array, sum of per-channel std)."""
    p = crop(img, box).reshape(-1, 3).astype(np.float32)
    return p.mean(0), float(p.std(0).sum())


def brightness(img: Image, box: Box) -> float:
    """Mean over all pixels and channels of a box."""
    return float(crop(img, box).mean())


def is_red(bgr: Colour | tuple[float, float, float]) -> bool:
    """Whether a BGR colour is the X menu's red."""
    b, g, r = bgr
    return r > RED_R_MIN and g < RED_G_MAX and b < RED_B_MAX


# ----------------------------------------------------------------------------- whole-screen
def is_black(img: Image) -> bool:
    """Whole screen is black (loading, fades)."""
    mean, std = stats(img, (0.1, 0.1, 0.8, 0.8))
    return bool(mean.sum() < BLACK_SUM_MAX and std < BLACK_STD_MAX)


def is_white(img: Image) -> bool:
    """Whole screen is white (the flash when a battle starts)."""
    mean, std = stats(img, (0.2, 0.2, 0.6, 0.6))
    return bool(mean.sum() > WHITE_SUM_MIN and std < WHITE_STD_MAX)


# ----------------------------------------------------------------------------- X menu
# Two rows of five round icons. Centres measured on the 1080p capture. Players can rearrange
# the icons, so slots are reported by position: 0-4 top row, 5-9 bottom row (the game's default
# layout ends with Options at 8 and Camp at 9).
XMENU_COLS = (0.133, 0.317, 0.500, 0.683, 0.866)
XMENU_ROWS = (0.225, 0.560)
XMENU_SLOT_COUNT = len(XMENU_COLS) * len(XMENU_ROWS)
XMENU_RED_POINTS = (
    (0.43, 0.41),
    (0.22, 0.41),
    (0.60, 0.41),
    (0.40, 0.75),
    (0.60, 0.75),
)


def xmenu_bg_ok(img: Image) -> int:
    """How many of the X menu's red sample points are red (0-5)."""
    return sum(is_red(stats(img, (x, y, 0.03, 0.025))[0]) for x, y in XMENU_RED_POINTS)


def _slot_darkness(
    img: Image,
    cx: float,
    cy: float,
    *,
    dx: float = 0.040,
    w: float = 0.012,
    h: float = 0.03,
) -> float:
    """Brightness just inside the left edge of an icon circle (white = idle, black = selected)."""
    return brightness(img, (cx - dx - w / 2, cy - h / 2, w, h))


def xmenu_cursor(img: Image) -> str | None:
    """Returns the selected slot ("0"-"9"), "unknown", or None if this isn't the X menu."""
    if xmenu_bg_ok(img) < XMENU_RED_POINTS_MIN:
        return None
    vals = [_slot_darkness(img, cx, cy) for cy in XMENU_ROWS for cx in XMENU_COLS]
    order = np.argsort(vals)
    darkest, second = vals[order[0]], vals[order[1]]
    # The selected icon is black but pulses (measured 60-90); idle icons are 200+.
    if darkest < SELECTED_MAX and second > IDLE_MIN:
        return str(int(order[0]))
    return "unknown"


# ----------------------------------------------------------------------------- camp
CAMP_ICONS: dict[str, tuple[float, float]] = {
    "toys": (0.656, 0.833),
    "cooking": (0.789, 0.833),
    "leave": (0.922, 0.833),
}


def camp_menu_cursor(img: Image) -> str | None:
    """Selected entry of the camp X menu (toys/cooking/leave), or None."""
    vals = {
        k: _slot_darkness(img, cx, cy, dx=0.024, w=0.008, h=0.03)
        for k, (cx, cy) in CAMP_ICONS.items()
    }
    dark = [k for k, v in vals.items() if v < SELECTED_MAX]
    light = [k for k, v in vals.items() if v > IDLE_MIN]
    if len(dark) == 1 and len(light) == 2:
        return dark[0]
    return None


def bottom_bar(img: Image) -> bool:
    """The thin black hint bar along the bottom edge (menus, camp)."""
    mean, _std = stats(img, (0.0, 0.982, 0.55, 0.016))
    return bool(mean.sum() < BOTTOM_BAR_SUM_MAX)


# ----------------------------------------------------------------------------- battle
# Right-hand command pills: LUCHAR, POKÉMON, BOLSA, HUIR.
BATTLE_ROWS = (0.615, 0.722, 0.830, 0.937)
BATTLE_ITEMS = ("fight", "pokemon", "bag", "run")


def battle_menu_cursor(img: Image) -> str | None:
    """Selected command of the battle menu ("fight", "pokemon", "bag", "run"), or None."""
    # Thin strip inside each pill, just above the text: white pill = idle, black = selected.
    vals = [brightness(img, (0.83, y - 0.034, 0.05, 0.010)) for y in BATTLE_ROWS]
    dark = [i for i, v in enumerate(vals) if v < PILL_SELECTED_MAX]
    light = [i for i, v in enumerate(vals) if v > PILL_IDLE_MIN]
    if len(dark) == 1 and len(light) == 3:
        return BATTLE_ITEMS[dark[0]]
    return None


# The ball list X opens in battle: a black header (ball icon, name, count) over a white
# panel, bottom right, with a black "Use" pill. It covers the command pills, and with a
# dark background behind the panel they can still read as a battle menu, so classify()
# looks for this list first. Measured on a catch recording (black 1-2, white 253+).
BALL_LIST_BLACK = (
    (0.69, 0.627, 0.03, 0.008),  # header, above the ball's name
    (0.90, 0.627, 0.03, 0.008),
    (0.84, 0.85, 0.02, 0.02),  # the "Use" pill
)
BALL_LIST_WHITE = ((0.60, 0.70, 0.02, 0.03), (0.93, 0.80, 0.03, 0.03))
PANEL_BLACK_MAX = 60  # mean B+G+R
PANEL_WHITE_MIN = 220  # every channel
PANEL_STD_MAX = 25
# Top half of the selected ball's icon, left of its name. The Master Ball's is purple,
# measured (175, 51, 161) BGR; Poké (86, 141, 199), Great (168, 119, 109) and
# Ultra Ball (115, 160, 161) are nowhere near.
BALL_ICON = (0.657, 0.638, 0.016, 0.012)
MASTER_BR_MIN = 120  # blue and red both high...
MASTER_G_RATIO = 0.5  # ...and green well below both


def ball_list(img: Image) -> str | None:
    """The battle ball list, or None when it isn't on screen.

    "master" if the Master Ball is selected, "other" for any other ball.
    """
    for box in BALL_LIST_BLACK:
        mean, std = stats(img, box)
        if mean.sum() > PANEL_BLACK_MAX or std > PANEL_STD_MAX:
            return None
    for box in BALL_LIST_WHITE:
        mean, std = stats(img, box)
        if mean.min() < PANEL_WHITE_MIN or std > PANEL_STD_MAX:
            return None
    b, g, r = stats(img, BALL_ICON)[0]
    purple = min(b, r) > MASTER_BR_MIN and g < MASTER_G_RATIO * min(b, r)
    return "master" if purple else "other"


def _is_grey(mean: Colour, std: float, max_sum: float, max_std: float) -> bool:
    """PA's is_grey(): dark enough, flat enough, and (if bright enough to tell) colourless."""
    total = mean.sum()
    if total > max_sum or std > max_std:
        return False
    if total < 100:
        return True
    return float(np.linalg.norm(mean / total - 1 / 3)) <= 0.1


def battle_dialog(img: Image) -> bool:
    """Grey dialog box at the bottom of the battle screen.

    Exact port of the BattleDialogDetector of Pokemon Automation
    (Arduino-Source, PokemonSwSh/Inference/Battles).
    """
    bottom, sb = stats(img, (0.50, 0.89, 0.40, 0.07))
    if not _is_grey(bottom, sb, 200, 10):
        return False
    left, sl = stats(img, (0.01, 0.82, 0.03, 0.07))
    if not _is_grey(left, sl, 200, 5):
        return False
    right, sr = stats(img, (0.97, 0.87, 0.02, 0.09))
    if not _is_grey(right, sr, 200, 5):
        return False
    if float(np.linalg.norm(left - right)) > 10:
        return False
    return bool(left.sum() <= bottom.sum() and right.sum() <= bottom.sum())


# ----------------------------------------------------------------------------- overworld
# The Y-Comm button (white tile, blue icon, black "Y" badge) in the bottom-left
# corner is only drawn while walking around.
def overworld(img: Image) -> bool:
    """The Y-Comm button is showing (the player is walking around).

    Everything is relative to the tile's brightness, so it also works when the
    Switch dims the screen (measured: tile 252 normal, 77 dimmed; the blue icon
    scales the same way).
    """
    white, sw = stats(img, (0.0031, 0.9259, 0.0063, 0.0093))
    w = float(white.mean())
    if not (w > 50 and white.max() - white.min() < 0.1 * w + 8 and sw < 0.25 * w):
        return False
    for box in ((0.0224, 0.9472, 0.0031, 0.0056), (0.0224, 0.9815, 0.0026, 0.0074)):
        b, g, r = stats(img, box)[0]
        if not (b > 0.8 * w and g < 0.45 * b and r < 0.3 * b):
            return False
    black, _ = stats(img, (0.0406, 0.9074, 0.0026, 0.0046))
    return bool(black.sum() < 0.12 * 3 * w)


# ----------------------------------------------------------------------------- options
def options_menu(img: Image) -> bool:
    """The options screen's lavender background is on the left edge."""
    mean, std = stats(img, (0.02, 0.30, 0.06, 0.40))
    b, g, r = mean  # lavender background, measured (251, 143, 166)
    return bool(
        b > OPTIONS_B_MIN
        and b - g > OPTIONS_BG_GAP_MIN
        and r > OPTIONS_R_MIN
        and std < OPTIONS_STD_MAX
    )


# ----------------------------------------------------------------------------- classifier
@dataclass
class State:
    """What the screen shows: a name plus an optional detail (e.g. the cursor)."""

    name: str
    detail: str | None = None

    def __str__(self) -> str:
        return f"{self.name}:{self.detail}" if self.detail else self.name


def classify(img: Image) -> State:  # noqa: PLR0911 - one return per screen, in priority order
    """Name the screen in ``img``; "other" when nothing matches."""
    if is_black(img):
        return State("black")
    if is_white(img):
        return State("white")
    cur = xmenu_cursor(img)
    if cur:
        return State("xmenu", cur)
    cur = ball_list(img)
    if cur:
        return State("ball_list", cur)
    cur = battle_menu_cursor(img)
    if cur:
        return State("battle_menu", cur)
    if battle_dialog(img):
        return State("battle_dialog")
    if options_menu(img):
        return State("options")
    if bottom_bar(img):
        cur = camp_menu_cursor(img)
        return State("camp_menu", cur) if cur else State("camp")
    if overworld(img):
        return State("overworld")
    return State("other")
