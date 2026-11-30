"""
Render the app icon (design option 2, "escudo y espada": shield, sword and shiny sparkle)
to ui/icon.ico and ui/icon.png, from the same geometry as ui/icon.svg.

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
        pts.append(
            (
                u**3 * p0[0]
                + 3 * u * u * t * p1[0]
                + 3 * u * t * t * p2[0]
                + t**3 * p3[0],
                u**3 * p0[1]
                + 3 * u * u * t * p1[1]
                + 3 * u * t * t * p2[1]
                + t**3 * p3[1],
            )
        )
    return pts


def shield():
    # M32 8 L52 15 V30 C52 43 43 52 32 57 C21 52 12 43 12 30 V15 Z
    pts = [(32, 8), (52, 15), (52, 30)]
    pts += cubic((52, 30), (52, 43), (43, 52), (32, 57))
    pts += cubic((32, 57), (21, 52), (12, 43), (12, 30))
    pts += [(12, 15)]
    return [(x * S, y * S) for x, y in pts]


BLADE = [(32, 14), (34.4, 18.5), (34.4, 36), (29.6, 36), (29.6, 18.5)]
SPARK = [
    (46, 8),
    (47.8, 13.2),
    (53, 15),
    (47.8, 16.8),
    (46, 22),
    (44.2, 16.8),
    (39, 15),
    (44.2, 13.2),
]


def stroke(d, a, b, width, colour):
    """A line with round caps, like stroke-linecap="round"."""
    (x1, y1), (x2, y2), r = (a[0] * S, a[1] * S), (b[0] * S, b[1] * S), width * S / 2
    d.line((x1, y1, x2, y2), fill=colour, width=int(width * S))
    for x, y in ((x1, y1), (x2, y2)):
        d.ellipse((x - r, y - r, x + r, y + r), fill=colour)


def render() -> Image.Image:
    img = Image.new("RGBA", (64 * S, 64 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, 64 * S - 1, 64 * S - 1), radius=14 * S, fill="#14273D")
    sh = shield()
    d.polygon(sh, fill="#1C3350")
    d.line([*sh, sh[0]], fill="#8CC4F5", width=int(2.4 * S), joint="curve")
    d.polygon([(x * S, y * S) for x, y in BLADE], fill="#E6EDF5")
    stroke(d, (24, 37.5), (40, 37.5), 3.0, "#E6EDF5")  # guard
    stroke(d, (32, 39), (32, 44), 2.6, "#E6EDF5")  # grip
    d.ellipse(
        ((32 - 2.3) * S, (46.6 - 2.3) * S, (32 + 2.3) * S, (46.6 + 2.3) * S),
        fill="#E6EDF5",
    )  # pommel
    d.polygon([(x * S, y * S) for x, y in SPARK], fill="#FFE27A")
    return img


def main():
    big = render()
    sizes = [256, 128, 64, 48, 32, 24, 16]
    big.resize((256, 256), Image.LANCZOS).save(ROOT / "ui" / "icon.png")
    big.resize((256, 256), Image.LANCZOS).save(
        ROOT / "ui" / "icon.ico", sizes=[(s, s) for s in sizes]
    )
    print("wrote ui/icon.ico and ui/icon.png")


if __name__ == "__main__":
    main()
