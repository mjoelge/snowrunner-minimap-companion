"""Project the game's exploration grid (rows increase with raw world z) onto north-up tiles."""
from __future__ import annotations

import hashlib
import io
import math
import struct
from dataclasses import dataclass

from PIL import Image, ImageOps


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

    def tile(self, source, manifest, zoom, tx, ty):
        with Image.open(source) as terrain:
            terrain = terrain.convert("RGB")
        dark = Image.new("RGB", terrain.size)
        if self.grid is not None:
            ox, oz, sx, sz = self.bounds
            fx, fz = self.grid.width / sx, self.grid.height / sz
            step = manifest["metersPerPx"] * 2 ** (manifest["maxZoom"] - zoom)
            edge = manifest["tileSizePx"] * step
            left = manifest["rawBounds"]["xMin"] + tx * edge
            top = manifest["rawBounds"]["zMax"] - ty * edge
            mask = self.grid.transform(terrain.size, Image.Transform.AFFINE,
                                       (step*fx, 0, (left-ox)*fx, 0, -step*fz, (top-oz)*fz),
                                       Image.Resampling.NEAREST, fillcolor=0)
            fringe = ImageOps.grayscale(terrain).point(lambda v: v * .48).convert("RGB")
            dark.paste(fringe, mask=mask.point(lambda v: 255 if v >= 128 else 0))
            dark.paste(terrain, mask=mask.point(lambda v: 255 if v == 255 else 0))
        out = io.BytesIO()
        dark.save(out, format="WEBP", quality=88)
        return out.getvalue()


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
