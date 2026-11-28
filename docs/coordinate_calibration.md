# Coordinate calibration

## Raw game space (build 26218478)
Truck pose = `hkpRigidBody` transform at body+0x170: row 0 = forward axis, row 3 (= body+0x1A0) =
translation (x, y, z), **y is up**. Forward is a unit vector in the truck body frame (not camera).

## Raster registration — VERIFIED (objective)
Level heightmap (`*_height_map.pct`, 0.5 m/texel, centred) and baked map tiles (0.75 m/px, 48 m cells)
are stored with **column 0 = raw xMin, row 0 = raw zMin**. Evidence: truck elevation vs heightmap over a
5 m elevation change on `level_ru_05_01` (490 unique samples):

| Orientation hypothesis | RMS of linear height fit |
|---|---|
| col=+x, row=+z | **0.062 m** |
| best of the other 7 (flips/transposes) | 1.05 m |

On `level_us_01_01` the garage spawn is exactly flat in the heightmap only under the same hypothesis.
The cache flips rows so the stored raster is north-up: `px = (x−xMin)/0.75`,
`py = (zMax−z)/0.75`.

## Public frame (east/north) — VERIFIED
**north = raw +z, east = raw +x** (`RAW_TO_PUBLIC` = identity), heading = `atan2(fwd.x, fwd.z)`.

Evidence:
1. A Steam screenshot of the in-game map of Factory Grounds (`level_ru_05_01`) has the same layout as our
   cached raster drawn with raw +z up / raw +x right (Driving Exam compound top-left, garage top-right,
   lake running east–west through the lower half, channel to the north in the middle).
2. Driving toward the top of the in-game map increased raw z (Black River, ~90 m leg, fwd ≈ +z).
3. Driving west decreased raw x.

History: one user note ("top of your map is west in-game") was made while the page was in heading-up
mode with the truck facing 260°; it was briefly misread as a 90° error and the mapping rotated, which the
user then reported as "north on map is east in game". The screenshot comparison settled it. The UI now
labels "Heading up" / "North up" explicitly.

Still to do: ≥3 landmark measurements per map with error in metres (target ≤ 5 m).

## Height scale
Per-level linear fit `y = k·h + b` differs per map (us_01_01 k≈0.00295, ru_05_01 k≈0.00092). Not yet used.
