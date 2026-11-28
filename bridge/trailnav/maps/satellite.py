"""High-resolution satellite-style maps from local MapRunner TIFF exports (the player's own files).

Layout expected (as produced by the player's export): <root>/<region>_<map>__satellite.tif and
<root>/../details/<basename(root)>/<region>_<map>__satellite.json, whose "tile_directory" names the level id.
The TIFFs are tiled (256 px) with each tile a standalone WebP image, so no TIFF/WebP codec is needed beyond
Pillow's WebP decoder, and full-zoom tiles are served straight out of the TIFF (no copy).

Georeference (model): the image is a square whose side is the terrain's longer dimension, centred on the
terrain; non-square terrain is padded with black. Found by registering the images against each level's tint map
(the terrain colour texture, stretched over the terrain) and confirmed against map markers (Black River
watchtowers land within ~2 m). Every build re-checks its own map the same way (brightness and edge searches
that must agree): within VERIFY_TOL_M of the model -> "verified"; confidently different -> the measured
georeference is used instead ("corrected"); a low-contrast map that cannot be checked uses the model
("model-unverified").
"""
from __future__ import annotations

import glob
import hashlib
import io
import json
import math
import os
import re
import shutil
import tempfile
import time

import numpy as np
from PIL import Image

from . import extract

SAT_VERSION = 1
TILE_PX = 256
Image.MAX_IMAGE_PIXELS = None


class SatelliteError(Exception):
    pass


# ------------------------------------------------------------------ discovery / TIFF access
def discover(root: str) -> dict[str, str]:
    """{level_id: satellite tif path} for every map whose details file names its level."""
    root = os.path.abspath(root)
    details = os.path.join(os.path.dirname(root), "details", os.path.basename(root))
    out = {}
    for j in sorted(glob.glob(os.path.join(details, "*__satellite.json"))):
        try:
            d = json.load(open(j))
        except (OSError, ValueError):
            continue
        m = re.search(r"/levels/(level_[a-z0-9_]{2,40})/", str(d.get("tile_directory", "")))
        tif = os.path.join(root, os.path.basename(j)[:-len(".json")] + ".tif")
        if m and os.path.isfile(tif):
            out[m[1]] = tif
    return out


class TiffTiles:
    """Raw tile access to a tiled TIFF whose tiles are standalone WebP images."""

    def __init__(self, path: str):
        self.path = path
        with Image.open(path) as im:
            t = im.tag_v2
            self.width, self.height = im.size
            self.tile_w, self.tile_h = t.get(322), t.get(323)
            self.offsets, self.counts = t.get(324), t.get(325)
            compression = t.get(259)
        if (self.tile_w, self.tile_h) != (TILE_PX, TILE_PX) or not self.offsets or compression != 50001:
            raise SatelliteError(f"unsupported_tiff:{self.tile_w}x{self.tile_h}:c{compression}")
        self.nx, self.ny = -(-self.width // TILE_PX), -(-self.height // TILE_PX)
        if len(self.offsets) != self.nx * self.ny or len(self.counts) != len(self.offsets):
            raise SatelliteError("bad_tile_table")
        st = os.stat(path)
        self.stamp = f"{st.st_size}|{int(st.st_mtime)}"

    def raw(self, tx: int, ty: int, fh=None) -> bytes:
        if not (0 <= tx < self.nx and 0 <= ty < self.ny):
            raise IndexError("tile")
        i = ty * self.nx + tx
        if self.counts[i] > 4 << 20:
            raise SatelliteError("tile_too_large")
        own = fh is None
        fh = fh or open(self.path, "rb")
        try:
            fh.seek(self.offsets[i])
            return fh.read(self.counts[i])
        finally:
            if own:
                fh.close()

    def mosaic(self, cell: int) -> np.ndarray:
        """(ny*cell, nx*cell, 3) uint8 preview, each tile box-reduced to cell x cell."""
        out = np.zeros((self.ny * cell, self.nx * cell, 3), np.uint8)
        with open(self.path, "rb") as fh:
            for ty in range(self.ny):
                for tx in range(self.nx):
                    t = Image.open(io.BytesIO(self.raw(tx, ty, fh))).convert("RGB")
                    if cell != TILE_PX:
                        t = t.resize((cell, cell), Image.BOX)
                    out[ty * cell:(ty + 1) * cell, tx * cell:(tx + 1) * cell] = np.asarray(t)
        return out


# ------------------------------------------------------------------ registration
def _blur(a):
    p = np.pad(a, 1, mode="edge")
    return sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3)) / 9.0


