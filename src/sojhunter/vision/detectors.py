"""Screen-state detectors for Pokémon Sword/Shield (any 16:9 capture, any game language).

All regions are fractions of the frame (x, y, w, h), so any 16:9 resolution works.
Each detector looks at a few small patches and simple colour statistics; nothing
here depends on text, so the language only matters for the layout (which is the
same in every language).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


# ----------------------------------------------------------------------------- helpers
def crop(img, box):
    h, w = img.shape[:2]
    x, y, bw, bh = box
    return img[int(y * h) : int((y + bh) * h), int(x * w) : int((x + bw) * w)]


def stats(img, box):
    """(mean BGR as float array, sum of per-channel std)."""
    p = crop(img, box).reshape(-1, 3).astype(np.float32)
    return p.mean(0), float(p.std(0).sum())


def brightness(img, box) -> float:
    return float(crop(img, box).mean())


def is_red(bgr) -> bool:
    b, g, r = bgr
    return r > 170 and g < 80 and b < 110


# ----------------------------------------------------------------------------- whole-screen
def is_black(img) -> bool:
    mean, std = stats(img, (0.1, 0.1, 0.8, 0.8))
    return mean.sum() < 40 and std < 15


def is_white(img) -> bool:
    mean, std = stats(img, (0.2, 0.2, 0.6, 0.6))
    return mean.sum() > 600 and std < 20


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


def xmenu_bg_ok(img) -> int:
    return sum(is_red(stats(img, (x, y, 0.03, 0.025))[0]) for x, y in XMENU_RED_POINTS)


def _slot_darkness(img, cx, cy, dx=0.040, w=0.012, h=0.03):
    """Brightness just inside the left edge of an icon circle (white = idle, black = selected)."""
    return brightness(img, (cx - dx - w / 2, cy - h / 2, w, h))


def xmenu_cursor(img):
    """Returns the selected slot ("0"-"9"), "unknown", or None if this isn't the X menu."""
    if xmenu_bg_ok(img) < 4:
        return None
    vals = [_slot_darkness(img, cx, cy) for cy in XMENU_ROWS for cx in XMENU_COLS]
    order = np.argsort(vals)
    darkest, second = vals[order[0]], vals[order[1]]
    # The selected icon is black but pulses (measured 60-90); idle icons are 200+.
    if darkest < 130 and second > 170:
        return str(int(order[0]))
    return "unknown"


# ----------------------------------------------------------------------------- camp
CAMP_ICONS = {
    "toys": (0.656, 0.833),
    "cooking": (0.789, 0.833),
    "leave": (0.922, 0.833),
}


def camp_menu_cursor(img):
    """Selected entry of the camp X menu (toys/cooking/leave), or None."""
    vals = {
        k: _slot_darkness(img, cx, cy, dx=0.024, w=0.008, h=0.03)
        for k, (cx, cy) in CAMP_ICONS.items()
    }
    dark = [k for k, v in vals.items() if v < 130]
    light = [k for k, v in vals.items() if v > 170]
    if len(dark) == 1 and len(light) == 2:
        return dark[0]
    return None


def bottom_bar(img) -> bool:
    """The thin black hint bar along the bottom edge (menus, camp)."""
    mean, std = stats(img, (0.0, 0.982, 0.55, 0.016))
    return mean.sum() < 30


# ----------------------------------------------------------------------------- battle
# Right-hand command pills: LUCHAR, POKÉMON, BOLSA, HUIR.
BATTLE_ROWS = (0.615, 0.722, 0.830, 0.937)
BATTLE_ITEMS = ("fight", "pokemon", "bag", "run")


def battle_menu_cursor(img):
    # Thin strip inside each pill, just above the text: white pill = idle, black = selected.
    vals = [brightness(img, (0.83, y - 0.034, 0.05, 0.010)) for y in BATTLE_ROWS]
    dark = [i for i, v in enumerate(vals) if v < 90]
    light = [i for i, v in enumerate(vals) if v > 180]
    if len(dark) == 1 and len(light) == 3:
        return BATTLE_ITEMS[dark[0]]
    return None


def _is_grey(mean, std, max_sum, max_std) -> bool:
    """PA's is_grey(): dark enough, flat enough, and (if bright enough to tell) colourless."""
    total = mean.sum()
    if total > max_sum or std > max_std:
        return False
    if total < 100:
        return True
    return float(np.linalg.norm(mean / total - 1 / 3)) <= 0.1


def battle_dialog(img) -> bool:
    """Grey dialog box at the bottom of the battle screen (exact port of PA's BattleDialogDetector)."""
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
    return left.sum() <= bottom.sum() and right.sum() <= bottom.sum()


# ----------------------------------------------------------------------------- overworld
# The Y-Comm button (white tile, blue icon, black "Y" badge) in the bottom-left
# corner is only drawn while walking around.
def overworld(img) -> bool:
    """Relative to the tile's brightness, so it also works when the Switch dims the screen
    (measured: tile 252 normal, 77 dimmed; the blue icon scales the same way).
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
    return black.sum() < 0.12 * 3 * w


# ----------------------------------------------------------------------------- options
def options_menu(img) -> bool:
    mean, std = stats(img, (0.02, 0.30, 0.06, 0.40))
    b, g, r = mean  # lavender background, measured (251, 143, 166)
    return b > 220 and b - g > 70 and r > 130 and std < 40


# ----------------------------------------------------------------------------- classifier
@dataclass
class State:
    name: str
    detail: str | None = None

    def __str__(self):
        return f"{self.name}:{self.detail}" if self.detail else self.name


def classify(img) -> State:
    if is_black(img):
        return State("black")
    if is_white(img):
        return State("white")
    cur = xmenu_cursor(img)
    if cur:
        return State("xmenu", cur)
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
