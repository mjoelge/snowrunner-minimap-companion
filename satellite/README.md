# Satellite map pack

Maps in this folder are bundled with the app and used instead of the generated relief maps. To swap the maps,
replace the images and update `maps.json`. Nothing else in the app needs to change.

Only use images you are allowed to redistribute, and fill in their license and attribution: the credit line is
shown on the map whenever one of these maps is on screen.

## Layout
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

Large images are kept out of git (see `.gitignore`). Builds take the pack from this folder. CI can download it
from a release asset named `satellite-pack.zip` under the tag `satellite-pack`.
