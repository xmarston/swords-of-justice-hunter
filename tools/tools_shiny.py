"""
Run the encounter judge over every battle in a recording, exactly as the live
hunter does (every frame, full resolution for sparkles).

    python tools_shiny.py recordings/<file>.mkv [--dump debug/shiny]

Pass 1 (960x540) finds the white flashes that start battles; pass 2 feeds each
battle to hunter.encounter.Encounter and prints its timings and verdict.
"""

import argparse
import pathlib
import statistics
import subprocess
import sys

import cv2
import numpy as np

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parents[1] / "src")
)  # run from a checkout

from sojhunter.hunt import encounter as enc
from sojhunter.hunt.profiles import Calibration
from sojhunter.vision import detectors as d
from sojhunter.vision import shiny


def frames(path, fps, w, h, start=None, dur=None):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "quiet"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += [
        "-vf",
        f"fps={fps},scale={w}:{h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "pipe:1",
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    size = w * h * 3
    i = 0
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            p.kill()
            return
        yield (start or 0) + i / fps, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
        i += 1


def find_battle_starts(path):
    """White flash right after a black screen (leaving camp), as the hunter sees it."""
    starts, prev_black_t = [], -99
    for t, img in frames(path, 60, 960, 540):
        if d.is_black(img):
            prev_black_t = t
        elif (
            d.is_white(img)
            and t - prev_black_t < 3.0
            and (not starts or t - starts[-1] > 10)
        ):
            starts.append(t)
    return starts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--dump", default="debug/shiny")
    args = ap.parse_args()
    dump = pathlib.Path(args.dump)
    dump.mkdir(parents=True, exist_ok=True)

    starts = find_battle_starts(args.video)
    print(f"{len(starts)} battle starts: {', '.join(f'{s:.2f}' for s in starts)}\n")
    allt = {}
    cal = Calibration(needed=len(starts))
    for n, t0 in enumerate(starts, 1):
        e = enc.Encounter(t0)
        for t, img in frames(args.video, 60, 1920, 1080, start=t0, dur=enc.TIMEOUT + 1):
            small = cv2.resize(img, (960, 540), interpolation=cv2.INTER_AREA)
            if e.feed(t, small, full_bgr=img):
                break
        r = e.result()
        print(f"#{n} at {t0:7.2f}s  {r.summary()}")
        for k, v in r.timings.items():
            allt.setdefault(k, []).append(v)
        if r.flee:
            problem = cal.add(r.timings)
            if problem:
                print("   calibration:", problem)
        if r.best_sparkle_t is not None:
            for t, img in frames(
                args.video, 60, 1920, 1080, start=r.best_sparkle_t, dur=0.02
            ):
                s = shiny.sparkles(img)
                out = img.copy()
                colors = {
                    "balls": (0, 255, 0),
                    "stars": (255, 0, 0),
                    "squares": (255, 0, 255),
                    "lines": (0, 255, 255),
                }
                for k, c in colors.items():
                    for x, y, w, h in getattr(s, k):
                        cv2.rectangle(out, (x, y), (x + w, y + h), c, 3)
                cv2.imwrite(
                    str(dump / f"enc{n:02d}_{t:07.2f}s_{s.alpha:.1f}.jpg"),
                    cv2.resize(out, (960, 540)),
                )
                break
    if allt:
        print("\ninterval      mean    min    max")
        for k, v in allt.items():
            print(f"{k:12s} {statistics.mean(v):5.2f}  {min(v):5.2f}  {max(v):5.2f}")
    if cal.samples:
        print("\nprofile timings a calibration on these would store:", cal.baseline())


if __name__ == "__main__":
    main()
