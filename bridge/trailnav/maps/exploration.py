"""The game's exploration grid (rows increase with raw world z) as the map's fog layer."""
from __future__ import annotations

import hashlib
import io
import math
import struct
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter


DIM_CELLS = 30
EDGE_BLUR = 1.4          # cells (about 5 m): soft fog edges instead of stair steps


@dataclass(frozen=True)
class Exploration:
    grid: Image.Image | None
    bounds: tuple[float, float, float, float]
    revision: str

    @classmethod
    def from_grid(cls, size, bounds, cells):
        w, h = size
        if not (0 < w <= 4096 and 0 < h <= 4096 and len(cells) == w * h):
            raise ValueError("invalid fog dimensions")
        if not all(map(math.isfinite, bounds)) or min(bounds[2:]) <= 0:
            raise ValueError("invalid fog bounds")
        digest = hashlib.blake2s(struct.pack("<2I4f", w, h, *bounds) + cells, digest_size=12)
        return cls(Image.frombytes("L", size, cells), bounds, digest.hexdigest())

    def value(self, x, z):
        if self.grid is None:
            return 0
        ox, oz, sx, sz = self.bounds
        i = math.floor((x - ox) * self.grid.width / sx)
        j = math.floor((z - oz) * self.grid.height / sz)
        return self.grid.getpixel((i, j)) if 0 <= i < self.grid.width and 0 <= j < self.grid.height else 0

    def display(self) -> bytes | None:
        """PNG of what the map shows, north-up, one pixel per cell: 255 clear (explored), 128 dim (near explored
        ground), 0 black, with softened edges (values in between). The game's middle value also covers whole unexplored regions on some maps, so it only dims
        within DIM_CELLS of explored ground (the width of the game's own dim ring, about 28 cells)."""
        if self.grid is None:
            return None
        g = np.asarray(self.grid)
        near = g == 255
        for i in range(DIM_CELLS):
            n = near.copy()
            n[1:] |= near[:-1]; n[:-1] |= near[1:]; n[:, 1:] |= near[:, :-1]; n[:, :-1] |= near[:, 1:]
            if i % 2:                                       # every other step also diagonally: roughly round
                n[1:, 1:] |= near[:-1, :-1]; n[:-1, :-1] |= near[1:, 1:]
                n[1:, :-1] |= near[:-1, 1:]; n[:-1, 1:] |= near[1:, :-1]
            near = n
        out = np.where(g == 255, 255, np.where((g > 0) & near, 128, 0)).astype(np.uint8)
        b = io.BytesIO()
        img = Image.fromarray(out[::-1].copy()).filter(ImageFilter.GaussianBlur(EDGE_BLUR))   # row 0 = north
        img.save(b, format="PNG", compress_level=6)
        return b.getvalue()

    def geometry(self, manifest) -> dict | None:
        """Where the north-up fog image sits in map pixel coordinates (at the manifest's full zoom)."""
        if self.grid is None:
            return None
        ox, oz, sx, sz = self.bounds
        mpp, rb = manifest["metersPerPx"], manifest["rawBounds"]
        w, h = self.grid.size
        return {"originPx": [round((ox - rb["xMin"]) / mpp, 3), round((rb["zMax"] - (oz + sz)) / mpp, 3)],
                "cellPx": [round(sx / w / mpp, 6), round(sz / h / mpp, 6)], "size": [w, h]}


COVERED = Exploration(None, (0, 0, 1, 1), "covered")


class MarkerProgress:
    """Saved discoveries for POIs which proximity alone cannot unlock."""
    def __init__(self, save_dir):
        self.directory = save_dir
        self.key = None
        self.next_check = 0.0
        self.revision = "none"
        self.objectives = set()
        self.upgrades = {}

    def refresh(self):
        import json
        import time
        now = time.monotonic()
        if not self.directory or now < self.next_check:
            return
        self.next_check = now + 2
        try:
            paths = sorted(self.directory.glob("CompleteSave*.cfg"))
            profile = self.directory / "user_profile.cfg"
            key = [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in [profile, *paths]]
            if key == self.key:
                return
            def load(path):
                return json.loads(path.read_bytes().rstrip(b"\x00"))
            active = load(profile)["UserProfile"]["lastSaves"]
            saves = [v["SslValue"] for path in paths for k, v in load(path).items()
                     if k.startswith("CompleteSave") and isinstance(v, dict) and v.get("SslValue", {}).get("saveId") == active]
            save, = saves
            self.objectives = {i.upper() for i in save["discoveredObjectives"]}
            self.upgrades = {lv: {i.upper() for i, state in items.items() if state == 1}
                             for lv, items in save["upgradesGiverData"].items()}
            self.revision = hashlib.blake2s(repr(key).encode(), digest_size=8).hexdigest()
            self.key = key
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            self.objectives, self.upgrades, self.key, self.revision = set(), {}, None, "none"

    def allows(self, level, marker, local_progress):
        category = marker["category"]
        if category == "upgrade":
            return local_progress and marker["id"].upper() in self.upgrades.get(level, ())
        if category in ("task", "contest"):
            return local_progress and any(marker.get(key, "").upper() in self.objectives for key in ("id", "nameKey"))
        return True
