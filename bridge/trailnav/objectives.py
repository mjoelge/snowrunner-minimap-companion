"""Tasks, contracts and contests: definitions from the player's own install, progress from their own save.

Read-only. Nothing is copied into the project:
  initial.pak / initial.cache_block   the game's compiled config resources (observed on build 26218478):
      "1SER" header, u32 count at 0x45 (2000), u8, then `count` u32-length-prefixed names, u8, u64 offsets[count],
      u8, u32 sizes[count] (+ padding); offsets are relative to the start of the resource data, which ends the file.
      Resources are plain text "key   =   value" tables. Each map has "<map>_objects.sso" with its
      tasksSettings / contractsSettings / contestSettings; older maps reference one resource per objective
      ("ID = { __type = "Us01_01LandslideTsk" }" -> "<ps>:us_01_01_landslide_tsk.sso").
  level_<map>.pak / [scene]/data_for_ssl.bin   zone positions (same record layout as the map markers in pois.py).
  [strings]/strings_english.str   titles, briefings and step texts (keys referenced by the objectives).
  CompleteSave*.cfg (Steam cloud folder)   progress: finishedObjs, objectiveStates, discoveredObjectives, ...
Untrusted input: every size and offset is bounds-checked; parse failures drop the single objective.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import threading
import time
from pathlib import Path

from .maps.extract import Pak, PakError

KINDS = {"TaskSettings": "task", "ContractSettings": "contract", "ContestSettings": "contest"}
MAX_RESOURCES = 20000
MAX_TEXT = 4 << 20


# ------------------------------------------------------------------ cache block index
def cache_resources(data: bytes) -> dict[str, tuple[int, int]]:
    """name -> (start, end) byte range inside the cache block. Empty if the layout isn't the one we know."""
    if data[:4] != b"1SER" or len(data) < 0x4e:
        return {}
    count = struct.unpack_from("<I", data, 0x45)[0]
    if not 0 < count <= MAX_RESOURCES:
        return {}
    p, names = 0x4e, []
    for _ in range(count):
        if p + 4 > len(data):
            return {}
        n = struct.unpack_from("<I", data, p)[0]
        if not 0 < n < 512 or p + 4 + n > len(data):
            return {}
        names.append(data[p + 4:p + 4 + n].decode("ascii", "replace"))
        p += 4 + n
    p += 1
    if p + 8 * count + 1 + 4 * count > len(data):
        return {}
    offs = struct.unpack_from(f"<{count}Q", data, p)
    sizes = struct.unpack_from(f"<{count}I", data, p + 8 * count + 1)
    base = len(data) - (offs[-1] + sizes[-1])
    if base < p + 12 * count or any(offs[i] + sizes[i] > offs[i + 1] for i in range(count - 1)):
        return {}
    return {nm: (base + o, base + o + s) for nm, o, s in zip(names, offs, sizes)}


# ------------------------------------------------------------------ text config parser
_TOK = re.compile(r'\s*(?:([{}\[\]=,])|"((?:[^"\\]|\\.)*)"|([A-Za-z0-9_.+\-]+))')


def parse_config(text: str):
    """Parse one "key   =   value" table (the whole resource is an implicit table)."""
    toks = []
    pos = 0
    while True:
        m = _TOK.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise ValueError(f"bad token at {pos}")
            break
        toks.append((m.group(1), m.group(2), m.group(3)))
        pos = m.end()
    toks.append(("}", None, None))
    i = 0

    def value(depth):
        nonlocal i
        if depth > 64:
            raise ValueError("too deep")
        p, s, w = toks[i]
        i += 1
        if p == "{":
            return table(depth + 1)
        if p == "[":
            out = []
            while toks[i][0] != "]":
                out.append(value(depth + 1))
                if toks[i][0] == ",":
                    i += 1
            i += 1
            return out
        if s is not None:
            return s
        if w is None:
            raise ValueError("unexpected punctuation")
        if w in ("True", "False"):
            return w == "True"
        for conv in (int, float):
            try:
                return conv(w)
            except ValueError:
                pass
        return w

    def table(depth):
        nonlocal i
        out = {}
        while toks[i][0] != "}":
            key = toks[i][2] if toks[i][2] is not None else toks[i][1]
            if key is None or toks[i + 1][0] != "=":
                raise ValueError("expected key =")
            i += 2
            out[key] = value(depth)
            if toks[i][0] == ",":
                i += 1
        i += 1
        return out

    return table(0)


