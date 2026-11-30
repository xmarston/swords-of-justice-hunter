# Swords of Justice Hunter

[Español](README.es.md)

Automatic shiny hunting for static Pokémon in **Pokémon Sword and Shield**, with the camp
reset: the hunter opens camp, leaves it, and the Pokémon in front of you is encountered
again. A capture card lets it watch every frame of the battle intro; an ESP32 running
[Pokémon Automation](https://github.com/PokemonAutomation/Arduino-Source)'s firmware is the
controller. Every normal encounter it runs away from; anything that could be a shiny stops
the hunt and leaves the console untouched for you.

Made for Cobalion, Terrakion and Virizion (the Swords of Justice), and it works for any
static Pokémon that comes back after the camp trick.

## How it decides

Two independent checks, either one stops the hunt:

- **Sparkles.** Pokémon Automation's shiny sparkle detector, run on every 1080p frame of the
  wild Pokémon's intro.
- **Timing.** A shiny's sparkle animation delays the next dialog by about 2 seconds. Each
  hunt learns how long its dialogs normally take (calibration) and stops on anything that
  does not match, so even a shiny whose sparkles are hard to see is caught.

It only runs away when an encounter looked completely normal. When it stops, it holds the
Capture button so the Switch saves the last 30 seconds, saves its own clip, beeps and can
post to Discord.

## What you need

- A Nintendo Switch (Switch 2 works) with Pokémon Sword or Shield.
- A capture card that gives **1080p at 60 fps** to the PC.
- An **ESP32 or ESP32-S3** with Pokémon Automation's firmware, set up once with
  SerialPrograms as a controller for your Switch and plugged into the PC over USB.
- Windows 10 or 11.
- In the game: stand in front of the Pokémon so that leaving camp starts the battle. Any
  team and any game language work; the lead Pokémon and the language only change the
  timings, which the calibration measures.

## Install

1. Download `SwordsOfJusticeHunter-<version>-win64.zip` from
   [Releases](https://github.com/xmarston/swords-of-justice-hunter/releases).
2. Unzip it anywhere. Nothing else to install: Python and ffmpeg are inside.
3. Close **SerialPrograms** and **OBS** (or anything else using the controller or the
   capture card).
4. Double-click **`Swords of Justice Hunter.exe`**. Use
   **`Swords of Justice Hunter (log).cmd`** instead to also watch the log.

Everything the app saves (settings, hunts, logs, clips) goes in the `data` folder next to the
.exe, so you can move the folder or keep it on a USB stick.

## First run

A setup page checks four things before you start:

1. SerialPrograms and OBS are closed.
2. The controller: pick the ESP32's port and press **Test**.
3. The capture card: pick it and check the preview.
4. Where **Camp** is in your X menu (two rows of five icons; by default it is the last one, 10).

Then create your first **hunt**: the Pokémon you are after and a name, for example
"Terrakion – Tornadus" if Tornadus leads your team.

## Hunting

- **Start hunt** begins from the map, the X menu or the camp. The first 5 encounters of a new
  hunt **calibrate** it: they must all look normal and agree with each other.
- **Stop** never presses anything else on the Switch.
- When it stops on something odd, look at the screen. If it is a shiny, catch it. If it is
  not, **Not shiny, carry on** runs away and starts again. If you changed your lead Pokémon,
  **Recalibrate** measures the dialogs again.
- The **manual controller** sends single presses while the hunt is stopped, plus "Run from
  battle" and "Close menus".
- **Shiny odds** shows the chance of having seen it by now, with and without the Shiny Charm.
- **Discord**: paste a webhook URL to get a message when the hunt stops on a possible shiny
  (with a screenshot and the clip). **Choose alerts…** shows every message as it arrives and
  turns on or off the rest: problems (an error stop, or the console falling asleep while a
  shiny waits), near misses with their clip, and a summary every 1, 3 or 6 hours.
- **View from your phone** serves the page on your local network.
- **Catch…** (on a possible shiny or odd encounter) opens the Poké Balls with X, lets you
  pick the Master Ball with ◀ ▶ while watching the live picture, and throws it with A once
  you confirm. It reads the screen before every press and refuses one that would land on the
  battle menu. Picking the ball is by hand for now.
- **New versions**: the app asks GitHub for the latest release at start, once a day and when
  you open it again while it runs, and shows a strip when there is a newer one. Settings >
  **Look for new versions** turns it off.
- **Update and restart** in that strip downloads the release, checks it against the SHA-256
  digest GitHub publishes, swaps the app's files and starts it again. `data` (settings,
  hunts, clips) is never touched, and the old version waits in `data\update\previous`. It
  is off while hunting or with a stop to check, and if a file can't be replaced the old
  version comes back as it was.

One hunt is the Pokémon you are after with one particular lead Pokémon. Keep a hunt per
combination and switch between them from the card at the top.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| "Can't open COMx" | SerialPrograms (or another program) has the port. Close it. |
| The ESP32 answers but the Switch does not see it | 1. **Unplug the ESP32's USB cable and plug it back in**, wait 5 s and press **Check** (that is almost always enough). 2. Make sure the Switch is awake and in the game: if the capture card shows "No Signal", it is asleep. 3. On the Switch, System Settings → Controllers and Accessories (Controllers and Sensors on a Switch 1) → "Pro Controller Wired Communication": on. 4. Close SerialPrograms. The app shows these steps under the controller status. |
| "The capture card is busy" | Close OBS or anything else showing the card, then **Retry**. |
| It stops with a dialog length off by a few tenths | You changed the lead Pokémon: **Recalibrate**. |
| It stops at once: "a battle is on screen that I didn't see start" | A battle was already on screen. Finish or run from it, then start. |

Logs are in `data/logs`, one file per day.

## From source

You need [uv](https://docs.astral.sh/uv/) and ffmpeg on PATH.

```powershell
uv sync
uv run python -m sojhunter
```

Before sending a change, run the same checks as CI. `uv run pre-commit install` runs the
lint, format and type checks on every commit:

```powershell
uv run ruff format .     # formatting (Black style, 88 columns)
uv run ruff check .      # lint
uv run mypy              # strict type checking
uv run pytest            # tests; no controller or capture card needed
```

Build the portable folder and zip (`dist/`) with a GPL build of ffmpeg (clips use libx264):

```powershell
.\packaging\build.ps1 -FFmpeg "C:\path\to\ffmpeg.exe"
```

Pushing a `v*` tag that matches `src/sojhunter/__init__.py` builds the zip on GitHub
Actions and publishes a release. `tools/` holds the scripts used to measure and tune the
detectors on recordings.

## Credits and license

MIT License, see [LICENSE](LICENSE). The sparkle detector and the controller protocol are
ports of [Pokémon Automation](https://github.com/PokemonAutomation/Arduino-Source)'s
SerialPrograms (MIT), whose ESP32 firmware this app relies on. Third-party notices, including
the bundled ffmpeg, are in [NOTICE.md](NOTICE.md).

Pokémon is a trademark of Nintendo, Creatures Inc. and GAME FREAK inc. This project is not
affiliated with or endorsed by them. The app icon is fan art of Cobalion, Terrakion and
Virizion made for this project.
