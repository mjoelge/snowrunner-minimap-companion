"""App-owned paths. Never inside the game directory."""
from __future__ import annotations

import os


def data_dir() -> str:
    if os.environ.get("TRAILNAV_HOME"):
        d = os.environ["TRAILNAV_HOME"]
    elif os.name == "nt":
        d = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "TrailNav")
    else:
        d = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")), "trailnav")
    os.makedirs(d, exist_ok=True)
    return d


def cache_dir() -> str:
    d = os.path.join(data_dir(), "cache")
    os.makedirs(d, exist_ok=True)
    return d
