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


def published_assets(repo: str = REPOSITORY, tag: str = TAG) -> dict[str, dict] | None:
    """{level: {"digest": sha256 or None, "size": bytes}} of the maps on the release, or None if it can't be read."""
    try:
        with _open(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", 60) as r:
            assets = json.load(r).get("assets", [])
        out = {}
        for asset in assets:
            stem, ext = os.path.splitext(str(asset.get("name", "")))
            if ext == TMAP_EXT and LEVEL_RE.match(stem):
                digest = str(asset.get("digest") or "")
                size = asset.get("size")
                out[stem] = {"digest": digest[7:] if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) else None,
                             "size": size if isinstance(size, int) and size >= 0 else 0}
        return out
    except (OSError, ValueError, AttributeError):
        return None


def published_maps(gh=None, repo: str = REPOSITORY, tag: str = TAG) -> dict[str, str | None] | None:
    """{level: sha256 or None} of the maps on the release, or None if it can't be read. (`gh` is unused: it is
    still accepted for the maintainer tool, which passes it.)"""
    assets = published_assets(repo, tag)
    return None if assets is None else {k: v["digest"] for k, v in assets.items()}


class MapDownloader:
    def __init__(self, dest: str, repo: str = REPOSITORY, tag: str = TAG, log=print):
        self.dest, self.repo, self.tag, self.log = dest, repo, tag, log
        self.tried: set[str] = set()
        self.lock = threading.Lock()
        self.one_at_a_time = threading.Semaphore(1)
        self._index: dict | None = None
        self.index_lock = threading.Lock()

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

    def index(self, refresh: bool = False) -> dict[str, dict] | None:
        """The published maps (read once per start, or again when asked; None while offline)."""
        with self.index_lock:
            if self._index is None or refresh:
                self._index = published_assets(self.repo, self.tag)
            return self._index

    def up_to_date(self, current: str, digest: str | None) -> bool:
        if not digest:
            return True                                             # nothing to compare with
        m = re.fullmatch(r"level_[a-z0-9_]+\.([0-9a-f]{8})\.tmap", os.path.basename(current))
        if m and m.group(1) != digest[:8]:
            return False                                            # named after another version: no need to hash
        return sha256_file(current) == digest

    def check(self, levels, have: dict[str, str]) -> dict | None:
        """Which of `levels` (the installed ones) lack the published map or have an older one: {"missing": [...],
        "outdated": [...], "sizes": {level: bytes}}, or None while offline. Maps from another folder are the
        user's own and count as present."""
        index = self.index(refresh=True)
        if index is None:
            return None
        missing, outdated = [], []
        for level in sorted(set(levels) & set(index)):
            current = have.get(level)
            if current and not self.managed(current):
                continue
            try:
                if not current or not os.path.isfile(current):
                    missing.append(level)
                elif not self.up_to_date(current, index[level]["digest"]):
                    outdated.append(level)
            except OSError:
                outdated.append(level)
        return {"missing": missing, "outdated": outdated,
                "sizes": {lv: index[lv]["size"] for lv in missing + outdated}}

    def fetch(self, level: str, current: str | None = None, progress=None) -> str | None:
        """Download the published <level>.tmap if `current` is missing or outdated; returns the new path, or None.
        `progress(bytes)` is called as the download goes."""
        with self.one_at_a_time:
            with self.lock:
                self.tried.add(level)                               # no second, lazy attempt this start
            index = self.index()
            if index is not None and level not in index:
                if not current:
                    self.log(f"satellite map {level}: not published")
                return None
            digest = index[level]["digest"] if index else None
            try:
                if current and self.up_to_date(current, digest):
                    return None                                     # up to date (or nothing to compare with)
                os.makedirs(self.dest, exist_ok=True)
                name = level + TMAP_EXT
                with tempfile.TemporaryDirectory(dir=self.dest) as tmp:
                    self.log(f"satellite map {level}: downloading{' a newer version' if current else ''}")
                    got = os.path.join(tmp, name)
                    url = f"https://github.com/{self.repo}/releases/download/{self.tag}/{name}"
                    with _open(url, 120) as r, open(got, "wb") as out:
                        for chunk in iter(lambda: r.read(1 << 20), b""):
                            out.write(chunk)
                            if progress:
                                progress(len(chunk))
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


class SatelliteSync:
    """The start-up check of all installed levels against the published maps, and the one-click download of
    whatever is missing or outdated (shown by the app as a pop-up). States: disabled, checking, ok, offline,
    needed, downloading, done, failed."""

    def __init__(self, downloader: MapDownloader | None, levels, have: dict[str, str], on_new=None, log=print):
        self.dl, self.levels, self.have, self.on_new, self.log = downloader, levels, have, on_new, log
        self.lock = threading.Lock()
        self.st = {"state": "disabled" if downloader is None else "checking", "missing": [], "outdated": [],
                   "bytes": 0, "doneBytes": 0, "current": None, "failed": []}
        self.jobs = 0                                               # running or queued
        self.job_lock = threading.Lock()                            # one job at a time, in the order asked

    @property
    def busy(self) -> bool:
        with self.lock:
            return self.jobs > 0

    def snapshot(self) -> dict:
        with self.lock:
            return {k: (list(v) if isinstance(v, list) else v) for k, v in self.st.items()}

    def _set(self, **kw):
        with self.lock:
            self.st.update(kw)

    def _run(self, job):
        if self.dl is None:
            return False
        with self.lock:
            self.jobs += 1
        def go():
            try:
                with self.job_lock:
                    job()
            except Exception as e:                                  # never leave the pop-up hanging
                self.log(f"satellite maps: {e!r}")
                self._set(state="failed")
            finally:
                with self.lock:
                    self.jobs -= 1
        threading.Thread(target=go, daemon=True).start()
        return True

    def _check(self, after_download: bool = False, failed=()):
        if not after_download:
            self._set(state="checking")
        r = self.dl.check(list(self.levels), dict(self.have))
        if r is None:
            self._set(state="offline", current=None)
            return
        need = r["missing"] + r["outdated"]
        state = ("failed" if need else "done") if after_download else ("needed" if need else "ok")
        self._set(state=state, missing=r["missing"], outdated=r["outdated"], current=None,
                  failed=[lv for lv in failed if lv in need])
        if state != "done":                                         # done: keep the totals of the finished download
            self._set(bytes=sum(r["sizes"].values()))

    def start_check(self) -> bool:
        return self._run(self._check)

    def start_download(self) -> bool:
        if self.dl is not None:
            self._set(state="downloading", doneBytes=0, current=None)     # shown at once, also while queued
        def job():
            r = self.dl.check(list(self.levels), dict(self.have))
            if r is None:
                self._set(state="offline")
                return
            todo = r["missing"] + r["outdated"]
            self._set(state="downloading", missing=r["missing"], outdated=r["outdated"],
                      bytes=sum(r["sizes"].values()), doneBytes=0, failed=[])
            done, failed = 0, []
            for level in todo:
                self._set(current=level)
                def prog(n):
                    with self.lock:
                        self.st["doneBytes"] = min(self.st["bytes"], self.st["doneBytes"] + n)
                path = self.dl.fetch(level, self.have.get(level), progress=prog)
                done += r["sizes"].get(level, 0)
                self._set(doneBytes=done)
                if path:
                    self.have[level] = path
                    if self.on_new:
                        self.on_new(level, path)
                else:
                    failed.append(level)
            self._check(after_download=True, failed=failed)
        return self._run(job)
