"""This build's version, and a newer release found by the launcher's update check (None: up to date or not checked)."""
from __future__ import annotations

import re

available: dict | None = None


def set_available(tag: str, url: str) -> None:
    global available
    available = {"tag": tag, "url": url}


def app_version() -> str:
    """This build's release tag (e.g. "v0.1.10") in the packaged app, "dev" when run from source."""
    import os
    import sys
    if not getattr(sys, "frozen", False):
        return "dev"
    try:
        with open(os.path.join(getattr(sys, "_MEIPASS", ""), "release-version.txt"), encoding="utf-8-sig") as f:
            v = f.read().strip()
    except OSError:
        return "dev"
    return v if re.fullmatch(r"v?\d+(\.\d+){1,3}", v) else "dev"