def load_definitions(paks_dir: str) -> dict[str, dict]:
    """objective id -> raw definition (with "kind"), from initial.pak. {} if unavailable."""
    try:
        pak = Pak(os.path.join(paks_dir, "initial.pak"))
        with pak.z:
            data = pak.read("initial.cache_block")
    except (OSError, PakError, KeyError, ValueError):
        return {}
    index = cache_resources(data)

    def resource(name):
        r = index.get(name)
        if not r or r[1] - r[0] > MAX_TEXT:
            return None
        try:
            return parse_config(data[r[0]:r[1]].decode("latin-1"))
        except (ValueError, IndexError, RecursionError):
            return None

    out: dict[str, dict] = {}
    for name, (a, b) in index.items():
        if not name.endswith(".sso") or b - a > MAX_TEXT:
            continue
        head = data[a:b]
        if b"tasksSettings" not in head and b"contractsSettings" not in head and b"contestSettings" not in head:
            continue
        root = resource(name)
        if not isinstance(root, dict):
            continue
        for group in ("tasksSettings", "contractsSettings", "contestSettings"):
            table = root.get(group)
            if not isinstance(table, dict):
                continue
            for oid, rec in table.items():
                if not isinstance(rec, dict) or not re.fullmatch(r"[A-Z0-9_]{3,100}", oid):
                    continue
                if rec.get("__type") not in KINDS:        # older maps: one resource per objective
                    rec = resource(f"<ps>:{oid.lower()}.sso")
                if isinstance(rec, dict) and rec.get("__type") in KINDS and isinstance(rec.get("stages"), list):
                    out.setdefault(oid, dict(rec, kind=KINDS[rec["__type"]]))
    return out


# ------------------------------------------------------------------ strings and zones
_STR = re.compile(r'^﻿?"?([A-Za-z0-9_ .\-]+?)"?[ \t]+"(.*)"[ \t]*\r?$', re.M)


def full_strings(txt: str) -> dict[str, list[str]]:
    """Whole string table (untruncated); literal \\n becomes a newline. A key can occur more than once (a zone
    and the objective named after it): all values are kept in file order."""
    out: dict[str, list[str]] = {}
    for k, v in _STR.findall(txt):
        out.setdefault(k, []).append(v.replace("\\n", "\n").replace('\\"', '"'))
    return out


_ZONE = re.compile(rb"\x00\x00\x80\xbf([\x02-\xc8])\x00([A-Za-z0-9_]+)\x00")


def parse_zones(data: bytes, limit_m: float = 5000.0) -> dict[str, tuple[float, float]]:
    """zone id -> raw (x, z) for every zone record in a level's data_for_ssl.bin."""
    out = {}
    for m in _ZONE.finditer(data):
        if m.group(1)[0] != len(m.group(2)) + 1 or m.start() < 16:
            continue
        x, z = struct.unpack_from("<2f", data, m.start() - 16)
        if math.isfinite(x) and math.isfinite(z) and abs(x) < limit_m and abs(z) < limit_m:
            out.setdefault(m.group(2).decode(), (float(x), float(z)))
    return out


