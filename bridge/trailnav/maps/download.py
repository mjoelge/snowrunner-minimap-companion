"""Fetch pre-tiled satellite maps (<level>.tmap) from the project's release page, one map when first opened, and
again when a newer version of it has been published.

The repository is public, so no GitHub account or GitHub CLI is needed. Only the asset named after an installed
level is requested; its checksum (as published by GitHub) and contents are validated before use. Failures keep what
is already there and are not retried until the next start.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.request

from .satellite import LEVEL_RE, SatelliteError, TMAP_EXT, TiledPack

REPOSITORY = "mjoelge/snowrunner-minimap-companion"
TAG = "satellite-maps"


def _open(url: str, timeout: float):
    """An open HTTP response (a context manager with .read()). The one place that touches the network."""
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SnowrunnerMinimapCompanion"}),
                                  timeout=timeout)


def sha256_file(path: str) -> str:
    """SHA-256 of a file, remembered next to it (<file>.sha256) until its size or time changes."""
    st = os.stat(path)
    stamp = f"{st.st_size} {st.st_mtime_ns}"
    side = path + ".sha256"
    try:
        with open(side, encoding="ascii") as f:
            size, mtime, digest = f.read().split()
        if f"{size} {mtime}" == stamp and re.fullmatch(r"[0-9a-f]{64}", digest):
            return digest
    except (OSError, ValueError):
        pass
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    try:
        with open(side, "w", encoding="ascii") as f:
            f.write(f"{stamp} {h.hexdigest()}\n")
    except OSError:
        pass
    return h.hexdigest()


def published_maps(gh=None, repo: str = REPOSITORY, tag: str = TAG) -> dict[str, str | None] | None:
    """{level: sha256 or None} of the maps on the release, or None if it can't be read. (`gh` is unused: it is
    still accepted for the maintainer tool, which passes it.)"""
    try:
        with _open(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", 60) as r:
            assets = json.load(r).get("assets", [])
        out = {}
        for asset in assets:
            stem, ext = os.path.splitext(str(asset.get("name", "")))
            if ext == TMAP_EXT and LEVEL_RE.match(stem):
                digest = str(asset.get("digest") or "")
                out[stem] = digest[7:] if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) else None
        return out
    except (OSError, ValueError, AttributeError):
        return None


class MapDownloader:
    def __init__(self, dest: str, repo: str = REPOSITORY, tag: str = TAG, log=print):
        self.dest, self.repo, self.tag, self.log = dest, repo, tag, log
        self.tried: set[str] = set()
        self.lock = threading.Lock()
        self.one_at_a_time = threading.Semaphore(1)
        self._index: dict | None = None

    def managed(self, path: str) -> bool:
        """Downloaded maps are kept up to date; maps from another folder are the user's own."""
        return os.path.dirname(os.path.abspath(path)) == os.path.abspath(self.dest)

    def wanted(self, level: str, current: str | None = None) -> bool:
        """Once per level per start: is there something to fetch or check?"""
        with self.lock:
            if level in self.tried or not LEVEL_RE.match(level) or (current and not self.managed(current)):
                return False
            self.tried.add(level)
            return True

    def fetch(self, level: str, current: str | None = None) -> str | None:
        """Download the published <level>.tmap if `current` is missing or outdated; returns the new path, or None."""
        with self.one_at_a_time:
            if self._index is None:
                self._index = published_maps(None, self.repo, self.tag)
            index = self._index
            if index is not None and level not in index:
                if not current:
                    self.log(f"satellite map {level}: not published")
                return None
            digest = index.get(level) if index else None
            try:
                if current and (not digest or sha256_file(current) == digest):
                    return None                                     # up to date (or nothing to compare with)
                os.makedirs(self.dest, exist_ok=True)
                name = level + TMAP_EXT
                with tempfile.TemporaryDirectory(dir=self.dest) as tmp:
                    self.log(f"satellite map {level}: downloading{' a newer version' if current else ''}")
                    got = os.path.join(tmp, name)
                    url = f"https://github.com/{self.repo}/releases/download/{self.tag}/{name}"
                    with _open(url, 120) as r, open(got, "wb") as out:
                        shutil.copyfileobj(r, out, 1 << 20)
                    if digest and sha256_file(got) != digest:
                        raise SatelliteError("checksum_mismatch")
                    if TiledPack(got).meta.get("levelId") != level:
                        raise SatelliteError("wrong_level")
                    # a versioned name: an older file may still be open (it can't be replaced on Windows)
                    final = os.path.join(self.dest, f"{level}.{digest[:8]}{TMAP_EXT}" if digest else name)
                    os.replace(got, final)
                    if digest:
                        sha256_file(final)
                self._remove_older(level, final)
            except (OSError, SatelliteError) as e:
                self.log(f"satellite map {level}: download failed ({e!r})")
                return None
        self.log(f"satellite map {level}: downloaded")
        return final

    def _remove_older(self, level: str, keep: str):
        for name in os.listdir(self.dest):
            p = os.path.join(self.dest, name)
            if p != keep and re.fullmatch(rf"{level}(\.[0-9a-f]{{8}})?\.tmap(\.sha256)?", name) and p != keep + ".sha256":
                try:
                    os.remove(p)
                except OSError:
                    pass                                            # still open: removed at a later update
