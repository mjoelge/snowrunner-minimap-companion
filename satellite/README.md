# Satellite maps

The app uses satellite-style maps from `.tmap` files, one per level: `level_ru_05_01.tmap` and so on.

## Updating maps (`packaging/maps.py`)
Run from the repository on a PC with SnowRunner installed. The first run, pass your Blender map project once
(`--blender-project DIR`); the folders are remembered. Defaults: renders in `~/SnowRunner-Renders`, built maps in
`~/SnowRunner-MapTiles`.

| Step | Command |
|---|---|
| What changed? | `python packaging/maps.py status` |
| Re-render after editing a scene | `python packaging/maps.py render factory` |
| Build new or changed renders | `python packaging/maps.py build` |
| Look at the result | `python packaging/maps.py preview factory` |
| Publish what differs | `python packaging/maps.py publish` (asks first) |
| All in one | `python packaging/maps.py update factory --render` |

Maps are named by level id or part of the name. A map's picture comes from, first match wins:
1. `<renders>/edits/<name> (<level id>).png|tif|jpg`: an image you edited (export it at full size, 16384 px)
2. `<renders>/<name> (<level id>)/`: the render's tiles, once it has a `DONE` file
3. `<renders>/<name> (<level id>).jpg`

`render` uses your saved `.blend` scene, so manual scene edits are kept; `--rebuild-scene` regenerates it from the
game (the old one is saved as `.blend.before-rebuild`). The previous render is kept in `<renders>/previous/`. The
renderer waits while SnowRunner is running.

To preview a built map in the app: `python -m trailnav serve --satellite ~/SnowRunner-MapTiles`.

Each render must frame the level's terrain (its longer side) plus an 8 % margin, centred; the images are never
downscaled. The license and attribution in `satellite/maps.json` are stored inside each file and shown on the map.

## How apps get updates
Maps are assets of the `satellite-maps` release. The packaged app downloads a map when it is first opened, and on
a later start fetches it again if the published file has changed (compared by checksum). Only publish images you
are allowed to redistribute.

## Other sources
`--satellite DIR` also accepts plain images: this folder format:
## Layout of a plain image folder
```
satellite/
  maps.json            name, license, attribution, map title, region and image file (see maps.example.json)
  level_us_01_01.webp  one image per level, named in maps.json (or simply named <level id>.<ext>)
  ...
```
- Level ids are the game's level archive names, e.g. `level_us_01_01` (Black River) or `level_ru_05_01`
  (Factory Grounds).
- Give each map a human-readable `name` and `region` in `maps.json`. TrailNav displays both in the map
  header, for example `Factory Grounds · Don` or `The Lowland · Maine`. Image filenames remain internal
  pack references and do not determine the displayed map title.
- Formats: PNG, JPEG, WebP or TIFF (any size from 256 to 32768 px), or a tiled TIFF whose 256 px tiles are
  standalone WebP images (served at full resolution straight from the file).
- Placement: by default the image must be a square covering the whole terrain: as wide as the terrain's longer
  side and centred on it (shorter terrain padded). Each map is checked against the level's own terrain colour
  texture the first time it is used. It's marked `verified` when it matches, or `registered` when it's slightly
  off (the measured placement is used). Maps that are too low-contrast to check are used as placed
  (`model-unverified`). If an image is framed differently, give its exact raw-world bounds in metres in `maps.json`:
  `"bounds": {"xMin": -1024, "xMax": 1024, "zMin": -1024, "zMax": 1024}`.
- Fog of war is applied on top, as with the relief maps.

Images and map files are kept out of git (see `.gitignore`).
