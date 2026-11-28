"""Discover the SnowRunner install and its level archives (read-only, no hardcoded library path)."""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass

APP_ID = "1465360"
LEVEL_PAK_RE = re.compile(r"^(level_[a-z0-9_]+)\.pak$")


@dataclass
class Install:
    root: str
    paks_dir: str
    store: str


def steam_roots() -> list[str]:
    """Steam installation folders on this machine (Linux, Flatpak, Windows registry + default)."""
    homes = [os.path.expanduser(p) for p in ("~/.local/share/Steam", "~/.steam/steam",
                                             "~/.var/app/com.valvesoftware.Steam/.local/share/Steam")]
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                homes.insert(0, os.path.normpath(winreg.QueryValueEx(k, "SteamPath")[0]))
        except OSError:
            pass
        homes += [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
    out = []
    for h in homes:
        if os.path.isdir(h) and h not in out:
            out.append(h)
    return out


def save_dir(steam_id: str | None) -> str | None:
    """The game's save folder: Steam cloud folder of this account, else (Epic / other stores on Windows) the
    newest Documents/My Games/SnowRunner/base/storage/<id> folder holding a CompleteSave."""
    if steam_id:
        for root in steam_roots():
            d = os.path.join(root, "userdata", str(int(steam_id) & 0xFFFFFFFF), APP_ID, "remote")
            if os.path.isdir(d):
                return d
    if os.name == "nt":
        base = os.path.join(os.path.expanduser("~"), "Documents", "My Games", "SnowRunner", "base", "storage")
        cands = [os.path.dirname(p) for p in glob.glob(os.path.join(base, "*", "CompleteSave*"))]
        if cands:
            return max(cands, key=os.path.getmtime)
    return None


def _steam_libraries() -> list[str]:
    homes = steam_roots()
    libs = []
    for h in homes:
        vdf = os.path.join(h, "steamapps", "libraryfolders.vdf")
        if os.path.exists(vdf):
            for m in re.finditer(r'"path"\s+"([^"]+)"', open(vdf, encoding="utf-8", errors="replace").read()):
                libs.append(m.group(1).replace("\\\\", "\\"))
    out = []
    for p in libs:
        if p not in out:
            out.append(p)
    return out


def find_install(override: str | None = None) -> Install | None:
    override = override or os.environ.get("TRAILNAV_GAME_DIR")
    cands = []
    if override:
        cands.append((override, "override"))
    for lib in _steam_libraries():
        cands.append((os.path.join(lib, "steamapps", "common", "SnowRunner"), "steam"))
    if os.name == "nt":
        for drive in "CDEFG":
            cands.append((rf"{drive}:\Program Files\Epic Games\SnowRunner", "epic"))
    for root, store in cands:
        for paks in (os.path.join(root, "preload", "paks", "client"),
                     os.path.join(root, "en_us", "preload", "paks", "client")):
            if os.path.isdir(paks):
                return Install(root, paks, store)
    return None


def level_paks(inst: Install) -> dict[str, str]:
    out = {}
    for p in glob.glob(os.path.join(inst.paks_dir, "level_*.pak")):
        m = LEVEL_PAK_RE.match(os.path.basename(p))
        if m:
            out[m.group(1)] = p
    return dict(sorted(out.items()))


_NAME_RE = re.compile(r'^﻿?(?:level_)?([A-Za-z]{2}_\d{2}_\d{2}[a-z0-9_]*?)_NAME\s+"([^"]{1,80})"', re.M)


def strings_text(inst: Install) -> str:
    """The game's English string table (read-only), or '' if unavailable."""
    from .extract import Pak, PakError
    try:
        pak = Pak(os.path.join(inst.paks_dir, "initial.pak"))
        return pak.read("[strings]/strings_english.str").decode("utf-16-le", "ignore")
    except (OSError, PakError, KeyError, ValueError):
        return ""


def level_names(inst: Install, txt: str | None = None) -> dict[str, str]:
    """levelId -> English display name from the game's string table. Empty on failure."""
    txt = strings_text(inst) if txt is None else txt
    out = {}
    for key, name in _NAME_RE.findall(txt):
        out.setdefault("level_" + key.lower(), name)
    return out
