# Snowrunner Minimap Companion

> **Work in progress.** This project is under active development: expect rough edges, missing features and
> changes between versions. It is an independent fan project, not affiliated with Saber Interactive or Focus
> Entertainment.

A live GPS map for SnowRunner in your browser or on your phone. A small local program (the "bridge") reads your
truck's position **read-only** from the running game, draws the map from your own installed game files and serves
it on your PC (and, if you allow it, to phones on your home Wi-Fi). Nothing is written to the game, its files or
its memory.

<p align="center">
  <img src="docs/screenshots/desktop.jpg" alt="The map in a desktop browser: Black River, live, with the truck at the garage" width="62%">
  <img src="docs/screenshots/phone.jpg" alt="The same map on a phone" width="22%">
</p>

What it shows:
- your truck, trailers and cargo drawn with the game's own map models, moving and turning as you drive
- the game's fog of war, discovered markers, other vehicles and players in co-op
- tasks, contracts and contests with their texts, progress and rewards; "Start" one to get guidance to it
- your own waypoint route, pins and pings (kept on the device), and optionally the route placed on the in-game map

## Install
Download the build for your system from the latest [release](../../releases), unpack it anywhere and start it.
The map opens in your browser. The launcher normally uses http://127.0.0.1:8765/ and picks a free port if
that port is busy. The console shows the address. Close the console or press Ctrl+C to stop the app.
Then start SnowRunner and drive: the map follows your truck. The first time you open a map, the app needs a
little while to prepare it from your game files. Each player in a co-op session runs their own copy.

**Windows:** run `SnowrunnerMinimapCompanion-windows-setup.exe` from the latest release. It installs for your user
(no administrator rights), adds a Start menu entry and starts the app. Running a newer setup replaces the old
version completely and removes leftovers; your settings, pairing and downloaded maps are kept. Uninstall from
Windows Settings → Apps. SmartScreen may warn about an unknown app, because the installer isn't signed. If you prefer
no installer, `SnowrunnerMinimapCompanion-windows.zip` is a portable copy: unzip it anywhere and run
`SnowrunnerMinimapCompanion.exe`.

**Linux (Steam with Proton):** unpack `SnowrunnerMinimapCompanion-linux.tar.gz`, then run `./install.sh` inside the
folder. It installs for your user, adds an application-menu entry and the command `snowrunner-minimap-companion`,
and a newer version run the same way replaces the old one completely (`./install.sh --uninstall` removes it).
You can also run `./SnowrunnerMinimapCompanion` straight from the unpacked folder. Reading the game's position
needs permission to read another of your own processes; if the app reports "Telemetry unavailable"
(`process_read_denied`), allow it until the next reboot with `sudo sysctl kernel.yama.ptrace_scope=0`.

**macOS:** not supported yet. The Mac version of the game is a different (native Apple Silicon) build, and
macOS doesn't allow reading another app's memory.

**Phones:** click **Pair phone** on the PC page, switch **Phone access** on and scan the QR code with a phone on the same Wi-Fi
(plain HTTP: trusted home networks only). Switch it off again at any time; the setting is remembered. Your firewall may ask
whether to allow network access.

Tested so far with the Steam version (build 26218478) on Linux; the Windows build is new and not yet tested with
the game.

## Updates
On startup the downloaded app checks GitHub for a newer release (no account needed). When there is one, the map
shows **Update vX.Y.Z** next to the status, linking to the release page, and the console prints the same link.

**Coming from an older version (v0.1.8 or earlier)?** Those versions don't check for updates. Download the Windows
setup (or the Linux package and `./install.sh`) from the latest release and run it: the old installed version is
replaced and its leftovers are removed. If you originally unzipped the app into a folder of your own, you can delete
that old folder afterwards.

To get an email or notification for every release, use **Watch → Custom → Releases** on this repository's GitHub
page.

Pass `--auto-update` when starting the companion to download, verify and launch a newer build automatically.
For example, run `./SnowrunnerMinimapCompanion --auto-update` on Linux or
`.\SnowrunnerMinimapCompanion.exe --auto-update` in Windows PowerShell. Keep using that command on future
starts. The updater installs into TrailNav's data folder, keeps the previous version as a fallback, removes
older ones, and preserves your settings.
Pass `--no-update-check` to skip the check.

For maintainers, push a new version tag such as `v0.1.8` after pushing source changes. GitHub Actions publishes
the update after both platform builds pass their smoke checks. Satellite maps are published separately (see
`satellite/README.md`).

## Run (development)
```bash
cd bridge
uv venv .venv && uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m trailnav diagnose --raw            # read-only probe, prints JSON lines
.venv/bin/python -m trailnav serve --provider game      # http://127.0.0.1:8765/
.venv/bin/python -m trailnav serve --provider game --lan  # start with phone access already on (plain HTTP, trusted Wi-Fi only)
.venv/bin/python -m trailnav serve --provider game --lan --satellite ~/my-map-pack   # another satellite map pack
.venv/bin/python -m trailnav serve --provider mock      # demo feed, always labelled MOCK
.venv/bin/python -m pytest -q
```
Open the desktop page, press 📱 (Pair phone), switch phone access on and scan the QR code with the phone. The pairing code is
single-use, expires after 10 minutes and is exchanged for an HttpOnly session cookie.

