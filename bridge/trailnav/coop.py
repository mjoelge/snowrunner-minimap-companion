"""Co-op check: run on both players' PCs during the same session and compare the two reports (read-only).

It answers what live play can't be tested alone:
  * do both players' games hold the same session ID (needed to pair their companions automatically)?
  * are the other player's truck, trailers and cargo recognised?
Session IDs are only ever shown as a short fingerprint (a hash); nothing is sent anywhere.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import time

from .config import data_dir
from .telemetry.game import GameReader
from .telemetry.procmem import find_game_pids
from .telemetry.session import _MEMBER

_UUID = rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
SESSION_KEYS = {
    "party": re.compile(rb'"[pP]artyUid"\s*:\s*"\{?' + _UUID + rb'\}?"'),
    "party-context": re.compile(rb"PARTY_SESSION_ID[^0-9a-f]{0,16}" + _UUID),
    "game-session": re.compile(rb'"gameSessionUid"\s*:\s*"\{?' + _UUID + rb'\}?"'),
}
TOW_M = 16.0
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
