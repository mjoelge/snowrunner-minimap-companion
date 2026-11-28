"""High-fidelity north-up raster: the game's baked map colours upsampled, lit with relief from the
0.5 m level heightmap. Rendered block by block so 4 km maps stay within modest memory.

Inputs are the stored arrays (row 0 = raw zMin). Output pixel (u, v) covers raw
x in [xMin + u*mpp, xMin + (u+1)*mpp], z in [zMax - (v+1)*mpp, zMax - v*mpp].
"""
from __future__ import annotations

import numpy as np
from PIL import Image

HEIGHTMAP_M = 0.5
BAKED_M = 0.75
P95_SLOPE = 0.8          # typical 95th-percentile terrain slope; heightmaps are normalised per level
LIGHT = np.array([-1.0, 1.25, 1.0])          # (x, y, z) towards the light: from the north-west, ~41 deg up
LIGHT /= np.linalg.norm(LIGHT)
SATURATION = 0.8         # the baked map has a strong warm cast; tone it down slightly


def estimate_height_scale(hm: np.ndarray) -> float:
    """Metres per raw height unit, assuming a typical slope distribution (an estimate, not calibration)."""
    sub = hm[::2, ::2].astype(np.float32)
    gy, gx = np.gradient(sub, 2 * HEIGHTMAP_M)
    p95 = float(np.percentile(np.hypot(gx, gy), 95))
    return P95_SLOPE / p95 if p95 > 0 else 0.003


def _shade(h: np.ndarray, k: float) -> np.ndarray:
    """Relief factor (1.0 = flat) for a north-up heightmap crop (rows go south)."""
    hm = h.astype(np.float32) * k
    if min(hm.shape) >= 3:                  # light 3x3 smoothing: removes sub-metre speckle in flat areas
        p = np.pad(hm, 1, mode="edge")
        hm = sum(p[i:i + hm.shape[0], j:j + hm.shape[1]] for i in range(3) for j in range(3)) / 9.0
    drow, dcol = np.gradient(hm, HEIGHTMAP_M)
    dhdx, dhdz = dcol, -drow
    n = np.stack([-dhdx, np.ones_like(hm), -dhdz], -1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    s = n @ LIGHT.astype(np.float32)
    return np.clip(1.0 + 1.25 * (s - LIGHT[1]), 0.5, 1.35).astype(np.float32)


def render(baked_rgb_south_up: np.ndarray, hm_south_up: np.ndarray, out_mpp: float, k: float,
           block: int = 1024, progress=None) -> Image.Image:
    baked = np.ascontiguousarray(baked_rgb_south_up[::-1])     # north-up
    hm = np.ascontiguousarray(hm_south_up[::-1])
    bh, bw = baked.shape[:2]
    span_x, span_z = bw * BAKED_M, bh * BAKED_M
    W, H = int(round(span_x / out_mpp)), int(round(span_z / out_mpp))
    base_img = Image.fromarray(baked, "RGB")
    out = Image.new("RGB", (W, H))
    th, tw = hm.shape
    blocks = [(u0, v0) for v0 in range(0, H, block) for u0 in range(0, W, block)]
    for i, (u0, v0) in enumerate(blocks):
        u1, v1 = min(W, u0 + block), min(H, v0 + block)
        size = (u1 - u0, v1 - v0)
        # colour: baked pixel-edge coordinates
        f = out_mpp / BAKED_M
        col = np.asarray(base_img.resize(size, Image.BICUBIC, box=(u0 * f, v0 * f, u1 * f, v1 * f)), np.float32)
        # relief: heightmap texel centres sit at multiples of 0.5 m from the edge -> edge coord + 0.5
        g = out_mpp / HEIGHTMAP_M
        x0, y0, x1, y1 = u0 * g + 0.5, v0 * g + 0.5, u1 * g + 0.5, v1 * g + 0.5
        c0, r0 = max(0, int(x0) - 2), max(0, int(y0) - 2)
        c1, r1 = min(tw, int(np.ceil(x1)) + 2), min(th, int(np.ceil(y1)) + 2)
        sh = _shade(hm[r0:r1, c0:c1], k)
        shade = np.asarray(Image.fromarray(sh, "F").resize(size, Image.BICUBIC,
                                                            box=(x0 - c0, y0 - r0, x1 - c0, y1 - r0)))
        lum = col @ np.array([0.299, 0.587, 0.114], np.float32)
        col = lum[..., None] + (col - lum[..., None]) * SATURATION
        rgb = np.clip(col * shade[..., None], 0, 255).astype(np.uint8)
        out.paste(Image.fromarray(rgb, "RGB"), (u0, v0))
        if progress:
            progress((i + 1) / len(blocks))
    return out
