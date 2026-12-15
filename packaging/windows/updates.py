"""Check the public GitHub releases for a newer build (no account or GitHub CLI needed)."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from trailnav import update_info
from trailnav.config import data_dir

APP = "SnowrunnerMinimapCompanion"
REPOSITORY = "mjoelge/snowrunner-minimap-companion"
RELEASES = f"https://github.com/{REPOSITORY}/releases"
WINDOWS = sys.platform == "win32"
EXE = APP + (".exe" if WINDOWS else "")
ASSET = APP + ("-windows.zip" if WINDOWS else "-linux.tar.gz")


def version(tag):
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    return tuple(map(int, match.groups())) if match else ()


def child_env():
    env = os.environ.copy()
    if sys.platform.startswith("linux"):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = original
    return env


def fetch_latest():
    """The newest release as GitHub's API describes it (unauthenticated: the repository is public)."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPOSITORY}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": APP})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def download(url, path):
    """Save a release asset and return its SHA-256."""
    if not url.startswith(f"https://github.com/{REPOSITORY}/releases/download/"):
        raise RuntimeError("Unexpected download address for the release.")
    digest = hashlib.sha256()
    request = urllib.request.Request(url, headers={"User-Agent": APP})
    with urllib.request.urlopen(request, timeout=60) as response, open(path, "wb") as out:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def prune(root, keep=2):
    """Delete older auto-updated builds, keeping the newest `keep` (the new one and the one before it)."""
    builds = sorted((d for d in Path(root).iterdir() if d.is_dir() and version(d.name)),
                    key=lambda d: version(d.name), reverse=True)
    for old in builds[keep:]:
        shutil.rmtree(old, ignore_errors=True)


def install(tag, asset):
    digest = asset.get("digest")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
        raise RuntimeError("GitHub did not provide a SHA-256 digest for the release.")
    root = Path(data_dir()) / "updates"
    root.mkdir(exist_ok=True)
    target = root / tag
    executable = target / APP / EXE
    if executable.is_file():
        return executable

    with tempfile.TemporaryDirectory(dir=root) as temp:
        temp = Path(temp)
        archive = temp / ASSET
        checksum = download(asset["browser_download_url"], archive)
        if digest != f"sha256:{checksum}":
            raise RuntimeError("The downloaded package failed SHA-256 verification.")
        unpacked = temp / "unpacked"
        unpacked.mkdir()
        if WINDOWS:
            with zipfile.ZipFile(archive) as package:
                package.extractall(unpacked)
        else:
            with tarfile.open(archive) as package:
                package.extractall(unpacked, filter="data")
        candidate = unpacked / APP / EXE
        if not candidate.is_file():
            raise RuntimeError("The downloaded package does not contain the app.")
        if not WINDOWS:
            candidate.chmod(candidate.stat().st_mode | 0o111)
        try:
            unpacked.rename(target)
        except OSError:
            if not executable.is_file():
                raise
    prune(root)
    return executable


def check(install_on_start, args):
    """Return true when a newer app has been launched in place of this one."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        build = Path(sys._MEIPASS, "release-version.txt").read_text(encoding="utf-8-sig").strip()
        if not version(build):
            return False
        release = fetch_latest()
        tag = release["tag_name"]
        asset = next((a for a in release["assets"] if a["name"] == ASSET and a["state"] == "uploaded"), None)
        if not asset or version(tag) <= version(build):
            return False
        update_info.set_available(tag, f"{RELEASES}/tag/{tag}")
        print(f"Update available: {tag} — {RELEASES}/tag/{tag}", flush=True)
        if not install_on_start:
            print("Start the companion with --auto-update to download and run the update.", flush=True)
            return False
        executable = install(tag, asset)
        env = child_env()
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        subprocess.Popen([str(executable), *args, "--auto-update"], env=env)
        return True
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError,
            tarfile.TarError, zipfile.BadZipFile) as error:
        print(f"Update check skipped: {error}", flush=True)
        return False
