"""
First real input test: open the X menu and close it again, checking each step
on the capture card. Run it standing in the overworld. Uses the app's port and
capture card (data/settings.json).

    python test_buttons.py
"""

import pathlib
import sys
import time

import cv2
import numpy as np

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parents[1] / "src")
)  # run from a checkout

from sojhunter import settings
from sojhunter.device import controller as c
from sojhunter.paths import HOME
from sojhunter.vision.capture import Capture

OUT = HOME / "debug"


def red_fraction(img) -> float:
    b, g, r = img[..., 0].astype(int), img[..., 1].astype(int), img[..., 2].astype(int)
    return float(np.mean((r > 150) & (g < 90) & (b < 110)))


def snap(cap, label, shots):
    _, _, img = cap.frame(cap.latest_jpeg()[0])
    shots.append((label, img))
    return red_fraction(img)


def main():
    OUT.mkdir(exist_ok=True)
    shots = []
    cfg = settings.load()
    with Capture(cfg["capture"]) as cap:
        before = snap(cap, "antes", shots)
        print(f"red before: {before:.2f}")
        t = time.monotonic()
        with c.Controller(cfg["port"]) as pad:
            print(
                f"controller ready in {time.monotonic() - t:.2f}s: {pad.info['board']} "
                f"mode 0x{pad.info['controller_mode']:04x}"
            )
            time.sleep(1.0)
            pad.press(c.X, 100, 100)
            pad.wait()
            time.sleep(1.5)
            menu = snap(cap, "tras X", shots)
            print(f"red after X: {menu:.2f}")
            pad.press(c.B, 100, 100)
            pad.wait()
            time.sleep(1.5)
            after = snap(cap, "tras B", shots)
            print(f"red after B: {after:.2f}")
            for _ts, text in pad.dev.events:
                print("  device:", text)
    strip = np.hstack([cv2.resize(img, (640, 360)) for _, img in shots])
    for i, (label, _) in enumerate(shots):
        cv2.putText(
            strip,
            label,
            (10 + 640 * i, 30),
            cv2.FONT_HERSHEY_SIMPLEX,
            1,
            (0, 255, 255),
            2,
        )
    cv2.imwrite(str(OUT / "test_buttons.jpg"), strip)
    ok = before < 0.2 and menu > 0.4 and after < 0.2
    print(
        "RESULT:",
        "OK - X opened the menu and B closed it"
        if ok
        else "CHECK debug/test_buttons.jpg",
    )


if __name__ == "__main__":
    main()
