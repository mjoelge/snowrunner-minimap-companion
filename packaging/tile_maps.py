#!/usr/bin/env python3
"""Turn satellite renders into tiled map files (<level id>.tmap) that open instantly.

    python packaging/tile_maps.py RENDER_DIR OUT_DIR [--game-dir DIR] [--jobs N] [level ...]

Renders are square images named "<anything> (<level id>).jpg" (or "<level id>.jpg"). The full-resolution image is
cut as-is into 256 px WebP tiles (no downscaling); the lower zoom levels are the usual halved pyramid. A .tmap is an
uncompressed zip: meta.json + tiles/<z>/<x>_<y>.webp. Placement: the render frames the terrain's longer side plus an
8 % margin, centred (checked against the game's terrain textures); the level's terrain size is read from the game.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bridge"))
from PIL import Image  # noqa: E402

from trailnav.maps import extract  # noqa: E402
from trailnav.maps.inventory import find_install, level_paks  # noqa: E402
from trailnav.maps.satellite import FRAME_MARGIN, TILE_PX, TMAP_EXT  # noqa: E402

Image.MAX_IMAGE_PIXELS = None
NAMED = re.compile(r"^(?P<name>.*?)\s*\((?P<level>level_[a-z0-9_]+)\)\.(jpe?g|png|webp|tiff?)$", re.I)
PLAIN = re.compile(r"^(?P<level>level_[a-z0-9_]+)\.(jpe?g|png|webp|tiff?)$", re.I)
QUALITY = 90


def find_renders(root: str) -> dict[str, tuple[str, str]]:
    """{level: (path, name)}; a "<name> (<level>)" file wins over a bare "<level>" file."""
    out: dict[str, tuple[str, str]] = {}
    for f in sorted(os.listdir(root)):
        m = NAMED.match(f)
        if m:
            out[m["level"]] = (os.path.join(root, f), m["name"])
        else:
            m = PLAIN.match(f)
            if m and m["level"] not in out:
                out[m["level"]] = (os.path.join(root, f), "")
    return out


def render_tiles(folder: str) -> list[str]:
    """The tile_<row>_<column>.png files of a finished render folder, row by row; [] if the grid isn't complete."""
    names = {f for f in os.listdir(folder) if re.fullmatch(r"tile_\d+_\d+\.png", f)}
    n = int(round(math.sqrt(len(names))))
    want = [f"tile_{j}_{i}.png" for j in range(n) for i in range(n)]
    return [os.path.join(folder, f) for f in want] if n and set(want) == names else []


def fingerprint(src: str) -> str:
    """Changes whenever the render does (file names, sizes and times)."""
    files = render_tiles(src) if os.path.isdir(src) else [src]
    h = hashlib.sha256()
    for f in files:
        st = os.stat(f)
        h.update(f"{os.path.basename(f)} {st.st_size} {int(st.st_mtime)}\n".encode())
    return h.hexdigest()[:16]


def load_render(src: str) -> Image.Image:
    """A render as one RGB image: a single file, or a folder of render tiles (stitched, no re-compression)."""
    if not os.path.isdir(src):
        with Image.open(src) as im:
            return im.convert("RGB")
    tiles = render_tiles(src)
    if not tiles:
        raise ValueError(f"{os.path.basename(src)}: incomplete render tiles")
    n = int(round(math.sqrt(len(tiles))))
    with Image.open(tiles[0]) as first:
        t = first.width
    full = Image.new("RGB", (t * n, t * n))
    for k, path in enumerate(tiles):
        with Image.open(path) as im:
            if im.size != (t, t):
                raise ValueError(f"{os.path.basename(path)}: tile is {im.size}, expected {t}x{t}")
            full.paste(im.convert("RGB"), ((k % n) * t, (k // n) * t))
    return full


def credit() -> dict:
    """License and attribution of the renders, from the bundled satellite/maps.json (shown on the map)."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "..", "satellite", "maps.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: d[k] for k in ("attribution", "license") if isinstance(d.get(k), str)}


def bounds_for(pak_path: str, level: str) -> dict:
    pak = extract.Pak(pak_path)
    hw, hh = extract.pct_dims(pak, f"[textures]/pct/{level}_height_map.pct")
    half = max((hw - 1), (hh - 1)) * extract.M_PER_TEXEL * FRAME_MARGIN / 2
    half = round(half, 2)
    return {"xMin": -half, "xMax": half, "zMin": -half, "zMax": half}


def tile_one(level: str, src: str, name: str, pak_path: str, out_dir: str) -> tuple[str, float, int]:
    t0 = time.time()
    source = fingerprint(src)
    with load_render(src) as im:
        w, h = im.size
        n = w // TILE_PX
        if w != h or w % TILE_PX or n & (n - 1):
            raise ValueError(f"{os.path.basename(src)}: needs a square power-of-two number of {TILE_PX}px tiles, is {w}x{h}")
        max_zoom = int(math.log2(n))
        meta = {"format": 1, "levelId": level, "name": name, "widthPx": w, "tilePx": TILE_PX, "maxZoom": max_zoom,
                "bounds": bounds_for(pak_path, level), "source": source, **credit()}
        tmp = os.path.join(out_dir, f".{level}{TMAP_EXT}.tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
            z.writestr("meta.json", json.dumps(meta))
            level_im = im
            for zoom in range(max_zoom, -1, -1):
                if zoom != max_zoom:
                    level_im = level_im.resize((level_im.width // 2, level_im.height // 2), Image.LANCZOS)
                for ty in range(level_im.height // TILE_PX):
                    for tx in range(level_im.width // TILE_PX):
                        b = io.BytesIO()
                        level_im.crop((tx * TILE_PX, ty * TILE_PX, (tx + 1) * TILE_PX, (ty + 1) * TILE_PX)).save(
                            b, "WEBP", quality=QUALITY, method=4)
                        z.writestr(f"tiles/{zoom}/{tx}_{ty}.webp", b.getvalue())
        os.replace(tmp, os.path.join(out_dir, level + TMAP_EXT))
    return level, time.time() - t0, os.path.getsize(os.path.join(out_dir, level + TMAP_EXT))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("renders")
    ap.add_argument("out")
    ap.add_argument("levels", nargs="*")
    ap.add_argument("--game-dir")
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args(argv)
    inst = find_install(a.game_dir)
    if not inst:
        raise SystemExit("SnowRunner install not found (use --game-dir)")
    paks = level_paks(inst)
    os.makedirs(a.out, exist_ok=True)
    renders = find_renders(a.renders)
    todo = [lv for lv in (a.levels or sorted(renders)) if lv in renders and lv in paks
            and not (os.path.exists(p := os.path.join(a.out, lv + TMAP_EXT))
                     and os.path.getmtime(p) >= os.path.getmtime(renders[lv][0]))]
    print(f"{len(renders)} renders, {len(todo)} to build into {a.out}", flush=True)
    failed = []
    with ProcessPoolExecutor(max_workers=max(1, a.jobs)) as pool:
        jobs = {pool.submit(tile_one, lv, renders[lv][0], renders[lv][1], paks[lv], a.out): lv for lv in todo}
        for i, job in enumerate(as_completed(jobs), 1):
            try:
                lv, secs, size = job.result()
                print(f"[{i}/{len(todo)}] {lv}: {size / 1e6:.0f} MB in {secs:.0f}s", flush=True)
            except Exception as e:  # one bad render doesn't stop the rest
                failed.append(jobs[job])
                print(f"[{i}/{len(todo)}] {jobs[job]} FAILED: {e!r}", flush=True)
    print(f"done; {len(failed)} failed: {failed}" if failed else "done", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
