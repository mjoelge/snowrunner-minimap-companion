"""Fetch pre-tiled satellite maps (<level>.tmap) from the project's release page, one map when first opened.

The repository is private, so the user's own GitHub CLI login is used (as for update checks). Only the asset
named after an installed level is requested; it is validated before use. Failures leave the relief map in place
and are not retried until the next start.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading

from .satellite import LEVEL_RE, SatelliteError, TMAP_EXT, TiledPack

REPOSITORY = "mjoelge/snowrunner-minimap-companion"
TAG = "satellite-maps"
TIMEOUT_S = 1800


def _gh_env() -> dict:
    env = os.environ.copy()
    if sys.platform.startswith("linux"):                    # packaged builds: don't pass our libraries to gh
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = original
    env["GH_PROMPT_DISABLED"] = "1"
    return env


class MapDownloader:
    def __init__(self, dest: str, repo: str = REPOSITORY, tag: str = TAG, log=print):
        self.dest, self.repo, self.tag, self.log = dest, repo, tag, log
        self.tried: set[str] = set()
        self.lock = threading.Lock()
        self.one_at_a_time = threading.Semaphore(1)

    def wanted(self, level: str) -> bool:
        with self.lock:
            if level in self.tried or not LEVEL_RE.match(level):
                return False
            self.tried.add(level)
            return True

    def fetch(self, level: str) -> str | None:
        """Download <level>.tmap into dest; returns its path, or None."""
        gh = shutil.which("gh")
        if not gh:
            self.log("satellite maps: install GitHub CLI and run `gh auth login` to download them")
            return None
        os.makedirs(self.dest, exist_ok=True)
        name = level + TMAP_EXT
        with self.one_at_a_time, tempfile.TemporaryDirectory(dir=self.dest) as tmp:
            self.log(f"satellite map {level}: downloading")
            try:
                r = subprocess.run([gh, "release", "download", self.tag, "--repo", self.repo, "--pattern", name,
                                    "--dir", tmp], capture_output=True, text=True, timeout=TIMEOUT_S, env=_gh_env())
                got = os.path.join(tmp, name)
                if r.returncode or not os.path.isfile(got):
                    self.log(f"satellite map {level}: not available ({(r.stderr or '').strip()[:120]})")
                    return None
                if TiledPack(got).meta.get("levelId") != level:
                    raise SatelliteError("wrong_level")
                final = os.path.join(self.dest, name)
                os.replace(got, final)
            except (OSError, subprocess.SubprocessError, SatelliteError) as e:
                self.log(f"satellite map {level}: download failed ({e!r})")
                return None
        self.log(f"satellite map {level}: downloaded")
        return final