def _feat(a, mode):
    a = _blur(np.asarray(a, np.float32))
    if mode == "lum":
        return a
    gy, gx = np.gradient(a)
    return np.log1p(np.hypot(gx, gy))


def _ncc(I, T):
    """Normalised cross-correlation of T over I at all valid positions."""
    th, tw = T.shape
    T = T - T.mean()
    tn = math.sqrt(float((T ** 2).sum())) or 1.0
    H, W = I.shape
    sh = (H + th, W + tw)
    num = np.fft.irfft2(np.fft.rfft2(I, sh) * np.conj(np.fft.rfft2(T, sh)), sh)[:H - th + 1, :W - tw + 1]
    c1 = np.pad(I, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    c2 = np.pad(I * I, ((1, 0), (1, 0))).cumsum(0).cumsum(1)

    def box(c):
        return c[th:, tw:] - c[:-th, tw:] - c[th:, :-tw] + c[:-th, :-tw]
    n = th * tw
    s1, s2 = box(c1), box(c2)
    return num / (np.sqrt(np.maximum(s2 - s1 * s1 / n, 1e-6)) * tn)


def _search(ref, ref_mpp, sat, span, scales, mode):
    """Best (ncc, background, ox, oy, scale) over scales. Hypothesis: the (square) image is `span * scale` metres
    across; ox, oy = the image's top-left in ref px."""
    I = _feat(ref, mode)
    best = None
    H, W = sat.shape
    for s in scales:
        m = span * s / max(H, W)                   # metres per mosaic px for this hypothesis
        k = m / ref_mpp                            # mosaic px -> ref px
        wpx, hpx = max(8, round(W * k)), max(8, round(H * k))
        F = _feat(np.asarray(Image.fromarray(sat).resize((wpx, hpx), Image.BOX), np.float32), mode)
        # template: the central part of where the (centred) terrain lies, never the black padding
        tw_px = min(wpx, round(0.7 * ref.shape[1])); th_px = min(hpx, round(0.7 * ref.shape[0]))
        cx, cy = (wpx - tw_px) // 2, (hpx - th_px) // 2
        T = F[cy:cy + th_px, cx:cx + tw_px]
        if T.shape[0] >= I.shape[0] or T.shape[1] >= I.shape[1] or T.std() < 1e-3:
            continue
        c = _ncc(I, T)
        iy, ix = np.unravel_index(int(np.argmax(c)), c.shape)
        v = float(c[iy, ix])
        if best is None or v > best[0]:
            best = (v, float(np.percentile(c, 99.9)), ix - cx, iy - cy, s)
    return best


VERIFY_TOL_M = 5.0


def model(pak: extract.Pak, level: str, tiles: TiffTiles) -> dict:
    """Image px -> raw world: x = x0 + px * mpp, z = z1 - py * mpp (square image centred on the terrain)."""
    hw, hh = extract.pct_dims(pak, f"[textures]/pct/{level}_height_map.pct")
    ex, ez = (hw - 1) * extract.M_PER_TEXEL, (hh - 1) * extract.M_PER_TEXEL
    side = max(ex, ez)
    if tiles.width != tiles.height:
        raise SatelliteError("image_not_square")
    return {"metersPerPx": side / tiles.width, "x0": -side / 2, "z1": side / 2, "terrainM": [ex, ez]}


def _tint(pak: extract.Pak, level: str) -> np.ndarray:
    """The level's tint map (terrain colour texture, BC7), luminance, north-up, stretched over the terrain."""
    name = f"[textures]/pct/{level}_tint_map__cmp.pct"
    w, h = extract.pct_dims(pak, name)
    pl = extract.pct_payload(pak.read(name))
    if len(pl) < w * h:
        raise SatelliteError("short_tint_map")
    return np.ascontiguousarray(np.asarray(Image.frombytes("RGBA", (w, h), pl[: w * h], "bcn", (7,)).convert("L"),
                                           np.float32)[::-1])


def verify(level: str, pak_path: str, tiles: TiffTiles, log=print) -> dict:
    """Independent check of model(): register the image against the tint map (brightness and edges).
    status: verified | mismatch | inconclusive (low contrast / no agreement between the two searches)."""
    t0 = time.time()
    pak = extract.Pak(pak_path)
    md = model(pak, level, tiles)
    ex, ez = md["terrainM"]
    side = max(ex, ez)
    try:
        tint = _tint(pak, level)
    except (extract.PakError, SatelliteError, ValueError, OSError) as e:
        return {"status": "inconclusive", "reason": f"no_tint_map:{e}"[:120]}

    def ref_at(mpp):
        return np.asarray(Image.fromarray(tint).resize((max(16, round(ex / mpp)), max(16, round(ez / mpp))), Image.BOX),
                          np.float32)
    W = tiles.width
    small = tiles.mosaic(max(4, round(TILE_PX * 1024 / W))).astype(np.float32).mean(2)
    coarse = side / 700
    r = _search(ref_at(coarse), coarse, small, side, np.arange(0.96, 1.0401, 0.005), "lum")
    if r is None:
        return {"status": "inconclusive", "reason": "no_overlap"}
    s0 = r[4]
    big = tiles.mosaic(max(16, round(TILE_PX * 4096 / W))).astype(np.float32).mean(2)
    fine = side / 2000
    ref = ref_at(fine)
    res = {}
    for mode in ("lum", "grad"):
        r = _search(ref, fine, big, side, np.arange(s0 - 0.004, s0 + 0.0041, 0.001), mode)
        if r is None:
            return {"status": "inconclusive", "reason": "no_overlap"}
        v, bg, ox, oy, sc = r
        res[mode] = {"ncc": round(v, 3), "background": round(bg, 3),
                     "dx": round(-ex / 2 + ox * fine - md["x0"], 1), "dz": round(ez / 2 - oy * fine - md["z1"], 1),
                     "dSide": round(side * sc - side, 1)}
    L, G = res["lum"], res["grad"]
    # two independent searches (brightness, edges) must agree and both stand out from their background
    confident = (L["ncc"] >= 1.1 * L["background"] and G["ncc"] >= 1.1 * G["background"] and
                 abs(L["dx"] - G["dx"]) <= 3 * fine and abs(L["dz"] - G["dz"]) <= 3 * fine and
                 abs(L["dSide"] - G["dSide"]) <= 0.003 * side)
    err = max(abs(L["dx"]), abs(L["dz"]), abs(L["dSide"]))
    status = ("verified" if err <= VERIFY_TOL_M else "corrected") if confident else "inconclusive"
    log(f"satellite check {level}: {status}; offset ({L['dx']:+.1f}, {L['dz']:+.1f}) m, side {L['dSide']:+.1f} m, "
        f"ncc {L['ncc']} (bg {L['background']}), edges {G['ncc']} (bg {G['background']}); {time.time() - t0:.0f}s")
    return {"status": status, "lum": L, "edges": G}


# ------------------------------------------------------------------ build / cache
def revision(pak_path: str, tiles: TiffTiles) -> str:
    """Keyed on the level archive and the image file only: independent of the relief map's build."""
    return hashlib.sha256(f"{extract._revision(pak_path)}|{tiles.stamp}|s{SAT_VERSION}".encode()).hexdigest()[:12]


def sat_dir(level: str, rev: str) -> str:
    return os.path.join(extract.level_dir(level), f"sat-{rev}")


def _tiles_or_none(tif: str) -> TiffTiles | None:
    try:
        return TiffTiles(tif)
    except (OSError, SatelliteError):
        return None


def find_built(level: str, pak_path: str, tif: str) -> tuple[str, dict] | None:
    tiles = _tiles_or_none(tif)
    if not tiles:
        return None
    d = sat_dir(level, revision(pak_path, tiles))
    try:
        return d, json.load(open(os.path.join(d, "manifest.json")))
    except (OSError, ValueError):
        return None


def failed_marker(level: str, pak_path: str, tif: str) -> str | None:
    """Path of the 'check failed' marker for this exact input, if it exists (no retry on every start)."""
    tiles = _tiles_or_none(tif)
    if not tiles:
        return None
    p = os.path.join(extract.level_dir(level), f"sat-{revision(pak_path, tiles)}.failed")
    return p if os.path.exists(p) else None


def build(level: str, pak_path: str, tif: str, progress=None, log=print) -> dict:
    """Build (or reuse) the satellite map of `level`. A SatelliteError is remembered next to the cache so the
    same input isn't retried on every start (a changed TIFF or game update gets a new revision)."""
    try:
        return _build(level, pak_path, tif, progress, log)
    except SatelliteError as e:
        tiles = _tiles_or_none(tif)
        if tiles:
            base = extract.level_dir(level)
            os.makedirs(base, exist_ok=True)
            with open(os.path.join(base, f"sat-{revision(pak_path, tiles)}.failed"), "w") as f:
                f.write(str(e))
        raise


def _build(level: str, pak_path: str, tif: str, progress, log) -> dict:
    tiles = TiffTiles(tif)
    rev = revision(pak_path, tiles)
    out = sat_dir(level, rev)
    if os.path.exists(os.path.join(out, "manifest.json")):
        return json.load(open(os.path.join(out, "manifest.json")))
    base = extract.level_dir(level)
    os.makedirs(base, exist_ok=True)
    pak = extract.Pak(pak_path)
    reg = model(pak, level, tiles)
    if progress:
        progress(0.05)
    check = verify(level, pak_path, tiles, log=log)
    if check["status"] == "corrected":          # two agreeing searches measured something else: trust them
        L = check["lum"]
        side = reg["metersPerPx"] * tiles.width + L["dSide"]
        reg = {**reg, "x0": reg["x0"] + L["dx"], "z1": reg["z1"] + L["dz"], "metersPerPx": side / tiles.width}
    if progress:
        progress(0.4)
    W, H = tiles.width, tiles.height
    max_zoom = int(round(math.log2(max(tiles.nx, tiles.ny))))
    if 2 ** max_zoom != max(tiles.nx, tiles.ny):
        raise SatelliteError("grid_not_power_of_two")
    from . import render
    from .pois import parse_markers
    hm = extract.read_heightmap(pak, level)
    try:
        markers = parse_markers(pak.read("[scene]/data_for_ssl.bin"))
    except extract.PakError:
        markers = []
    tmp = tempfile.mkdtemp(prefix=f".sat-{rev}-", dir=base)
    try:
        # z = max_zoom - 1 from 2x2 source tiles, then halve; z = max_zoom is served from the TIFF itself
        im = Image.fromarray(tiles.mosaic(TILE_PX // 2))
        for z in range(max_zoom - 1, -1, -1):
            if z != max_zoom - 1:
                im = im.resize((max(1, im.width // 2), max(1, im.height // 2)), Image.LANCZOS)
            zd = os.path.join(tmp, "tiles", str(z))
            os.makedirs(zd)
            for ty in range(math.ceil(im.height / TILE_PX)):
                for tx in range(math.ceil(im.width / TILE_PX)):
                    im.crop((tx * TILE_PX, ty * TILE_PX, (tx + 1) * TILE_PX, (ty + 1) * TILE_PX)).save(
                        os.path.join(zd, f"{tx}_{ty}.webp"), quality=82, method=4)
            if progress:
                progress(0.4 + 0.6 * (max_zoom - z) / max_zoom)
        im.resize((512, 512), Image.LANCZOS).convert("RGB").save(os.path.join(tmp, "preview.jpg"), quality=85)
        mpp = reg["metersPerPx"]
        manifest = {
            "schemaVersion": extract.SCHEMA, "levelId": level, "mapRevision": rev,
            "widthPx": W, "heightPx": H, "tileSizePx": TILE_PX, "tileFormat": "webp",
            "minZoom": 0, "maxZoom": max_zoom, "metersPerPx": mpp,
            "heightScaleEstimate": round(render.estimate_height_scale(hm), 7),
            "rawBounds": {"xMin": reg["x0"], "xMax": reg["x0"] + W * mpp, "zMin": reg["z1"] - H * mpp, "zMax": reg["z1"]},
            "imageYAxis": "-z",
            "terrainTexels": [hm.shape[1], hm.shape[0]],
            "assetSource": "local-file:maprunner-satellite",
            "calibrationStatus": {"verified": "verified", "corrected": "registered"}.get(check["status"], "model-unverified"),
            "verification": check,
            "native": {"path": os.path.abspath(tif), "stamp": tiles.stamp, "zoom": max_zoom},
        }
        with open(os.path.join(tmp, "pois.json"), "w") as f:
            json.dump(markers, f)
        with open(os.path.join(tmp, "manifest.json"), "w") as f:
            json.dump(manifest, f, indent=1)
        if os.path.exists(out):
            shutil.rmtree(out)
        os.replace(tmp, out)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    # drop older satellite builds of this level
    for name in os.listdir(base):
        p = os.path.join(base, name)
        if name.startswith("sat-") and name != f"sat-{rev}" and os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
    return manifest
