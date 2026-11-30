"""
Run the screen-state classifier over a recording and print a compact timeline.

    python tools_timeline.py recordings/<file>.mkv [--fps 10] [--dump debug/timeline]
"""

import argparse
import pathlib
import subprocess
import sys

import cv2
import numpy as np

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parents[1] / "src")
)  # run from a checkout

from sojhunter.vision.detectors import classify

W, H = 960, 540


def frames(path, fps):
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vf",
        f"fps={fps},scale={W}:{H}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "pipe:1",
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    size = W * H * 3
    i = 0
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            return
        yield i / fps, np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        i += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=10)
    ap.add_argument(
        "--dump", default="", help="folder to save the first frame of each segment"
    )
    args = ap.parse_args()
    dump = pathlib.Path(args.dump) if args.dump else None
    if dump:
        dump.mkdir(parents=True, exist_ok=True)

    segs = []  # [state, start, end]
    for t, img in frames(args.video, args.fps):
        s = str(classify(img))
        if segs and segs[-1][0] == s:
            segs[-1][2] = t
        else:
            segs.append([s, t, t])
            if dump:
                cv2.imwrite(str(dump / f"{t:07.2f}_{s.replace(':', '-')}.jpg"), img)
    for s, a, b in segs:
        print(
            f"{int(a // 60)}:{a % 60:05.2f} - {int(b // 60)}:{b % 60:05.2f}  ({b - a + 1 / args.fps:4.1f}s)  {s}"
        )


if __name__ == "__main__":
    main()
