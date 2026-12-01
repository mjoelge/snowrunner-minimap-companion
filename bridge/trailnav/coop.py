"""Co-op check: run on both players' PCs during the same session and compare the two reports (read-only).

It answers what live play can't be tested alone:
  * do both players' games hold the same session ID (needed to pair their companions automatically)?
  * are the other player's truck, trailers and cargo recognised?
  * does the game pass each player's route points to the other (so pings and waypoints could be shared through the
    game itself, read-only)?
Session IDs are only ever shown as a short fingerprint (a hash); nothing is sent anywhere.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import struct
import time

import numpy as np

from .config import data_dir
from .telemetry.game import MAP_UNIT_M, ROUTE_CLS_OFF, ROUTE_VEC_OFF, GameReader, to_public
from .telemetry.procmem import find_game_pids
from .telemetry.session import _MEMBER

_UUID = rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
SESSION_KEYS = {
    "party": re.compile(rb'"[pP]artyUid"\s*:\s*"\{?' + _UUID + rb'\}?"'),
    "party-context": re.compile(rb"PARTY_SESSION_ID[^0-9a-f]{0,16}" + _UUID),
    "game-session": re.compile(rb'"gameSessionUid"\s*:\s*"\{?' + _UUID + rb'\}?"'),
}
TOW_M = 16.0
MAP_REACH_M = 1200.0          # route points lie on the map (no level is wider than this from its centre)
MATCH_M = 1.5
CHUNK = 1 << 24


def fingerprint(value: str) -> str:
    return hashlib.sha256(b"trailnav-coop:" + value.lower().encode()).hexdigest()[:8]


def scan_session(proc, budget_s: float = 90.0) -> tuple[dict[str, dict[str, int]], set[str]]:
    """({key: {fingerprint: occurrences}}, remote-or-local member nicknames) from the game's memory."""
    found: dict[str, dict[str, int]] = {k: {} for k in SESSION_KEYS}
    names: set[str] = set()
    t0 = time.monotonic()
    for r in proc.regions():
        if not r.perms.startswith("rw") or r.end - r.start > 1 << 30:
            continue
        for a in range(r.start, r.end, CHUNK):
            if time.monotonic() - t0 > budget_s:
                return found, names
            b = proc.read_partial(a, min(CHUNK, r.end - a))
            for key, rx in SESSION_KEYS.items():
                for m in rx.finditer(b):
                    f = fingerprint(m.group(1).decode())
                    found[key][f] = found[key].get(f, 0) + 1
            for m in _MEMBER.finditer(b):
                names.add(m.group(2).decode("utf-8", "replace"))
    return found, names


def vehicle_lines(raw: dict, kinds: dict[str, str]) -> list[str]:
    """The player-driven trucks, with trailers near them and cargo."""
    out = []
    vehicles = raw.get("vehicles") or []
    for v in vehicles:
        if not (v["local"] or v["driven"]):
            continue
        who = "you" if v["local"] else "other player"
        near = [t for t in vehicles if kinds.get(t.get("model") or "") == "trailer"
                and math.dist(t["pos"], v["pos"]) < TOW_M]
        out.append(f"  {who}: {v.get('model') or 'unknown truck'}, cargo on truck: {len(v.get('cargo') or [])}")
        for t in near:
            out.append(f"     trailer near it: {t.get('model') or 'unknown'} "
                       f"({math.dist(t['pos'], v['pos']):.1f} m, cargo {len(t.get('cargo') or [])})")
    return out