def _snake(camel: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", camel).upper()


def _gzone(v) -> tuple[str, str] | None:
    """"level_x || ZONE" (possibly wrapped in {globalZoneId: ...}) -> (level, zone)."""
    if isinstance(v, dict):
        v = v.get("globalZoneId")
        if isinstance(v, dict):
            v = v.get("globalZoneId")
    if isinstance(v, str) and "||" in v:
        lv, zn = (s.strip() for s in v.split("||", 1))
        if lv and zn:
            return lv, zn
    return None


def _walk_zones(obj):
    if isinstance(obj, dict):
        z = _gzone(obj)
        if z:
            yield z
        for v in obj.values():
            yield from _walk_zones(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_zones(v)


UNLOCKS = {
    "ZonePropertyFuelStation": "Fuel station", "ZonePropertyGarageEntrance": "Garage",
    "ZonePropertyTrailerAttach": "Trailer store", "ZonePropertyGateway": "Gateway",
    "ZonePropertyWatchpoint": "Watchtower", "ZonePropertyCargoLoading": "Cargo loading",
    "ZonePropertyCargoLoadingAlwaysVisible": "Cargo loading", "ZonePropertyManualLoading": "Cargo loading",
    "ZonePropertyResupplyRepairParts": "Repair parts", "ZonePropertyAutoRepairAndRestore": "Service hub",
    "ZonePropertyWaterStation": "Water station", "ZonePropertyEnergy": "Power",
    "ZonePropertyStorehouseCraft": "Production",
}


class Catalog:
    """Normalised objectives per map, built lazily from the install."""

    def __init__(self, paks_dir: str | None, level_paks: dict[str, str], strings: dict[str, list[str]],
                 names: dict[str, str] | None = None):
        self.paks_dir, self.level_paks, self.S, self.names = paks_dir, level_paks, strings, names or {}
        self.lower = {k.lower(): v for k, v in strings.items()}
        self.defs: dict[str, dict] | None = None
        self.levels: dict[str, list[dict]] = {}
        self.zones: dict[str, dict[str, tuple[float, float]]] = {}
        self.lock = threading.Lock()

    def text(self, key, first: bool = False) -> str:
        """Display string for a key ("" if none). Objective titles use the last definition, zones the first."""
        if not isinstance(key, str) or not key:
            return ""
        v = self.S.get(key) or self.lower.get(key.lower()) or [""]
        return (v[0] if first else v[-1]).strip()

    def level_zones(self, level: str) -> dict[str, tuple[float, float]]:
        if level not in self.zones:
            zones = {}
            path = self.level_paks.get(level)
            if path:
                try:
                    pak = Pak(path)
                    with pak.z:
                        zones = parse_zones(pak.read("[scene]/data_for_ssl.bin"))
                except (OSError, PakError, KeyError, ValueError):
                    zones = {}
            self.zones[level] = zones
        return self.zones[level]

    def _place(self, gz, to_public):
        if not gz:
            return None
        lv, zn = gz
        out = {"level": lv, "zone": zn, "name": self.text(zn, first=True),
               "levelName": self.names.get(lv) or self.names.get(re.sub(r"_(new|crop)$", "", lv)) or lv}
        xz = self.level_zones(lv).get(zn)
        if xz:
            (a, b), (c, d) = to_public
            out["eastM"] = round(a * xz[0] + b * xz[1], 1)
            out["northM"] = round(c * xz[0] + d * xz[1], 1)
        return out

    def cargo_name(self, name: str) -> str:
        base = name[5:] if name.startswith("Cargo") else name
        return self.text(f"UI_CARGO_{_snake(base)}_NAME") or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)

    def normalise(self, oid: str, raw: dict, to_public) -> dict | None:
        zones = list(_walk_zones(raw))
        giver = _gzone(raw.get("taskGiverZone"))
        level = (giver or (zones[0] if zones else (None, None)))[0]
        if not level:
            return None
        stages = []
        for st in raw.get("stages") or []:
            if not isinstance(st, dict):
                continue
            steps = []
            pickups = [self._place(_gzone(sp.get("zone")), to_public)
                       for sp in st.get("spawnCargoOnStageActive") or [] if isinstance(sp, dict)]
            pickups = [p for p in pickups if p]
            acts = st.get("actions") if isinstance(st.get("actions"), dict) else {}
            for z in acts.get("zoneToFill") or []:
                if not isinstance(z, dict):
                    continue
                cargo = z.get("cargo") if isinstance(z.get("cargo"), dict) else {}
                steps.append({"type": "deliver", "text": self.text(z.get("uiDesc")),
                              "cargo": self.cargo_name(str(cargo.get("name", ""))), "cargoId": cargo.get("name"),
                              "count": cargo.get("count") if isinstance(cargo.get("count"), int) else 1,
                              "target": self._place(_gzone(z.get("globalZoneId")), to_public)})
            va = st.get("visitAllZones")
            for z in (va.get("zones") if isinstance(va, dict) else None) or []:
                if isinstance(z, dict):
                    steps.append({"type": "visit", "text": self.text(z.get("uiDesc")),
                                  "target": self._place(_gzone(z.get("globalZoneId")), to_public)})
            for t in st.get("truckDelivery") or []:
                if isinstance(t, dict):
                    steps.append({"type": "truck", "text": self.text(t.get("uiDesc")),
                                  "truck": self.text(t.get("truckUiName")), "truckId": t.get("truckId"),
                                  "target": self._place(_gzone(t.get("globalZoneDeliveryId")), to_public)})
            for t in st.get("repairTruck") or []:
                if isinstance(t, dict):
                    steps.append({"type": "repair", "text": self.text(t.get("uiDesc")),
                                  "truck": self.text(t.get("truckUiName")), "truckId": t.get("truckId")})
            for key in ("farmingInfo", "livingAreaInfo", "makeActionInZone", "changeTruck"):
                if st.get(key) and not (isinstance(st[key], dict) and st[key].get("__type") == "null"):
                    z = next(_walk_zones(st[key]), None)
                    steps.append({"type": "other", "text": self.text(st.get("uiDesc")) or "Special objective",
                                  "target": self._place(z, to_public)})
            if not steps and isinstance(acts.get("sslModule"), (dict, str)):
                steps.append({"type": "other", "text": self.text(st.get("uiDesc")) or "Special objective"})
            stages.append({"text": self.text(st.get("uiDesc")), "steps": steps, "pickups": pickups})
        rewards = raw.get("rewards") if isinstance(raw.get("rewards"), dict) else {}
        rw = {"money": 0, "xp": 0, "unlocks": [], "medals": []}
        for k, v in rewards.items():
            if not isinstance(v, dict):
                continue
            if k.startswith("ObjectiveRewardMoney"):
                rw["money"] += int(v.get("amount") or 0)
            elif k.startswith("ObjectiveRewardExperience"):
                rw["xp"] += int(v.get("amount") or 0)
            elif k.startswith("ObjectiveRewardOpenZoneProperties") or k.startswith("ObjectiveRewardUpdateZoneProperties"):
                zs = (v.get("zoneSettings") or {}).get("ZonePropertiesSettingsObjectiveReward") or {}
                for prop in (zs.get("props") or {}):
                    label = UNLOCKS.get(prop)
                    where = self.text(zs.get("zoneId"), first=True)
                    if label:
                        rw["unlocks"].append(f"{label}: {where}" if where and where.lower() != label.lower() else label)
            elif k.startswith("ObjectiveRewardsUpgradeGarage"):
                rw["unlocks"].append("Garage upgrade")
            elif k == "ContestRewards":
                for medal, r in ((v.get("timeSettings") or {}).items()):
                    if isinstance(r, dict):
                        rw["medals"].append({"medal": medal.lower(), "timeLimitS": r.get("timeLimit") or 0,
                                             "money": r.get("money") or 0, "xp": r.get("xp") or 0})
        fail = raw.get("failReasons") if isinstance(raw.get("failReasons"), dict) else {}
        truck = raw.get("recommendedTruck")
        return {
            "id": oid, "kind": raw["kind"], "level": level,
            "title": self.text(oid) or self.text(oid + "_NAME") or oid.replace("_", " ").title(),
            "text": self.text(raw.get("uiDesc")), "doneText": self.text(raw.get("description")),
            "employer": self.text(f"UI_CONTRACT_GIVER_COMPANY_{raw.get('employer')}") if raw.get("employer") else "",
            "giver": self._place(giver, to_public),
            "givers": [giver[1]] + [g for g in raw.get("additionalTaskGivers") or [] if isinstance(g, str)] if giver else [],
            "recommended": self.text(f"UI_HUD_RECOMMENDED_TRUCK_{truck}") if truck and truck != "NONE" else "",
            "requiredRank": raw.get("requiredRank") if isinstance(raw.get("requiredRank"), int) else None,
            "maxDamagePct": (fail.get("DamageFailReason") or {}).get("maxDamage"),
            "blockers": [b for b in raw.get("blockerObjectives") or [] if isinstance(b, str)],
            "repeatable": bool(raw.get("isRepeatable")),
            "rewards": rw, "stages": stages,
        }

    def for_level(self, level: str, to_public) -> list[dict]:
        with self.lock:
            if self.defs is None:
                t0 = time.monotonic()
                self.defs = load_definitions(self.paks_dir) if self.paks_dir else {}
                print(f"Objectives: {len(self.defs)} definitions read in {time.monotonic() - t0:.1f}s", flush=True)
            if level not in self.levels:
                out = []
                for oid, raw in self.defs.items():
                    if f'"{level} ||' not in json.dumps(raw):
                        continue
                    try:
                        o = self.normalise(oid, raw, to_public)
                    except (TypeError, ValueError, AttributeError):
                        o = None
                    if o and o["level"] == level:
                        out.append(o)
                titles = {o["id"]: o["title"] for o in out}
                for o in out:
                    o["blockers"] = [{"id": b, "title": titles.get(b) or self.text(b) or b} for b in o["blockers"]]
                self.levels[level] = out
            return self.levels[level]


# ------------------------------------------------------------------ progress from the save
class SaveProgress:
    """The active save's objective state, re-read when the files change (checked at most every 2 s)."""

    def __init__(self, save_dir: Path | None):
        self.directory = save_dir
        self.key = None
        self.next_check = 0.0
        self.revision = "none"
        self.finished: set[str] = set()
        self.discovered: set[str] = set()
        self.states: dict[str, dict] = {}
        self.tracked = ""

    def refresh(self):
        now = time.monotonic()
        if not self.directory or now < self.next_check:
            return
        self.next_check = now + 2
        try:
            paths = sorted(self.directory.glob("CompleteSave*.cfg"))
            profile = self.directory / "user_profile.cfg"
            key = [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in [profile, *paths]]
            if key == self.key:
                return

            def load(path):
                if path.stat().st_size > 64 << 20:
                    raise ValueError("save too large")
                return json.loads(path.read_bytes().rstrip(b"\x00"))
            active = load(profile)["UserProfile"]["lastSaves"]
            save, = [v["SslValue"] for path in paths for k, v in load(path).items()
                     if k.startswith("CompleteSave") and isinstance(v, dict) and v.get("SslValue", {}).get("saveId") == active]
            self.finished = {str(i) for i in save.get("finishedObjs") or []}
            self.discovered = {str(i) for i in (save.get("discoveredObjectives") or []) + (save.get("viewedUnactivatedObjectives") or [])}
            self.states = {k: v for k, v in (save.get("objectiveStates") or {}).items() if isinstance(v, dict)}
            self.tracked = save.get("trackedObjective") or ""
            self.revision = hashlib.blake2s(repr(key).encode(), digest_size=8).hexdigest()
            self.key = key
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            self.finished, self.discovered, self.states, self.tracked = set(), set(), {}, ""
            self.key, self.revision = None, "none"


def _step_progress(step: dict, st: dict, used: dict) -> dict:
    """Progress of one step from a stage's saved state: {cur, aim, done}."""
    t = step["type"]
    if t == "deliver":
        acts = st.get("cargoDeliveryActions") or []
        i = used.setdefault("deliver", 0)
        cand = [a for a in acts[i:] if (a.get("cargoState") or {}).get("type") == step.get("cargoId")] or acts[i:i + 1]
        if cand:
            used["deliver"] = acts.index(cand[0]) + 1
            cs = cand[0].get("cargoState") or {}
            cur, aim = int(cs.get("curValue") or 0), int(cs.get("aimValue") or step.get("count") or 1)
            return {"cur": min(cur, aim), "aim": aim, "done": cur >= aim}
    elif t == "visit":
        zs = ((st.get("visitAllZonesState") or {}).get("zoneStates")) or []
        zone = (step.get("target") or {}).get("zone")
        for z in zs:
            if z.get("zone") == zone:
                return {"done": bool(z.get("isVisited"))}
    elif t == "truck":
        for z in st.get("truckDeliveryStates") or []:
            if z.get("truckId") == step.get("truckId") or len(st.get("truckDeliveryStates")) == 1:
                return {"done": bool(z.get("isDelivered"))}
    elif t == "repair":
        for z in st.get("truckRepairStates") or []:
            if z.get("truckId") == step.get("truckId") or len(st.get("truckRepairStates")) == 1:
                return {"done": bool(z.get("isRepaired")) and bool(z.get("isRefueled")),
                        "repaired": bool(z.get("isRepaired")), "refueled": bool(z.get("isRefueled"))}
    return {"done": False}


def objective_status(o: dict, prog: SaveProgress | None, seen: bool = False) -> dict:
    """status: done | active | available | locked | undiscovered | unknown.

    With the player's own save, discovery comes from the save (as for the map markers). Without it (someone else's
    session) the status is unknown; objectives that don't start in explored land (`seen`) count as undiscovered.
    Contracts are always listed, as in the game's Contracts menu."""
    if prog is None:
        return {"status": "unknown" if seen or o["kind"] == "contract" else "undiscovered"}
    oid = o["id"]
    st = prog.states.get(oid)
    out = {"trackedInGame": prog.tracked == oid}
    if st and not st.get("isFinished"):
        stages_state = st.get("stagesState") or []
        progress, current = [], None
        for i, stage in enumerate(o["stages"]):
            ss = stages_state[i] if i < len(stages_state) and isinstance(stages_state[i], dict) else {}
            used: dict = {}
            p = [_step_progress(s, ss, used) for s in stage["steps"]]
            progress.append(p)
            if current is None and not all(x["done"] for x in p):
                current = i
        out.update(status="active", stage=current if current is not None else max(0, len(o["stages"]) - 1),
                   progress=progress)
        return out
    if oid in prog.finished:
        out["status"] = "done"
        return out
    if any(b["id"] not in prog.finished for b in o["blockers"]):
        out["status"] = "locked"
        return out
    out["status"] = "available" if (oid in prog.discovered or o["kind"] == "contract") else "undiscovered"
    return out
