"""
Read-only check of the ESP32 controller: identify it and poll its status.
Sends no button presses and does not change the controller mode or pairing.

    python probe_device.py [--port COMx] [--seconds 10]     (default: the port in the settings)
"""

import argparse
import logging
import pathlib
import sys
import time

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parents[1] / "src")
)  # run from a checkout

from sojhunter import settings
from sojhunter.device.pabotbase import CONTROLLER_NAMES, PABotBase


def decode_status(st: int) -> str:
    return (
        f"0x{st:08x}  link={'yes' if st & 1 else 'no'}  "
        f"ready={'yes' if st & 2 else 'no'}  paired={'yes' if st & 4 else 'no'}"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=settings.load()["port"] or None)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if not args.port:
        ap.error("no controller port in the settings: pass --port COMx")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    with PABotBase(args.port) as dev:
        t0 = time.monotonic()
        info = dev.handshake()
        print(f"Handshake OK in {time.monotonic() - t0:.2f}s")
        proto = info["protocol"]
        print(f"  Board:            {info['board']} (id 0x{info['program_id']:02x})")
        print(f"  Firmware:         {info['firmware']}  name={info['name']!r}")
        print(f"  Protocol:         {proto}  (key {proto // 100}, minor {proto % 100})")
        print(f"  Queue size:       {info['queue_size']}")
        print(
            "  Controllers:      "
            + ", ".join(
                f"0x{c:04x} {CONTROLLER_NAMES.get(c, '?')}" for c in info["controllers"]
            )
        )
        mode = info["controller_mode"]
        print(f"  Current mode:     0x{mode:04x} {CONTROLLER_NAMES.get(mode, '?')}")

        print(f"Polling status every 1 s for {args.seconds:.0f} s...")
        end = time.monotonic() + args.seconds
        while time.monotonic() < end:
            t = time.monotonic()
            st = dev.status()
            print(
                f"  status {decode_status(st)}  ({(time.monotonic() - t) * 1000:.0f} ms)"
            )
            time.sleep(max(0, 1 - (time.monotonic() - t)))

        if dev.events:
            print("Device messages:")
            for ts, text in dev.events:
                print(f"  {time.strftime('%H:%M:%S', time.localtime(ts))}  {text}")


if __name__ == "__main__":
    main()
