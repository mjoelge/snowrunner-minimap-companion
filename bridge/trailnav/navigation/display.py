"""Shared display settings for the PC minimap, controllable from any paired client (e.g. the phone)."""
from __future__ import annotations

import json
import os
import threading
import time

DEFAULTS = {"visible": True, "mode": "heading", "scale": 1.0, "size": 320}
SIZES = (220, 280, 320, 400, 520)


class DisplayState:
    def __init__(self, path: str | None = None, clock=time.monotonic):
        self.path, self.clock = path, clock
        self.lock = threading.Lock()
        self.revision = 0
        self.pc = dict(DEFAULTS)
        self.host_seen: float | None = None
        if path and os.path.exists(path):
            try:
                d = json.load(open(path))
                self.pc.update({k: d["pcMinimap"][k] for k in DEFAULTS if k in d["pcMinimap"]})
                self.revision = int(d.get("revision", 0))
            except (OSError, ValueError, KeyError, TypeError):
                pass

    def host_ping(self):
        with self.lock:
            self.host_seen = self.clock()

    def snapshot(self) -> dict:
        with self.lock:
            age = None if self.host_seen is None else self.clock() - self.host_seen
            return {"revision": self.revision, "pcMinimap": dict(self.pc),
                    "pcMinimapHost": {"connected": age is not None and age < 3.0}}

    def update(self, patch: dict) -> dict:
        """Validated partial update. Raises ValueError on bad input."""
        clean = {}
        for k, v in patch.items():
            if k == "visible" and isinstance(v, bool):
                clean[k] = v
            elif k == "mode" and v in ("heading", "north"):
                clean[k] = v
            elif k == "scale" and isinstance(v, (int, float)) and not isinstance(v, bool) and 0.05 <= v <= 8:
                clean[k] = float(v)
            elif k == "size" and v in SIZES:
                clean[k] = v
            else:
                raise ValueError(f"bad_field:{k}")
        with self.lock:
            self.pc.update(clean)
            self.revision += 1
            if self.path:
                tmp = self.path + ".tmp"
                with open(tmp, "w") as f:
                    json.dump({"revision": self.revision, "pcMinimap": self.pc}, f)
                os.replace(tmp, self.path)
        return self.snapshot()
