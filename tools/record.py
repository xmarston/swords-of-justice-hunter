"""
Record the capture card (video + audio) to recordings/<timestamp>.mkv while
showing a live preview, so you can play while it records.

The card's H.264 mode produces broken files, so we read its MJPEG mode and
encode to H.264 (veryfast, CRF 18). A second, small MJPEG copy of the video is
used for the preview:
  * a window on this PC (disable with --no-window)
  * a web page on the LAN: http://<this-pc-ip>:8080/  (phone, tablet, other PC)

Stop with Ctrl+C, the window's "q"/Esc key, --seconds, or by creating
recordings/STOP.

    python tools/record.py --video "<capture card>" [--audio "<its audio input>"] --name manual

ffmpeg -list_devices true -f dshow -i dummy   lists the DirectShow device names.
"""

import argparse
import datetime as dt
import pathlib
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

OUT_DIR = pathlib.Path.cwd() / "recordings"

PAGE = b"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Vista previa</title>
<style>html,body{margin:0;height:100%;background:#111}img{display:block;width:100%;height:100%;object-fit:contain}</style>
</head><body><img id="v" alt="">
<script>
const v=document.getElementById('v');let on=false,t=null;
function start(){clearTimeout(t);on=true;v.src='/stream.mjpg?t='+Date.now();}
function stop(){clearTimeout(t);on=false;v.removeAttribute('src');}
v.addEventListener('error',()=>{if(on){clearTimeout(t);t=setTimeout(start,1500);}});
document.addEventListener('visibilitychange',()=>document.hidden?stop():start());
window.addEventListener('pagehide',stop);
window.addEventListener('pageshow',()=>{if(!document.hidden)start();});
</script></body></html>"""


class LatestFrame:
    """Holds the newest preview JPEG and wakes up whoever is waiting for it."""

    def __init__(self):
        self.cond = threading.Condition()
        self.jpg = None
        self.n = 0

    def put(self, jpg):
        with self.cond:
            self.jpg = jpg
            self.n += 1
            self.cond.notify_all()

    def wait(self, last, timeout=2.0):
        with self.cond:
            self.cond.wait_for(lambda: self.n != last, timeout=timeout)
            return self.n, self.jpg


def read_jpegs(stream, latest: LatestFrame):
    """Split ffmpeg's image2pipe output (back-to-back JPEGs) into frames."""
    buf = bytearray()
    while True:
        chunk = stream.read(65536)
        if not chunk:
            return
        buf += chunk
        while True:
            start = buf.find(b"\xff\xd8")
            if start < 0:
                buf.clear()
                break
            end = buf.find(b"\xff\xd9", start + 2)
            if end < 0:
                if start:
                    del buf[:start]
                break
            latest.put(bytes(buf[start : end + 2]))
            del buf[: end + 2]


def serve_preview(latest: LatestFrame, port: int):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/stream.mjpg"):
                self.send_response(200)
                self.send_header(
                    "Content-Type", "multipart/x-mixed-replace; boundary=frame"
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = -1
                try:
                    while True:
                        last, jpg = latest.wait(last)
                        if jpg is None:
                            continue
                        self.wfile.write(
                            b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            + str(len(jpg)).encode()
                            + b"\r\n\r\n"
                            + jpg
                            + b"\r\n"
                        )
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(PAGE)

    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104 - the preview is meant for a phone on the LAN
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # picks the LAN route; nothing is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--video", required=True, help="DirectShow video device (the capture card)"
    )
    ap.add_argument("--audio", default="", help="DirectShow audio device (optional)")
    ap.add_argument("--seconds", type=float, default=0, help="0 = until stopped")
    ap.add_argument("--name", default="", help="optional suffix for the file name")
    ap.add_argument("--port", type=int, default=8080, help="web preview port (0 = off)")
    ap.add_argument(
        "--no-window",
        action="store_true",
        help="don't open a preview window on this PC",
    )
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = OUT_DIR / (f"{stamp}-{args.name}.mkv" if args.name else f"{stamp}.mkv")

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "dshow",
        "-rtbufsize",
        "512M",
        "-vcodec",
        "mjpeg",
        "-video_size",
        "1920x1080",
        "-framerate",
        "60",
    ]
    if args.seconds > 0:
        cmd += ["-t", str(args.seconds)]  # input option, so it ends both outputs
    cmd += [
        "-i",
        f"video={args.video}" + (f":audio={args.audio}" if args.audio else ""),
    ]
    # Output 1: the recording.
    cmd += ["-map", "0:v"] + (["-map", "0:a"] if args.audio else [])
    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
    ]
    cmd += (["-c:a", "aac", "-b:a", "160k"] if args.audio else []) + [str(out)]
    # Output 2: small JPEG stream for the preview.
    cmd += [
        "-map",
        "0:v",
        "-vf",
        "scale=960:540,fps=30",
        "-c:v",
        "mjpeg",
        "-q:v",
        "5",
        "-f",
        "image2pipe",
        "pipe:1",
    ]

    stop_file = OUT_DIR / "STOP"
    stop_file.unlink(missing_ok=True)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    latest = LatestFrame()
    threading.Thread(target=read_jpegs, args=(proc.stdout, latest), daemon=True).start()

    print(f"Grabando en {out}")
    if args.port:
        serve_preview(latest, args.port)
        print(f"Vista previa en el navegador:  http://{lan_ip()}:{args.port}/")
    print(
        "Para parar: Ctrl+C"
        + ("" if args.no_window else ", o 'q'/Esc en la ventana")
        + ".",
        flush=True,
    )

    stopping = threading.Event()

    def finish():
        if stopping.is_set():
            return
        stopping.set()
        try:  # 'q' lets ffmpeg finalize the file.
            proc.stdin.write(b"q")
            proc.stdin.flush()
        except (OSError, ValueError):  # stdin already closed
            proc.send_signal(
                signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT
            )
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()

    t0 = time.time()
    window = None
    if not args.no_window:
        window = "Captura (q o Esc para parar)"
        cv2.namedWindow(window, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(window, 960, 540)

    try:
        last = -1
        while proc.poll() is None:
            if stop_file.exists():
                stop_file.unlink(missing_ok=True)
                break
            if window:
                last, jpg = latest.wait(last, timeout=0.2)
                if jpg is not None:
                    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                    if img is not None:
                        cv2.imshow(window, img)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                    break  # window closed with the X
            else:
                time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        finish()
        if window:
            cv2.destroyAllWindows()

    size = out.stat().st_size / 1e6 if out.exists() else 0
    print(f"Hecho: {time.time() - t0:.0f} s, {size:.1f} MB -> {out}")
    sys.exit(proc.returncode or 0)


if __name__ == "__main__":
    main()
