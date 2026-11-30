"""
Make the app icon from its artwork: the round gold-rimmed emblem in packaging/icon-source.jpg
is cut out with a transparent background and written to ui/icon.png (512 px) and
ui/icon.ico (256 to 16 px, PNG-compressed entries).

    python tools/tools_icon.py [artwork.jpg|png]

A new artwork is first saved as packaging/icon-source.jpg (1024 px), so the icon can be
made again from the repository alone.
"""

import pathlib
import struct
import sys

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = ROOT / "packaging" / "icon-source.jpg"
UI = ROOT / "src" / "sojhunter" / "ui"
PNG_SIZE = 512
ICO_SIZES = (256, 128, 64, 48, 32, 24, 16)
MARGIN = 1.015  # keep the whole gold ring: crop a hair outside the detected circle
SUPERSAMPLE = 4  # anti-aliased edge for the circular mask


def find_circle(img: np.ndarray) -> tuple[float, float, float]:
    """Centre and radius of the emblem: the biggest circle in the picture."""
    w = img.shape[1]
    grey = cv2.medianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 5)
    found = cv2.HoughCircles(
        grey,
        cv2.HOUGH_GRADIENT,
        dp=2,
        minDist=w,
        param1=120,
        param2=60,
        minRadius=w // 5,
        maxRadius=w // 2,
    )
    if found is None:
        sys.exit("no round emblem found in the artwork")
    x, y, r = max(found[0], key=lambda c: c[2])
    return float(x), float(y), float(r)


def cut_out(img: np.ndarray) -> np.ndarray:
    """The emblem as a square BGRA image, transparent outside its circle."""
    x, y, r = find_circle(img)
    r *= MARGIN
    side = round(2 * r)
    x0, y0 = round(x - r), round(y - r)
    crop = cv2.copyMakeBorder(
        img, side, side, side, side, cv2.BORDER_CONSTANT, value=(0, 0, 0)
    )[y0 + side : y0 + 2 * side, x0 + side : x0 + 2 * side]
    big = side * SUPERSAMPLE
    mask = np.zeros((big, big), np.uint8)
    cv2.circle(mask, (big // 2, big // 2), big // 2 - SUPERSAMPLE, 255, -1, cv2.LINE_AA)
    mask = cv2.resize(mask, (side, side), interpolation=cv2.INTER_AREA)
    return np.dstack([crop, mask])


def png(img: np.ndarray, size: int) -> bytes:
    small = cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", small)
    if not ok:
        sys.exit(f"could not encode the {size} px icon")
    return buf.tobytes()


def write_ico(path: pathlib.Path, img: np.ndarray) -> None:
    """A Windows .ico whose entries are PNGs (Windows Vista and later)."""
    images = [png(img, s) for s in ICO_SIZES]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in zip(ICO_SIZES, images, strict=True):
        dim = 0 if size == 256 else size  # 0 means 256 in an icon directory
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(out + b"".join(images))


def main() -> None:
    if len(sys.argv) > 1:
        art = cv2.imread(sys.argv[1])
        if art is None:
            sys.exit(f"can't read {sys.argv[1]}")
        art = cv2.resize(art, (1024, round(1024 * art.shape[0] / art.shape[1])))
        cv2.imwrite(str(SOURCE), art, [cv2.IMWRITE_JPEG_QUALITY, 92])
    art = cv2.imread(str(SOURCE))
    if art is None:
        sys.exit(f"can't read {SOURCE}")
    icon = cut_out(art)
    (UI / "icon.png").write_bytes(png(icon, PNG_SIZE))
    write_ico(UI / "icon.ico", icon)
    print("wrote ui/icon.png and ui/icon.ico")


if __name__ == "__main__":
    main()
