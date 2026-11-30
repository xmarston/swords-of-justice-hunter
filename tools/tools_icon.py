"""
Render the app icon (option 2, "Escudo": shield + shiny sparkle) to ui/icon.ico
and ui/icon.png, from the same geometry as ui/icon.svg.

    python tools_icon.py
"""

import pathlib

from PIL import Image, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parents[1] / "src" / "sojhunter"
S = 16  # supersampling: draw the 64-unit design at 1024 px


def cubic(p0, p1, p2, p3, n=24):
    pts = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        pts.append((u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
                    u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]))
    return pts


def shield():
    # M32 8 L50 15 V30 C50 41 43 50 32 55 C21 50 14 41 14 30 V15 Z
    pts = [(32, 8), (50, 15), (50, 30)]
    pts += cubic((50, 30), (50, 41), (43, 50), (32, 55))
    pts += cubic((32, 55), (21, 50), (14, 41), (14, 30))
    pts += [(14, 15)]
    return [(x * S, y * S) for x, y in pts]


SPARK = [(32, 20), (34.6, 28.4), (43, 31), (34.6, 33.6), (32, 42), (29.4, 33.6), (21, 31), (29.4, 28.4)]


def render() -> Image.Image:
    img = Image.new("RGBA", (64 * S, 64 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, 64 * S - 1, 64 * S - 1), radius=14 * S, fill="#0D1724")
    sh = shield()
    d.polygon(sh, fill="#1C3350")
    d.line(sh + [sh[0]], fill="#8CC4F5", width=int(2.4 * S), joint="curve")
    d.polygon([(x * S, y * S) for x, y in SPARK], fill="#8CC4F5")
    return img


def main():
    big = render()
    sizes = [256, 128, 64, 48, 32, 24, 16]
    big.resize((256, 256), Image.LANCZOS).save(ROOT / "ui" / "icon.png")
    big.resize((256, 256), Image.LANCZOS).save(ROOT / "ui" / "icon.ico", sizes=[(s, s) for s in sizes])
    print("wrote ui/icon.ico and ui/icon.png")


if __name__ == "__main__":
    main()
