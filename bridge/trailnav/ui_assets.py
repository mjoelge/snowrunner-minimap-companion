"""UI art from the player's own SnowRunner install (gfx.pak, Scaleform textures), served to the local client.

Nothing is copied into the project or redistributed: each image is decoded on first request from the installed
game files (BC7 textures under [textures]/ui/flash_auto/) and kept in memory. Only the named entries below are
served. Every source texture's size is checked, so a game update that changes an atlas makes that asset
unavailable (HTTP 204) and the client falls back to its own drawings instead of showing a wrong crop.
"""
from __future__ import annotations

import io
import os
import threading
import zipfile

from PIL import Image

from .maps import extract

# name -> (texture, expected (w, h), crop box in texture px or None, trim to the alpha bounding box)
ASSETS: dict[str, tuple[str, tuple[int, int], tuple[int, int, int, int] | None, bool]] = {
    # brushes and panels
    "brush-mask": ("hud_lib_i20b", (684, 80), None, False),              # black brush stroke (used as a mask)
    "brush-yellow": ("popup_lib_i45", (464, 508), (0, 155, 464, 256), True),   # yellow heading banner
    "panel-wide": ("navigation_legend_i71", (1140, 152), None, False),   # grungy translucent black bar
    "panel-tall": ("minimap_i79", (400, 1180), (0, 128, 400, 1180), False),     # grungy panel (sheets)
    # map marker pictograms (white with a dark outline, as on the in-game map)
    "icon-garage": ("icons_lib_i7a", (512, 512), (150, 160, 225, 214), True),
    "icon-fuel": ("icons_lib_i7a", (512, 512), (309, 271, 347, 311), True),
    "icon-service": ("icons_lib_i7a", (512, 512), (135, 230, 169, 266), True),
    "icon-gateway": ("icons_lib_i7a", (512, 512), (471, 158, 504, 185), True),
    "icon-watchtower": ("icons_lib_i81", (508, 504), (90, 41, 127, 86), True),
    "icon-trailer_store": ("icons_lib_i81", (508, 504), (439, 93, 481, 122), True),
    "icon-delivery": ("icons_lib_i7a", (512, 512), (377, 149, 424, 196), True),
    "icon-upgrade": ("icons_lib_i81", (508, 504), (353, 46, 390, 80), True),
    "icon-task": ("icons_lib_i81", (508, 504), (263, 481, 285, 503), True),
    "icon-contest": ("icons_lib_i7a", (512, 512), (44, 451, 85, 481), True),
}


class UIAssets:
    def __init__(self, paks_dir: str | None):
        self.path = os.path.join(paks_dir, "gfx.pak") if paks_dir else None
        self.cache: dict[str, bytes | None] = {}
        self.lock = threading.Lock()

    def names(self) -> list[str]:
        return sorted(ASSETS)

    def get(self, name: str) -> bytes | None:
        """PNG bytes, or None if unknown / unavailable on this install."""
        if name not in ASSETS:
            return None
        with self.lock:
            if name not in self.cache:
                self.cache[name] = self._build(name)
            return self.cache[name]

    def _build(self, name: str) -> bytes | None:
        tex, size, box, trim = ASSETS[name]
        if not self.path:
            return None
        entry = f"[textures]/ui/flash_auto/{tex}.pct"
        try:
            pak = extract.Pak(self.path)
            with pak.z:
                if extract.pct_dims(pak, entry) != size or pak.info(entry).file_size > 4 << 20:
                    return None
                pixels = extract.pct_payload(pak.read(entry))
            w, h = size
            if len(pixels) < w * h:
                return None
            im = Image.frombytes("RGBA", size, pixels[: w * h], "bcn", (7,))
        except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile, extract.PakError):
            return None
        if box:
            im = im.crop(box)
        if trim:
            bb = im.getchannel("A").point(lambda v: 255 if v > 16 else 0).getbbox()
            if not bb:
                return None
            im = im.crop(bb)
        out = io.BytesIO()
        im.save(out, format="PNG", optimize=True)
        return out.getvalue()
