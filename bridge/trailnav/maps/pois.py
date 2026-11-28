"""Map markers (garages, fuel, gateways, tasks, ...) from a level's [scene]/data_for_ssl.bin.

Record layout observed on build 26218478 (independently decoded; a community project reports the same
area of the file):
  f32 x, f32 z, f32 dir_x, f32 dir_z, f32 (-1.0),
  u16 len, ident\\0, u16 len, <icon>Img30\\0 (or 40), u16 len, <icon>Img\\0, u16 len, name_key\\0, ...
All strings are length-prefixed including the terminating NUL. Coordinates are raw game x/z.
"""
from __future__ import annotations

import math
import re
import struct

_REC = re.compile(rb"([\x03-\xff])\x00([A-Za-z0-9_]{2,120})\x00([\x05-\x60])\x00([A-Za-z]{2,60}Img(?:30|40))\x00")

# icon base name -> (category, label used when no proper name exists)
# icon base name (observed across levels) -> (category, fallback label)
CATEGORIES = {
    "garage": ("garage", "Garage"),
    "fuelStation": ("fuel", "Fuel station"),
    "serviceHub": ("service", "Service hub"),
    "resupply": ("service", "Resupply"),
    "gateway": ("gateway", "Gateway"),
    "watchTower": ("watchtower", "Watchtower"),
    "trailerShop": ("trailer_store", "Trailer store"),
    "upgradeCreate": ("upgrade", "Upgrade"),
    "task": ("task", "Task"),
    "taskSub": ("task", "Task step"),
    "contest": ("contest", "Contest"),
    "troubleVehicle": ("task", "Stuck vehicle"),
    "troubleAltVehicle": ("task", "Stuck vehicle"),
    "constructionCargo": ("task", "Construction"),
    "constructionHardHat": ("task", "Construction"),
    "constructionBlockage": ("task", "Blockage"),
    "constructionWarehouse": ("delivery", "Construction site"),
    "factory": ("delivery", "Factory"),
    "lumberjack": ("delivery", "Lumber mill"),
    "sawmill": ("delivery", "Sawmill"),
    "drillingSite": ("delivery", "Drilling site"),
    "farm": ("delivery", "Farm"),
    "warehouse": ("delivery", "Warehouse"),
}
CATEGORY_ORDER = ["garage", "fuel", "service", "gateway", "watchtower", "trailer_store", "delivery",
                  "upgrade", "task", "contest", "other"]


def _lp(b: bytes, p: int) -> tuple[str | None, int]:
    if p + 2 > len(b):
        return None, p
    n = struct.unpack_from("<H", b, p)[0]
    if not 1 <= n <= 200 or p + 2 + n > len(b) or b[p + 1 + n] != 0:
        return None, p
    return b[p + 2:p + 1 + n].decode("ascii", "replace"), p + 2 + n


def parse_markers(data: bytes, limit_m: float = 5000.0) -> list[dict]:
    out, seen = [], set()
    for m in _REC.finditer(data):
        ident, icon30 = m.group(2), m.group(4)
        if m.group(1)[0] != len(ident) + 1 or m.group(3)[0] != len(icon30) + 1:
            continue
        st = m.start()
        if st < 20:
            continue
        x, z = struct.unpack_from("<2f", data, st - 20)
        if not (math.isfinite(x) and math.isfinite(z) and abs(x) < limit_m and abs(z) < limit_m):
            continue
        icon, p = _lp(data, m.end())
        key, _ = _lp(data, p) if icon else (None, p)
        if not icon:
            continue
        ident_s = ident.decode()
        if ident_s in seen:
            continue
        seen.add(ident_s)
        base = re.sub(r"Img(30|40)?$", "", icon)
        cat, label = CATEGORIES.get(base, ("other", base))
        out.append({"id": ident_s, "icon": base, "category": cat, "defaultLabel": label,
                    "nameKey": key or "", "x": float(x), "z": float(z)})
    return out


def string_table(txt: str) -> dict[str, str]:
    return {k: v for k, v in re.findall(r'^﻿?([A-Za-z0-9_]+)\s+"([^"]{0,120})"', txt, re.M)}


def name_for(marker: dict, strings: dict[str, str]) -> str:
    for k in (marker["nameKey"], marker["nameKey"].upper(), marker["id"] + "_NAME", marker["id"]):
        if k and k in strings and strings[k].strip():
            return re.sub(r"<[^>]*>", "", strings[k]).strip()
    return marker["defaultLabel"]
