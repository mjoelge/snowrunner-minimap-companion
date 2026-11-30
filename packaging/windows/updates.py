"""Check private GitHub releases using the user's locally authenticated GitHub CLI."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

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


def gh(*args, timeout=15):
    exe = shutil.which("gh")
    if not exe:
        raise RuntimeError("Install GitHub CLI and run gh auth login to check for updates.")
    env = child_env()
    env["GH_PROMPT_DISABLED"] = "1"
    result = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, env=env)
    if result.returncode:
        raise RuntimeError(f"Check that gh auth login has access to {REPOSITORY}.")
    return result.stdout


def install(tag, digest):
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
        gh("release", "download", tag, "--repo", REPOSITORY, "--pattern", ASSET,
           "--dir", str(temp), timeout=300)
        with archive.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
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
    return executable


def check(install_on_start, args):
    """Return true when a newer app has been launched in place of this one."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        build = Path(sys._MEIPASS, "release-version.txt").read_text(encoding="utf-8-sig").strip()
        if not version(build):
            return False
        release = json.loads(gh("api", f"repos/{REPOSITORY}/releases/latest"))
        tag = release["tag_name"]
        asset = next((a for a in release["assets"] if a["name"] == ASSET and a["state"] == "uploaded"), None)
        if not asset or version(tag) <= version(build):
            return False
        print(f"Update available: {tag} — {RELEASES}/tag/{tag}", flush=True)
        if not install_on_start:
            print("Start the companion with --auto-update to download and run the update.", flush=True)
            return False
        executable = install(tag, asset.get("digest"))
        env = child_env()
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        subprocess.Popen([str(executable), *args, "--auto-update"], env=env)
        return True
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError,
            tarfile.TarError, zipfile.BadZipFile) as error:
        print(f"Update check skipped: {error}", flush=True)
        return False
