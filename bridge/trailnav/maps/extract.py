"""Build a north-up base raster + tile pyramid for one level from the user's installed archives.

Inputs (read-only, inside level_<id>.pak which is a plain zip, entry names use backslashes):
  [textures]\\pct\\<level>_height_map.pct   uint16 grid, 0.5 m/texel, centred on the world origin.
      .pct container layout per SnowrunnerMapConverter (MIT) parse_pct; independently re-implemented.
  [scene]\\data.stg  section table (4 x u32) at offset 0; section [2] is a sequence of
      u32-length-prefixed records, one per 48 m terrain cell (row-major from the top-left), each holding
      a 64x64 DXT5 DDS of the game's own baked top-down map colour (0.75 m/px). Some records hold extra
      textures; the cell texture is the last 64x64 DXT5 DDS in the record.
      (Format observed on build 26218478; community-reported by Map Runner, independently re-implemented.)

Output, in the app cache (never in the game folder):
  <cache>/maps/<level>/<revision>/manifest.json, tiles/<z>/<x>_<y>.png
Raster convention (verified live, docs/coordinate_calibration.md): the stored baked tiles and the
heightmap run row 0 = raw zMin (south). We flip vertically so the cached raster is north-up:
image +x = raw +x (east), image +y = raw -z (south).
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import struct
import tempfile
import time
import zipfile

import numpy as np
from PIL import Image

from ..config import cache_dir

M_PER_TEXEL = 0.5
BAKED_M_PER_PX = 0.75
CELL_TEXELS = 96          # 48 m per baked tile
TILE_PX = 256
SCHEMA = 1
EXTRACTOR_VERSION = 6
OUT_M_PER_PX = float(os.environ.get("TRAILNAV_MAP_MPP", "0.375"))   # 2x the baked map
MAX_ENTRY = 1 << 30       # refuse absurd entries (untrusted input)


class PakError(Exception):
    pass


class Pak:
    def __init__(self, path: str):
        self.path = path
        self.z = zipfile.ZipFile(path)
        self.entries = {i.filename.replace("\\", "/"): i for i in self.z.infolist()}

    def info(self, name):
        i = self.entries.get(name)
        if i is None:
            raise PakError(f"missing:{name}")
        if i.file_size > MAX_ENTRY:
            raise PakError(f"too_large:{name}")
        return i

    def read(self, name) -> bytes:
        return self.z.read(self.info(name))

    def open(self, name):
        return self.z.open(self.info(name))


def pct_dims(pak: Pak, name: str) -> tuple[int, int]:
    d = pak.read(name + "_header")
    if d[6:10] != b"TCIP":
        raise PakError(f"bad_pct_magic:{name}")
    return struct.unpack_from("<II", d, 0x10)


def pct_payload(d: bytes) -> bytes:
    if len(d) < 0x52 or d[6:10] != b"TCIP":
        raise PakError("bad_pct")
    table_end = struct.unpack_from("<Q", d, 0x36)[0]
    if table_end + 10 > len(d):
        raise PakError("bad_pct_table")
    marker = struct.unpack_from("<H", d, table_end)[0]
    if marker == 0x0104:
        term = struct.unpack_from("<Q", d, table_end + 2)[0]
    elif marker == 0x00FF:
        term = table_end
    else:
        raise PakError(f"bad_pct_marker:{marker:x}")
    start, end = term + 6, len(d) - 6
    if not 0 < start < end:
        raise PakError("bad_pct_offsets")
    return d[start:end]


def read_heightmap(pak: Pak, level: str) -> np.ndarray:
    name = f"[textures]/pct/{level}_height_map.pct"
    w, h = pct_dims(pak, name)
    if not (64 <= w <= 16384 and 64 <= h <= 16384):
        raise PakError("bad_height_dims")
    p = pct_payload(pak.read(name))
    if len(p) < w * h * 2:
        raise PakError("short_height")
    return np.frombuffer(p[: w * h * 2], "<u2").reshape(h, w)


def baked_map(pak: Pak, tw: int, th: int) -> np.ndarray:
    """(H, W, 4) uint8 mosaic of the game's baked map tiles."""
    nx, nz = (tw - 1) // CELL_TEXELS, (th - 1) // CELL_TEXELS
    if nx < 1 or nz < 1:
        raise PakError("terrain_too_small")
    with pak.open("[scene]/data.stg") as f:
        offs = struct.unpack("<4I", f.read(16))
        size = pak.info("[scene]/data.stg").file_size
        start = offs[2]
        ends = sorted(o for o in offs if o > start) + [size]
        end = min(ends[0], size)
        if not 16 <= start < end:
            raise PakError("bad_stg_sections")
        f.seek(start)
        b = f.read(end - start)
    img = np.zeros((nz * 64, nx * 64, 4), np.uint8)
    p, n = 0, 0
    while p + 4 <= len(b) and n < nx * nz:
        ln = struct.unpack_from("<I", b, p)[0]
        if ln <= 0 or p + 4 + ln > len(b):
            break
        rec = memoryview(b)[p + 4:p + 4 + ln]
        p += 4 + ln
        if bytes(rec[5:9]) != b"DDS ":
            continue
        rb = bytes(rec)
        last, q = None, rb.find(b"DDS |")
        while q >= 0:
            if rb[q + 84:q + 88] == b"DXT5" and struct.unpack_from("<II", rb, q + 12) == (64, 64):
                last = q
            q = rb.find(b"DDS |", q + 4)
        if last is None:
            continue
        tile = Image.open(io.BytesIO(rb[last:last + 128 + 64 * 64])).convert("RGBA")
        r, c = divmod(n, nx)
        img[r * 64:(r + 1) * 64, c * 64:(c + 1) * 64] = np.asarray(tile)
        n += 1
    if n != nx * nz:
        raise PakError(f"baked_tiles:{n}/{nx * nz}")
    return img


