"""
Cobalion camp shiny hunt.

    python hunt.py                 # until a shiny, an error, Esc in the window, or Ctrl+C
    python hunt.py --max 3         # stop after 3 encounters (for testing)
    python hunt.py --no-window     # no live window

Start it standing on the spot where Cobalion runs into you, in the overworld.
Close SerialPrograms and OBS first (they hold COM5 and the capture card).

The live window shows the game plus what the hunter thinks is going on; press
Esc or q in it (or close it) to stop. Stopping never presses anything else.
"""

import argparse
import datetime as dt
import logging
import signal
import threading
import time
import winsound

import cv2
import numpy as np

from hunter.runner import LOGS, Hunter

PHASES_ES = {
    "start": "comprobando pantalla", "open_menu": "abriendo menú X", "xmenu": "cursor a Campamento",
    "entering": "entrando al campamento", "camp": "en el campamento", "camp_menu_open": "abriendo menú del campamento",
    "camp_menu": "cursor a Salir", "leaving": "saliendo (sin tocar nada)", "encounter": "analizando encuentro",
    "flee": "cursor a HUIR", "fleeing": "huyendo", "stopped": "PARADO",
}
WIN = "Cobalion hunter  (Esc o q para parar)"


def overlay(img, info):
    h, w = img.shape[:2]
    bar = np.zeros((86, w, 3), np.uint8)
    lines = [
        f"Encuentros: {info.get('encounters', 0)}   Esta sesion: {info.get('session', 0)}   "
        f"Fase: {PHASES_ES.get(info.get('phase'), info.get('phase'))}   Pantalla: {info.get('state')}",
        info.get("last", ""),
    ]
    for i, text in enumerate(lines):
        cv2.putText(bar, text, (10, 30 + 36 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 1, cv2.LINE_AA)
    out = np.vstack([img, bar])
    if info.get("stopped"):
        colour = (0, 215, 255) if info["stopped"] in ("shiny", "check") else (0, 0, 255)
        cv2.rectangle(out, (0, 0), (w - 1, h - 1), colour, 8)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--max", type=int, default=None, help="stop after this many encounters")
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("-v", action="store_true", help="debug log (every press)")
    args = ap.parse_args()

    LOGS.mkdir(exist_ok=True)
    logfile = LOGS / f"hunt-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
    logging.basicConfig(
        level=logging.DEBUG if args.v else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(logfile, encoding="utf-8"), logging.StreamHandler()],
    )
    logging.getLogger("pabotbase").setLevel(logging.WARNING)
    print(f"Log: {logfile}")

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *a: stop.set())
    info = {"session": 0, "last": ""}
    last_phase = [None]

    def on_event(kind, data):
        if kind == "status":
            info.update(data)
            if data["phase"] != last_phase[0]:
                last_phase[0] = data["phase"]
                logging.getLogger("hunter").debug("phase -> %s (screen %s)", data["phase"], data["state"])
        elif kind == "encounter":
            r = data["result"]
            info["session"] += 1
            info["last"] = (f"#{data['n']}: {'normal -> huir' if r.flee else 'RARO'}  "
                            f"chispas {r.max_sparkle:.1f}  hueco {r.timings.get('gap', 0):.2f}s")
        elif kind == "stop":
            info["stopped"] = data["kind"]
            info["last"] = f"PARADO: {data['reason']}"
            print(f"\n=== PARADO ({data['kind']}) ===\n{data['reason']}")
            if data["clip"]:
                print(f"Vídeo de los últimos segundos: {data['clip']}")
            if data["kind"] in ("shiny", "check"):
                threading.Thread(target=lambda: [winsound.Beep(f, 300) for f in (1200, 900) * 5],
                                 daemon=True).start()

    hunter = Hunter(args.port, on_event, max_encounters=args.max)
    errors = []

    def run():
        try:
            hunter.run(stop)
        except Exception as e:  # noqa: BLE001
            logging.getLogger("hunter").exception("hunt crashed")
            errors.append(e)
            info["stopped"] = "error"
            info["last"] = f"ERROR: {e}"

    th = threading.Thread(target=run, daemon=True)
    th.start()

    if args.no_window:
        while th.is_alive():
            th.join(0.5)
    else:
        cv2.namedWindow(WIN, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(WIN, 960, 626)
        frame = np.zeros((540, 960, 3), np.uint8)
        while True:
            jpg = hunter.latest_jpg
            if jpg is not None:
                img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
                if img is not None:
                    frame = img
            cv2.imshow(WIN, overlay(frame, info))
            k = cv2.waitKey(33) & 0xFF
            closed = cv2.getWindowProperty(WIN, cv2.WND_PROP_VISIBLE) < 1
            if k in (27, ord("q")) or closed:
                stop.set()
            if not th.is_alive():
                # Keep the last picture up so the result can be read; any key closes it.
                cv2.imshow(WIN, overlay(frame, info))
                if closed or k in (27, ord("q")) or cv2.waitKey(0) >= 0:
                    break
        th.join(10)
        cv2.destroyAllWindows()
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
