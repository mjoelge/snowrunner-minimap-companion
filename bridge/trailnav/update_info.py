"""A newer release found by the launcher's update check, for the app to show. None: up to date or not checked."""
from __future__ import annotations

available: dict | None = None


def set_available(tag: str, url: str) -> None:
    global available
    available = {"tag": tag, "url": url}
