"""
Send a few presses and save what the screen shows afterwards.

    python pad.py HOME DOWN RIGHT*3 A wait=2
    python pad.py            (just a screenshot)

Each token: a button (A B X Y L R ZL ZR PLUS MINUS HOME CAPTURE), a d-pad
direction (UP DOWN LEFT RIGHT), optionally "*N" to repeat; "wait=S" pauses.
Uses the app's port and capture card (data/settings.json). The frame is saved to debug/pad.jpg.
"""

import pathlib
import sys
import time

import cv2

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parents[1] / "src")
)  # run from a checkout

from sojhunter import settings
from sojhunter.device import controller as c
from sojhunter.paths import HOME
from sojhunter.vision.capture import Capture

OUT = HOME / "debug" / "pad.jpg"


def main(tokens):
    cfg = settings.load()
    with Capture(cfg["capture"]) as cap:
        if tokens:
            with c.Controller(cfg["port"]) as pad:
                for tok in tokens:
                    if tok.startswith("wait="):
                        pad.wait()
                        time.sleep(float(tok[5:]))
                        continue
                    name, _, n = tok.upper().partition("*")
                    for _ in range(int(n or 1)):
                        if name in c.DPAD_NAMES:
                            pad.dpad(c.DPAD_NAMES[name], 80, 150)
                        else:
                            pad.press(c.BUTTON_NAMES[name], 80, 150)
                pad.wait()
            time.sleep(1.0)
        _, _, img = cap.frame(cap.latest_jpeg()[0])
        OUT.parent.mkdir(exist_ok=True)
        cv2.imwrite(str(OUT), cv2.resize(img, (960, 540)))
    print("saved", OUT)


if __name__ == "__main__":
    main(sys.argv[1:])