def _revision(pak_path: str) -> str:
    st = os.stat(pak_path)
    key = f"{os.path.basename(pak_path)}|{st.st_size}|{int(st.st_mtime)}|v{EXTRACTOR_VERSION}"
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def level_dir(level: str) -> str:
    return os.path.join(cache_dir(), "maps", level)


def find_built(level: str, pak_path: str) -> tuple[str, dict] | None:
    """Cached build for the archive's *current* revision only (stale revisions are ignored)."""
    d = os.path.join(level_dir(level), _revision(pak_path))
    m = os.path.join(d, "manifest.json")
    if not os.path.exists(m):
        return None
    try:
        return d, json.load(open(m))
    except (OSError, ValueError):
        return None


def prune_stale(level: str, keep: str):
    """Remove other cached relief revisions of this level (app cache only, never game files).
    Satellite builds (sat-*) are managed by maps/satellite.py."""
    base = level_dir(level)
    for name in os.listdir(base):
        p = os.path.join(base, name)
        if name != keep and not name.startswith("sat-") and os.path.isdir(p) and os.path.commonpath([base, p]) == base:
            shutil.rmtree(p, ignore_errors=True)


def build_level(level: str, pak_path: str, force: bool = False, progress=None) -> dict:
    rev = _revision(pak_path)
    out = os.path.join(level_dir(level), rev)
    if not force and os.path.exists(os.path.join(out, "manifest.json")):
        return json.load(open(os.path.join(out, "manifest.json")))
    t0 = time.time()
    pak = Pak(pak_path)
    hm = read_heightmap(pak, level)
    th, tw = hm.shape
    half_x, half_z = (tw - 1) * M_PER_TEXEL / 2, (th - 1) * M_PER_TEXEL / 2
    if progress:
        progress(0.05)
    baked = baked_map(pak, tw, th)
    from . import render
    k = render.estimate_height_scale(hm)
    bh, bw = baked.shape[:2]
    span_x, span_z = bw * BAKED_M_PER_PX, bh * BAKED_M_PER_PX
    base = render.render(baked[..., :3], hm, OUT_M_PER_PX, k,
                         progress=(lambda f: progress(0.1 + 0.6 * f)) if progress else None)
    W, H = base.size

    # tile pyramid, z = maxZoom is native resolution; each level halves the previous one
    max_zoom = max(0, math.ceil(math.log2(max(W, H) / TILE_PX)))
    os.makedirs(level_dir(level), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=f".{rev}-", dir=level_dir(level))
    try:
        im = base
        for z in range(max_zoom, -1, -1):
            if z != max_zoom:
                im = im.resize((max(1, math.ceil(im.width / 2)), max(1, math.ceil(im.height / 2))), Image.LANCZOS)
            zd = os.path.join(tmp, "tiles", str(z))
            os.makedirs(zd)
            for ty in range(math.ceil(im.height / TILE_PX)):
                for tx in range(math.ceil(im.width / TILE_PX)):
                    t = im.crop((tx * TILE_PX, ty * TILE_PX, min(im.width, (tx + 1) * TILE_PX),
                                 min(im.height, (ty + 1) * TILE_PX)))
                    t.save(os.path.join(zd, f"{tx}_{ty}.jpg"), quality=86)
            if progress:
                progress(0.7 + 0.3 * (max_zoom - z + 1) / (max_zoom + 1))
        base.resize((min(512, W), min(512, H)), Image.LANCZOS).save(os.path.join(tmp, "preview.jpg"), quality=85)
        manifest = {
            "schemaVersion": SCHEMA,
            "levelId": level,
            "mapRevision": rev,
            "widthPx": W, "heightPx": H,
            "tileSizePx": TILE_PX, "tileFormat": "jpg",
            "minZoom": 0, "maxZoom": max_zoom,
            "metersPerPx": OUT_M_PER_PX,
            "heightScaleEstimate": round(k, 7),
            # raw game-space extent covered by the raster: px = (x - xMin)/mpp, py = (zMax - z)/mpp
            "rawBounds": {"xMin": -half_x, "xMax": -half_x + span_x, "zMin": -half_z, "zMax": -half_z + span_z},
            "imageYAxis": "-z",
            "terrainTexels": [tw, th],
            "assetSource": "local-generated:game-baked-map+heightmap-relief",
            "calibrationStatus": "unverified",
            "buildSeconds": round(time.time() - t0, 1),
        }
        with open(os.path.join(tmp, "manifest.json"), "w") as f:
            json.dump(manifest, f, indent=1)
        # map markers (raw game coordinates; the API converts to the public frame)
        from .pois import parse_markers
        try:
            markers = parse_markers(pak.read("[scene]/data_for_ssl.bin"))
        except PakError:
            markers = []
        with open(os.path.join(tmp, "pois.json"), "w") as f:
            json.dump(markers, f)
        if os.path.exists(out):
            shutil.rmtree(out)
        os.replace(tmp, out)
        prune_stale(level, rev)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if progress:
        progress(1.0)
    return manifest
