# Satellite maps

The app uses satellite-style maps from `.tmap` files, one per level: `level_ru_05_01.tmap` and so on.

## Building them from renders
Renders are square images named `<anything> (<level id>).jpg` (or `<level id>.jpg`), at least full resolution you
want shown; they are never downscaled. Build them with:

```
python packaging/tile_maps.py RENDER_DIR OUT_DIR --jobs 5
```

Each render must frame the level's terrain (its longer side) plus an 8 % margin, centred. The license and
attribution in `satellite/maps.json` are stored inside each file and shown on the map.

## Publishing
Upload the files as assets of a release tagged `satellite-maps` (each asset is well under GitHub's 2 GB limit):

```
gh release create satellite-maps --prerelease --title "Satellite maps" --notes "Pre-tiled maps" OUT_DIR/*.tmap
```

(or `gh release upload satellite-maps --clobber OUT_DIR/level_x.tmap` to replace one). The packaged app downloads each
map when it is first opened. Only publish images you are allowed to redistribute.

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
