# Snowrunner Minimap Companion

> **Work in progress.** This project is under active development: expect rough edges, missing features and
> changes between versions. It is an independent fan project, not affiliated with Saber Interactive or Focus
> Entertainment.

A live GPS map for SnowRunner in your browser or on your phone. A small local program (the "bridge") reads your
truck's position **read-only** from the running game, draws the map from your own installed game files and serves
it on your PC (and, if you allow it, to phones on your home Wi-Fi). Nothing is written to the game, its files or
its memory.

What it shows:
- your truck, trailers and cargo drawn with the game's own map models, moving and turning as you drive
- the game's fog of war, discovered markers, other vehicles and players in co-op
- tasks, contracts and contests with their texts, progress and rewards; "Start" one to get guidance to it
- your own waypoint route (kept on the device), and optionally the route placed on the in-game map

## Install
Download the build for your system from the latest [release](../../releases), unpack it anywhere and start it.
The map opens in your browser. The launcher normally uses http://127.0.0.1:8765/ and picks a free port if
that port is busy. The console shows the address. Close the console or press Ctrl+C to stop the app.
Then start SnowRunner and drive: the map follows your truck. The first time you open a map, the app needs a
little while to prepare it from your game files. Each player in a co-op session runs their own copy.

**Windows:** unzip `SnowrunnerMinimapCompanion-windows.zip` and run `SnowrunnerMinimapCompanion.exe`.
SmartScreen may warn about an unknown app, because the build isn't signed.

**Linux (Steam with Proton):** unpack `SnowrunnerMinimapCompanion-linux.tar.gz` and run
`./SnowrunnerMinimapCompanion`. Reading the game's position needs permission to read another of your own
processes; if the app reports "Telemetry unavailable" (`process_read_denied`), allow it until the next reboot
with `sudo sysctl kernel.yama.ptrace_scope=0`.

**macOS:** not supported yet. The Mac version of the game is a different (native Apple Silicon) build, and
macOS doesn't allow reading another app's memory.

**Phones:** start `Start with phone access.bat` (Windows) or `./start-with-phone-access.sh` (Linux) instead,
click **Pair phone** on the PC page and scan the QR code with a phone on the same Wi-Fi (plain HTTP: trusted home
networks only). Your firewall may ask whether to allow network access for that.

Tested so far with the Steam version (build 26218478) on Linux; the Windows build is new and not yet tested with
the game.

## Updates
The repository and downloads are private. Sign in to GitHub with an account that has access to this repository.
For update checks, install [GitHub CLI](https://cli.github.com/) and run `gh auth login` on the PC running
the bridge. The companion checks for a new release on startup and prints the download link in its console.

Pass `--auto-update` when starting the companion to download, verify and launch a newer build automatically.
For example, run `./SnowrunnerMinimapCompanion --auto-update` on Linux or
`.\SnowrunnerMinimapCompanion.exe --auto-update` in Windows PowerShell. Keep using that command on future
starts. The updater installs into TrailNav's data folder and preserves the previous install and its settings.
Pass `--no-update-check` to skip the check.

For maintainers, push a new version tag such as `v0.1.5` after pushing source changes or replacing
`satellite-pack.zip` on the `satellite-pack` release. GitHub Actions publishes the update after both platform
builds pass their smoke checks. The initial pack contains The Lowland and Yellowrock National Forest in Maine.
The companion generates relief maps for other areas.

## Run (development)
```bash
cd bridge
uv venv .venv && uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m trailnav diagnose --raw            # read-only probe, prints JSON lines
.venv/bin/python -m trailnav serve --provider game      # http://127.0.0.1:8765/
.venv/bin/python -m trailnav serve --provider game --lan  # opt-in phone access (plain HTTP, trusted Wi-Fi only)
.venv/bin/python -m trailnav serve --provider game --lan --satellite ~/my-map-pack   # another satellite map pack
.venv/bin/python -m trailnav serve --provider mock      # demo feed, always labelled MOCK
.venv/bin/python -m pytest -q
```
With `--lan`, open the desktop page, press 📱 and scan the QR code with the phone. The pairing code is
single-use, expires after 10 minutes and is exchanged for an HttpOnly session cookie.

## Satellite maps
Satellite-style maps come from a **map pack** in `satellite/` that is bundled with the app; where a level has
no pack image, the app draws its own relief map from your game files. The pack is meant to be swapped: put the
images in `satellite/` and describe them (license, attribution, file per level) in `satellite/maps.json`. See
`satellite/README.md` for the format. The pack's credit line is shown on the map. `serve --satellite DIR` (or
`TRAILNAV_SATELLITE=DIR`) uses another pack folder instead.
- Placement: each image is a square covering the terrain (or has explicit bounds in `maps.json`) and is checked
  once against the level's own terrain colour texture: `verified` when it matches, `registered` when it is
  slightly off (the measured placement is used), `model-unverified` for low-contrast maps that can't be checked.
- Lower zoom levels are built once into the app cache.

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