def map_points(proc, cls: int, budget_s: float = 90.0, limit: int = 5000, reach_m: float = MAP_REACH_M) -> list[tuple[int, int]]:
    """Every route-point object (the game's boxed map vector of class `cls`) anywhere in the game, as (east, north)
    metres. The local player's own route is among them; if the other player's points are too, the game shares them."""
    out: set[tuple[int, int]] = set()
    t0 = time.monotonic()
    for r in proc.regions():
        if not r.perms.startswith("rw") or r.end - r.start > 1 << 30:
            continue
        for a in range(r.start, r.end, CHUNK):
            if time.monotonic() - t0 > budget_s or len(out) >= limit:
                return sorted(out)
            b = proc.read_partial(a, min(CHUNK, r.end - a))
            q = np.frombuffer(b[: len(b) // 8 * 8], "<u8")
            for i in np.nonzero(q == cls)[0].tolist():
                obj = a + 8 * i - ROUTE_CLS_OFF
                head, v = proc.read(obj, 4), proc.read(obj + ROUTE_VEC_OFF, 12)
                if not head or not v or not 0 < struct.unpack("<I", head)[0] < 1 << 16:   # a live reference count
                    continue
                xyz = tuple(c * MAP_UNIT_M for c in struct.unpack("<3f", v))
                if not all(math.isfinite(c) for c in xyz) or max(abs(xyz[0]), abs(xyz[2])) > reach_m \
                        or abs(xyz[0]) + abs(xyz[2]) < 1:
                    continue
                e, n, _, _ = to_public(xyz, (0.0, 0.0, 1.0))
                out.add((round(e), round(n)))
    return sorted(out)


def parse_report(text: str) -> dict:
    out = {"map": None, "mine": [], "held": [], "session": {}}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("map: "):
            out["map"] = s[5:]
        m = re.match(r"(my route point|point in memory): (-?\d+), (-?\d+)$", s)
        if m:
            out["mine" if m[1].startswith("my") else "held"].append((int(m[2]), int(m[3])))
        m = re.match(r"(party|party-context|game-session): (.*)$", s)
        if m:
            out["session"][m[1]] = set(re.findall(r"([0-9a-f]{8}) x", m[2]))
    return out


def compare(a: str, b: str) -> list[str]:
    """What the two players' reports say about each other."""
    ra, rb = parse_report(a), parse_report(b)
    same = ra["map"] is not None and ra["map"] == rb["map"]
    out = ["same map: " + ("yes" if same else f"NO ({ra['map']} / {rb['map']})")]
    for key in SESSION_KEYS:
        shared = ra["session"].get(key, set()) & rb["session"].get(key, set())
        out.append(f"session '{key}' shared by both: {', '.join(sorted(shared)) or 'no'}")
    for label, owner, other in (("A's", ra, rb), ("B's", rb, ra)):
        pts = [p for p in owner["mine"]
               if not any(math.dist(p, q) <= MATCH_M for q in other["mine"])]      # not also the other's own
        seen = [p for p in pts if any(math.dist(p, q) <= MATCH_M for q in other["held"])]
        out.append(f"{label} route points found in the other game's memory: {len(seen)} of {len(pts)}"
                   + ("" if pts else " (add two route points of their own before the check)"))
    return out


def run(inst, paks: dict[str, str], seconds: float = 20.0, out=print) -> str:
    from .vehicle_models import VehicleModels
    report: list[str] = []

    def say(line=""):
        report.append(line)
        out(line)
    say(f"Co-op check, {time.strftime('%Y-%m-%d %H:%M')} (run on both PCs in the same session)")
    if not find_game_pids():
        say("SnowRunner is not running. Start it, join the co-op session and run this again.")
        return "\n".join(report)
    vm = VehicleModels(inst.paks_dir if inst else None)
    r = GameReader(set(paks), log=lambda m: None)
    r.class_meshes, r.class_bodies, r.class_wheels = vm.mesh_classes, vm.body_bones, vm.wheel_points
    status, why = r.attach()
    if not r.attached():
        say(f"Could not read the game: {status} {why}")
        return "\n".join(report)
    say(f"game build: {r.build}")
    raw = {}
    t_end = time.monotonic() + seconds
    while time.monotonic() < t_end:
        if r.tc_slot is None or r.level_slot is None:
            r.scan_slots()
        raw = r.raw_sample() if r.tc_slot else {}
        if raw.get("ok") and r.identity_known():
            raw = r.raw_sample()
            break
        time.sleep(2)
    if raw.get("ok"):
        say(f"map: {raw.get('level')}")
        say("trucks:")
        for line in vehicle_lines(raw, vm.kinds()) or ["  (none read)"]:
            say(line)
        pts = raw.get("route")
        say(f"in-game route: {'not found' if pts is None else f'{len(pts)} point(s)'}")
        for p in pts or ():
            e, n, _, _ = to_public(p, (0.0, 0.0, 1.0))
            say(f"  my route point: {round(e)}, {round(n)}")
        if r.route_cls:
            say("searching for route points in the game (about a minute)...")
            held = map_points(r.proc, r.route_cls)
            report.extend(f"  point in memory: {e}, {n}" for e, n in held)    # for the comparison; not printed
            say(f"  {len(held)} map positions held by the game (saved in the report)")
        else:
            say("add two points on the in-game map before running this, so shared routes can be checked")
    else:
        say(f"not driving on a map ({raw.get('reason', 'no data')}); drive on the map and run again")
    say("searching for the session (about a minute)...")
    found, names = scan_session(r.proc)
    say(f"session members seen: {len(names)} ({', '.join(sorted(names)) or 'none'})")
    say("session fingerprints (compare these between the two reports):")
    for key, values in found.items():
        top = sorted(values.items(), key=lambda kv: -kv[1])[:6]
        say(f"  {key}: " + (", ".join(f"{f} x{n}" for f, n in top) or "none"))
    r.detach()
    path = os.path.join(data_dir(), "coop-check.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    say(f"saved to {path}")
    return "\n".join(report)