## Satellite maps
Satellite maps are pre-tiled files, one per map (`<level id>.tmap`, full-resolution renders), published as assets of
the `satellite-maps` release. The packaged app downloads a map the first time you open it (no account needed) and shows the relief map drawn from
your game files until it arrives; after that the map opens instantly. On start, the app also compares your installed
levels with the release: if any satellite map is missing or outdated, a pop-up lists them with the download size, and
**Download assets and reload app** fetches them all (with a progress bar) and reloads the app. The `satellite` folder in the app's data folder
(`~/.local/share/trailnav/satellite`, or `%LOCALAPPDATA%\TrailNav\satellite`) is created by the first download. To
use maps offline, copy `.tmap` files into it or use `--satellite DIR`. See
`satellite/README.md` for the formats. After editing or re-rendering maps, `python packaging/maps.py` builds and
publishes the changed ones; apps pick up new versions on their next start.

## Look and feel
The phone UI follows SnowRunner's own menus: condensed uppercase type, grungy translucent panels, yellow brush
highlights, and the game's map pictograms for markers.
- The art (panels, brushes, marker icons) is decoded at runtime from your own install's `gfx.pak`
  (`bridge/trailnav/ui_assets.py`, served at `/ui/<name>.png`); nothing from the game is stored in this repo.
  If a game update changes an atlas, that asset is skipped and the client falls back to its own drawings.
- Font: Barlow Condensed (SIL OFL 1.1, `client/fonts/OFL.txt`), a free stand-in for the game's TT Lakes Compressed.
- Live maps show the game's fog of war (explored ground clear, a dim ring around it, everything else black,
  soft edges, cleared around the truck at once) and only markers you
  have discovered; tasks/contests/upgrades also use your save's progress when playing your own session.

## Layout
- `bridge/trailnav/telemetry/` — provider contract, game adapter (`game.py`, `pe.py`, `procmem.py`), mock/replay
- `bridge/trailnav/maps/` — install discovery, level raster + tile pyramid extraction into the app cache
- `bridge/trailnav/api/` — FastAPI server, WebSocket stream, pairing
- `bridge/trailnav/navigation/` — companion waypoints (straight-line guidance only)
- `client/` — dependency-free Canvas web client (phone + desktop), no build step
- `docs/` — research, calibration, live test results, compatibility

Caches live in `~/.local/share/trailnav/` (Linux) or `%LOCALAPPDATA%\TrailNav` (Windows).

## PC minimap overlay
`scripts/overlay.sh` opens a small always-on-top, click-through window showing the same live map
(tray icon: show/hide, edit mode to move/resize, size, corner, opacity). Works over Borderless/Windowed
games. On KDE Wayland a normal keep-above window stays behind a fullscreen game, so in click-through mode
the overlay is an XWayland override-redirect window (tray toggle: "Draw over fullscreen games").
The phone works without it, and the phone's 🖥 panel can show/hide the PC minimap and change its
orientation, zoom and size (the overlay follows the bridge's shared display settings).

## Waypoints on the phone
On the phone, ⚑ toggles waypoint mode. The phone keeps its own route, which works like the in-game one: tap the
map to add a waypoint at the end of the chain, tap a waypoint to remove it (the chain closes the gap). Only the
next waypoint counts: it disappears when the truck drives within 15 m of it (it has to be "armed" first, i.e. the
truck has been outside that radius once). Guidance follows the phone route (or the in-game route when the phone has none and that layer is on).
- **Private** waypoints are stored only in this browser, per map. **Public** (sharing with other players) is
  planned, not built.
- **⤓ Fetch** replaces the phone's waypoints with the route on the in-game map, after an "Overwrite route?"
  pop-up. It is one way: the phone never writes to the game.
- Phone waypoints are always blue. The in-game route can be shown for comparison (grey, dashed; layer
  "In-game route", off by default).
Test: `node client/tests/route.test.js`.

## Co-op check
Playing together: while both are on the same map, **each first adds two points on the in-game map**, then runs **`Co-op check.bat`** (Windows) or `./coop-check.sh`
(Linux; from source: `python -m trailnav coop-check`) and compares the two reports (also saved as `coop-check.txt`
in the app's data folder). It shows the trucks, trailers and cargo it recognises, your route points, short
fingerprints of the session, and the map positions the game holds (to see whether it shares route points between
players); nothing is sent anywhere. `python -m trailnav coop-compare A.txt B.txt` compares two reports.

## Map controls
- **Auto zoom** (next to + / −): on, the zoom follows your speed; off, your zoom stays and the map still follows
  the truck. A pan or pinch pauses following until you drive on.
- **Show trail** (in the Route panel): the line behind your truck, the last 5 km driven.
- **Pins and pings:** press and hold the map, then **Pin location** (stays until you press and hold it and choose
  **Unpin**) or **Ping location** (flashes for 30 seconds). Both are on this device only for now.
