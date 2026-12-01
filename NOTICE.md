# Third-party notices

Swords of Justice Hunter is released under the MIT License (see `LICENSE`). It includes or
ships with the following third-party work.

## Pokémon Automation

The shiny sparkle detector (`src/sojhunter/vision/shiny.py`) and the PABotBase serial protocol
client (`src/sojhunter/device/pabotbase.py`) are ports of code from Pokémon Automation's
SerialPrograms, <https://github.com/PokemonAutomation/Arduino-Source>. The ESP32 controller
firmware this app talks to is also theirs; set it up with SerialPrograms first.

```text
MIT License

Copyright (c) 2021 Alexander J. Yee

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## FFmpeg

The portable build ships an unmodified `ffmpeg.exe` in the `ffmpeg` folder, run as a separate
program to read the capture card and to write video clips. That build is licensed under the
GNU General Public License (it includes libx264); its license is `ffmpeg/LICENSE.txt` and where it
came from is in `ffmpeg/SOURCE.txt`. FFmpeg's source code: <https://ffmpeg.org/download.html#get-sources>.

## Python packages

The portable build bundles Python and these packages, each under its own license:
Flask, Werkzeug, Jinja2, MarkupSafe, ItsDangerous, Click and colorama (BSD-3-Clause), Blinker (MIT),
NumPy (BSD-3-Clause), pySerial (BSD-3-Clause) and OpenCV (`opencv-python`, Apache-2.0, whose wheel
carries its own LGPL build of FFmpeg's libraries; see its license files under `_internal/cv2`).
The app window uses pywebview (BSD-3-Clause) with the Microsoft WebView2 SDK libraries it ships
(BSD-3-Clause), pythonnet and clr-loader (MIT), cffi (MIT-0), pycparser (BSD-3-Clause), Bottle and
proxy_tools (MIT) and typing_extensions (PSF-2.0). The WebView2 runtime itself is part of Windows.

Pokémon and Pokémon Sword and Shield are trademarks of Nintendo, Creatures Inc. and GAME FREAK inc.
This project is not affiliated with or endorsed by them.
