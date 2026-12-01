"""Live, read-only SnowRunner telemetry adapter (Swarm engine, MSVC x64 build).

Discovery chain (community-reported, re-verified at runtime on every attach, never trusted blindly):
  * class `.?AVTRUCK_CONTROL@combine@@` located by its RTTI type name in SnowRunner.exe
  * a static pointer slot in the image's writable data points at the TRUCK_CONTROL singleton
  * TRUCK_CONTROL + 0x8  -> currently controlled truck (null in garage / menus)
  * truck object holds a pointer to an `hkpRigidBody` (chassis); found by RTTI, offset cached per truck
  * rigid body + 0x170   -> hkTransform 4x4 float: row0 = truck forward axis, row3 = translation
  * active level: a static object in the image's writable data holds an inline "level_*" string that
    must match an installed level archive name

Raw game axes: x, y (up), z. The game->public mapping is RAW_TO_PUBLIC below
(see docs/coordinate_calibration.md for the live evidence).

Nothing is written to the game. All failures degrade to a status + reason code.
"""
from __future__ import annotations

import bisect
import math
import os
import re
import struct
import threading
import time
import uuid

import numpy as np

from . import pe
from .base import Pose, TelemetryProvider, TelemetryState, norm_heading
from .procmem import EXE_NAME, Process, find_game_pids
from .fog import SessionFog
from .session import SessionNames
from . import vehicle_ident as vid

TRUCK_CONTROL_RTTI = ".?AVTRUCK_CONTROL@combine@@"
RIGID_BODY_RTTI = ".?AVhkpRigidBody@@"
TC_TRUCK_OFF = 0x8
RB_TRANSFORM_OFF = 0x170
# Vehicle list (build 26218478): a static std::vector<truck*> in the image's writable data holds every
# vehicle on the level (trucks and trailers). Validated per element: truck+0x68 -> action whose
# +0x30 points back to the truck. A truck with someone in the cabin has a driver object at +0x2A8
# whose +0x10 points back to the truck (only player-driven trucks have one).
TRUCK_ACTION_OFF, ACTION_TRUCK_OFF = 0x68, 0x30
TRUCK_DRIVER_OFF, DRIVER_TRUCK_OFF = 0x2A8, 0x10
MAX_VEHICLES = 512
# In-game route (build 26218478), from the native route builder at SnowRunner+0x876EC0:
# a native array in the image's writable data: {u64 data*, u32 count, u32 capacity}.
# Slots are 0x18-byte MinimapPointInfo values: {u64 point (ref-counted boxed Vector3d, top byte tags),
# u64 modelHeightBounds (ref-counted or null), u32 type (MinimapPointType NONE/TERRAIN/NAV_MODEL_FRAME)}.
# Slot 0 is the route start (near the truck); slots 1..count-1 are the player's destination points.
# A boxed Vector3d: u32 refcount at +0, class pointer at +0x30, float32 x, y, z at +0x38 in map units
# (world metres / 150).
ROUTE_SLOT = 0x18
ROUTE_VEC_OFF = 0x38
ROUTE_CLS_OFF = 0x30
ROUTE_TYPES = (0, 1, 2)
MAP_UNIT_M = 150.0
MAX_ROUTE = 4096
ROUTE_NEAR_M = 60.0          # slot 0 of the real route lies this close to the driven truck
ROUTE_BAD_S = 10.0           # a route slot that keeps failing this long is searched for again
HANDLE_MASK = 0xFF00_FFFF_FFFF_FFFF   # the game strips bits 48..55 (tag byte) from object handles
USER_TOP = 0x7FFF_FFFF_FFFF
PTR_MASK = 0x0000_FFFF_FFFF_FFFF      # only for display/diagnostics; validation uses HANDLE_MASK


def handle_ptr(h: int) -> int | None:
    """Object pointer of a tagged handle exactly as the game resolves it, or None if implausible."""
    p = h & HANDLE_MASK
    return p if 0x10000 < p < USER_TOP else None


def read_route(proc, slot: int, vec_cls: int | None = None) -> dict | None:
    """Validated snapshot of the route array, or None if `slot` doesn't hold one.
    Returns {"data", "count", "capacity", "cls", "start", "points": [{"addr", "xyz", "type"}...]} for slots 1..n-1
    ("start" is slot 0, the route's start near the truck)."""
    head = proc.read(slot, 16)
    if not head:
        return None
    data, count, cap = struct.unpack("<QII", head)
    # the game dereferences the backing pointer directly (no tag stripping)
    if not (0 <= count <= cap <= MAX_ROUTE) or (count and not 0x10000 < data < USER_TOP):
        return None
    out = {"data": data, "count": count, "capacity": cap, "cls": vec_cls, "start": None, "points": []}
    if count == 0:
        return out
    raw = proc.read(data, ROUTE_SLOT * count)
    if not raw:
        return None
    for i in range(count):
        ptr, _hb, typ = struct.unpack_from("<QQI", raw, ROUTE_SLOT * i)
        obj = handle_ptr(ptr)
        if typ not in ROUTE_TYPES or obj is None:
            return None
        cls = proc.u64(obj + ROUTE_CLS_OFF)
        if not cls or (out["cls"] is not None and cls != out["cls"]):
            return None
        out["cls"] = cls
        v = proc.read(obj + ROUTE_VEC_OFF, 12)
        if not v:
            return None
        xyz = tuple(c * MAP_UNIT_M for c in struct.unpack("<3f", v))
        if not all(math.isfinite(c) for c in xyz) or max(abs(xyz[0]), abs(xyz[2])) > MAX_ABS_COORD:
            return None
        if i == 0:
            out["start"] = xyz
        else:
            out["points"].append({"index": i, "obj": obj, "addr": obj + ROUTE_VEC_OFF, "xyz": xyz, "type": typ,
                                  "bytes": v})
    return out


LEVEL_RE = re.compile(rb"level_[a-z0-9_]{2,40}")

# Raw horizontal (x, z) -> public (east, north): [east, north] = RAW_TO_PUBLIC @ [x, z].
# Must be a signed permutation (orthonormal). Evidence on build 26218478 (2026-11-26):
#  * telemetry <-> raster: truck elevation vs heightmap RMS 0.06 m only for col=+x,row=+z (ru_05_01)
#  * raster <-> in-game map: a Steam screenshot of the in-game map (Factory Grounds) has the same layout
#    as our raster drawn with raw +z up and raw +x right
#  * driving toward the top of the in-game map increased raw z; driving west decreased raw x
# => east = +x, north = +z. (A user note made in heading-up mode briefly suggested a 90 deg rotation;
#    the screenshot comparison refuted it. See docs/coordinate_calibration.md.)
RAW_TO_PUBLIC = ((1.0, 0.0), (0.0, 1.0))
MAX_ABS_COORD = 1e5
SCAN_BUDGET_S = 20.0


def _compat_path() -> str:
    from ..config import data_dir
    return os.path.join(data_dir(), "compat.json")


def _load_compat() -> dict:
    import json
    try:
        with open(_compat_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_compat(d: dict):
    import json
    tmp = _compat_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, _compat_path())


class RegionIndex:
    """Sorted readable+writable mappings, for fast pointer plausibility checks."""

    def __init__(self, regions):
        rw = sorted((r.start, r.end) for r in regions if r.perms.startswith("rw"))
        self.starts = [s for s, _ in rw]
        self.ends = [e for _, e in rw]
        self.np_starts = np.array(self.starts, dtype=np.uint64)
        self.np_ends = np.array(self.ends, dtype=np.uint64)

    def contains(self, addr: int, n: int = 8) -> bool:
        i = bisect.bisect_right(self.starts, addr) - 1
        return i >= 0 and addr + n <= self.ends[i]

    def mask(self, vals: np.ndarray) -> np.ndarray:
        i = np.searchsorted(self.np_starts, vals, side="right").astype(np.int64) - 1
        ok = i >= 0
        i = np.clip(i, 0, None)
        return ok & (vals < self.np_ends[i])


def exe_fingerprint(path: str | None) -> str | None:
    """Cheap build fingerprint: size + mtime + hash of the PE header (no full-file copy)."""
    if not path or not os.path.exists(path):
        return None
    import hashlib
    st = os.stat(path)
    with open(path, "rb") as f:
        h = hashlib.sha256(f.read(4096)).hexdigest()[:16]
    return f"{st.st_size:x}-{h}"


class GameReader:
    """Low-level reader. Not thread-safe; owned by GameProvider's worker thread."""

    def __init__(self, known_levels: set[str] | None = None, log=print):
        self.log = log
        self.known_levels = known_levels or set()
        self.proc: Process | None = None
        self.img: pe.Image | None = None
        self.exe_path: str | None = None
        self.build: str | None = None
        self.tc_vtable: int | None = None
        self.tc_slot: int | None = None
        self.level_slot: tuple[int, int] | None = None   # (slot address, string offset in object)
        self._rb_cache: dict[int, int] = {}
        self.veh_slot: int | None = None          # address of the static vector's begin pointer
        self.route_slot: int | None = None        # address of the static route array header
        self.route_cls: int | None = None         # Vector3d class pointer, learned on discovery
        self.last_route_scan = 0.0
        self.route_bad_since = 0.0
        self.fog: SessionFog | None = None
        self.names: SessionNames | None = None
        self.session_id: str | None = None
        self.last_attach_try = 0.0
        self.last_scan = 0.0
        self.last_veh_scan = 0.0
        # vehicle identity (see vehicle_ident.py): class names and loaded cargo, learned live
        self.class_meshes = None                  # callable -> {mesh name: (class, kind)}, set by the server
        self._meshes: dict[str, tuple[str, str]] | None = None
        self.model_off: int | None = None         # vehicle -> its body TRUCK_ADDON_MODEL
        self.xmesh_off: int | None = None         # model -> XMESH
        self.mesh_str_off: int | None = None      # XMESH -> std::string mesh name
        self.addon_off: int | None = None         # vehicle -> vector of addons
        self.addon_vts: set[int] = set()
        # which physics body the game reports per vehicle class (see vehicle_ident.pick_reported_body)
        self.class_bodies = None                  # callable cls -> {bone: (forward, up, left)}, set by the server
        self.class_wheels = None                  # callable cls -> [(forward, up, left)] of the class's wheels
        self.wheel_off: int | None = None         # vehicle -> vector of wheels
        self.wheel_vts: set[int] = set()
        self._class_body: dict[str, str] = {}
        self._body_tries: dict[int, tuple[float, int]] = {}
        self.xmesh_vts: set[int] = set()
        self.last_ident_scan = 0.0
        self._names: dict = {}

    # ------------------------------------------------------------------ attach
    def attached(self) -> bool:
        return self.proc is not None

    def detach(self):
        if self.fog:
            self.fog.stop()
            self.fog = None
        if self.names:
            self.names.stop()
            self.names = None
        if self.proc:
            self.proc.close()
        self.proc = self.img = None
        self.tc_vtable = self.tc_slot = self.level_slot = self.veh_slot = None
        self.route_slot = self.route_cls = None       # re-established (and re-validated) on attach
        self._rb_cache.clear()
        self.session_id = None
        self.model_off = self.xmesh_off = self.mesh_str_off = self.addon_off = self.wheel_off = None
        self.addon_vts, self.xmesh_vts, self.wheel_vts = set(), set(), set()
        self._class_body.clear()
        self._body_tries.clear()
        self._names.clear()

    def attach(self) -> tuple[str, list[str]]:
        """Returns (status, reasons)."""
        pids = find_game_pids()
        if not pids:
            return "game_not_running", ["no_process"]
        try:
            proc = Process(pids[0])
        except PermissionError:
            return "telemetry_unavailable", ["process_read_denied"]
        except OSError as e:
            return "telemetry_unavailable", [f"process_open_failed:{e.errno}"]
        mod = proc.module(EXE_NAME)
        if mod is None:
            proc.close()
            return "connecting", ["module_not_mapped"]
        base, size = mod
        self.exe_path = next((r.path for r in proc.regions()
                              if os.path.basename(r.path).lower() == EXE_NAME), None)
        img = pe.read_image(proc, base, size)
        vts = [v for v, off in pe.vtables_for(img, TRUCK_CONTROL_RTTI) if off == 0]
        if len(vts) != 1:
            proc.close()
            return "unsupported_build", [f"truck_control_vtables:{len(vts)}"]
        self.proc, self.img, self.tc_vtable = proc, img, vts[0]
        self.build = exe_fingerprint(self.exe_path)
        self.session_id = f"{proc.pid}-{proc.start_time}-{uuid.uuid4().hex[:6]}"
        self.fog = SessionFog(proc, img)
        self.names = SessionNames(proc, log=self.log)
        self.names.start()
        self.addon_vts = {v for v, _ in pe.vtables_for(img, vid.ADDON_RTTI)}
        self.xmesh_vts = {v for v, _ in pe.vtables_for(img, vid.XMESH_RTTI)}
        self.wheel_vts = {v for v, _ in pe.vtables_for(img, vid.WHEEL_RTTI)}
        self.log(f"attached pid={proc.pid} base=0x{base:x} size=0x{size:x} vt=0x{vts[0]:x}")
        reasons = ["attached"]
        c = _load_compat().get(self.build or "")
        if c:
            # cached slot RVAs are only hints: every sample re-validates the vtable / string predicate
            if c.get("tc_slot_rva"):
                self.tc_slot = base + c["tc_slot_rva"]
            if c.get("route_slot_rva"):
                self.route_slot = base + c["route_slot_rva"]
                self.route_cls = base + c["route_cls_rva"] if c.get("route_cls_rva") else None
            if c.get("veh_slot_rva"):
                self.veh_slot = base + c["veh_slot_rva"]
            if c.get("level_slot_rva"):
                self.level_slot = (base + c["level_slot_rva"], c["level_off"])
            reasons.append("compat_cache_hit")
        return "connecting", reasons

    def _persist(self):
        if not self.build or not self.img:
            return
        d = _load_compat()
        e = d.setdefault(self.build, {})
        if self.tc_slot:
            e["tc_slot_rva"] = self.tc_slot - self.img.base
        if self.level_slot:
            e["level_slot_rva"], e["level_off"] = self.level_slot[0] - self.img.base, self.level_slot[1]
        if self.veh_slot:
            e["veh_slot_rva"] = self.veh_slot - self.img.base
        if self.route_slot:
            e["route_slot_rva"] = self.route_slot - self.img.base
        if self.route_cls:
            e["route_cls_rva"] = self.route_cls - self.img.base
        _save_compat(d)

    def _data_qwords(self) -> tuple[np.ndarray, np.ndarray]:
        """(addresses, values) of 8-aligned qwords in writable image sections."""
        addrs, vals = [], []
        for s in self.img.sections:
            if not s.writable:
                continue
            raw = self.proc.read_partial(self.img.base + s.rva, s.vsize // 8 * 8)
            q = np.frombuffer(raw[: len(raw) // 8 * 8], "<u8")
            addrs.append(self.img.base + s.rva + 8 * np.arange(len(q), dtype=np.uint64))
            vals.append(q)
        return np.concatenate(addrs), np.concatenate(vals)

    def scan_slots(self) -> list[str]:
        """Find TRUCK_CONTROL slot and level-name slot. Bounded in time. Returns reasons."""
        t0 = time.monotonic()
        idx = RegionIndex(self.proc.regions())
        addrs, vals = self._data_qwords()
        m = ((vals & np.uint64(7)) == 0) & idx.mask(vals)
        addrs, vals = addrs[m].tolist(), vals[m].tolist()
        reasons = [f"candidates:{len(vals)}"]
        tc_hits, lvl_hits = [], []
        seen = {}
        for a, v in zip(addrs, vals):
            if time.monotonic() - t0 > SCAN_BUDGET_S:
                reasons.append("scan_budget_exceeded")
                break
            b = seen.get(v)
            if b is None:
                b = self.proc.read_partial(v, 0x60)
                seen[v] = b
            if len(b) < 8:
                continue
            if self.tc_slot is None and struct.unpack_from("<Q", b)[0] == self.tc_vtable:
                tc_hits.append(a)
            if self.level_slot is None:
                for off in range(0, len(b) - 8, 8):
                    if b[off:off + 6] == b"level_":
                        mm = LEVEL_RE.match(b, off)
                        if mm and mm.end() < len(b) and b[mm.end()] == 0 and off >= 8:
                            name = mm.group().decode()
                            # structural predicate: inline string preceded by its u32 length
                            if struct.unpack_from("<I", b, off - 8)[0] != len(name):
                                continue
                            if not self.known_levels or name in self.known_levels:
                                lvl_hits.append((a, off, name, v + off))
        if self.tc_slot is None and tc_hits:
            self.tc_slot = tc_hits[0]
            reasons.append(f"tc_slot:+0x{tc_hits[0] - self.img.base:x}" +
                           (f"(of {len(tc_hits)})" if len(tc_hits) > 1 else ""))
        if self.level_slot is None and lvl_hits:
            targets = {t for *_, t in lvl_hits}
            names = {n for _, _, n, _ in lvl_hits}
            if len(targets) == 1:
                a, off, name, _ = lvl_hits[0]
                self.level_slot = (a, off)
                reasons.append(f"level_slot:+0x{a - self.img.base:x}+0x{off:x}={name}"
                               f"(of {len(lvl_hits)})")
            else:
                reasons.append("level_ambiguous:" + ",".join(sorted(names)))
        reasons.append(f"scan_s:{time.monotonic() - t0:.2f}")
        self.log("scan: " + " ".join(reasons))
        if self.tc_slot or self.level_slot:
            self._persist()
        return reasons

    # ------------------------------------------------------------------ per sample
    def level(self) -> str | None:
        if not self.level_slot:
            return None
        a, off = self.level_slot
        obj = self.proc.u64(a)
        if not obj:
            return None
        b = self.proc.read_partial(obj + off - 8, 56)
        mm = LEVEL_RE.match(b, 8)
        if not mm or mm.end() >= len(b) or b[mm.end()] != 0:
            return None
        name = mm.group().decode()
        if struct.unpack_from("<I", b, 0)[0] != len(name):
            return None
        return name if not self.known_levels or name in self.known_levels else None

    def _rigid_body(self, truck: int) -> int | None:
        off = self._rb_cache.get(truck)
        if off is None:
            b = self.proc.read_partial(truck, 0x1000)
            q = np.frombuffer(b[: len(b) // 8 * 8], "<u8")
            for j in np.nonzero((q & np.uint64(7)) == 0)[0].tolist():
                v = int(q[j])
                if v > 0x10000 and pe.class_name(self.proc, v) == RIGID_BODY_RTTI:
                    off = j * 8
                    break
            if off is None:
                return None
            if len(self._rb_cache) > 16 * MAX_VEHICLES:
                self._rb_cache.clear()
            self._rb_cache[truck] = off
        return self.proc.u64(truck + off)

    def _is_truck(self, t: int) -> bool:
        a = self.proc.u64(t + TRUCK_ACTION_OFF) if t else None
        return bool(a) and self.proc.u64(a + ACTION_TRUCK_OFF) == t

    def _vector(self, slot: int) -> list[int] | None:
        b, e = self.proc.u64(slot), self.proc.u64(slot + 8)
        if not b or not e or e < b or (e - b) % 8 or (e - b) > 8 * MAX_VEHICLES:
            return None
        raw = self.proc.read(b, e - b) if e > b else b""
        if raw is None:
            return None
        return list(struct.unpack(f"<{len(raw) // 8}Q", raw))

    def find_vehicle_list(self, truck: int) -> list[str]:
        """Locate the static vehicle vector containing the local truck (cheap: image data only)."""
        if not self._is_truck(truck):
            return ["vehicles:local_truck_layout_mismatch"]
        d = self.proc.u64(truck + TRUCK_DRIVER_OFF)
        if not d or self.proc.u64(d + DRIVER_TRUCK_OFF) != truck:
            return ["vehicles:driver_layout_mismatch"]
        addrs, vals = self._data_qwords()
        for i in range(len(vals) - 1):
            b, e = int(vals[i]), int(vals[i + 1])
            if not (b and 8 <= e - b <= 8 * MAX_VEHICLES and (e - b) % 8 == 0 and b % 8 == 0):
                continue
            v = self._vector(int(addrs[i]))
            if v and truck in v and all(self._is_truck(t) for t in v):
                self.veh_slot = int(addrs[i])
                self._persist()
                return [f"vehicles:+0x{self.veh_slot - self.img.base:x}({len(v)})"]
        return ["vehicles:not_found"]

    def vehicles(self, local: int) -> list[dict] | None:
        """Every vehicle on the level with raw pose and whether a driver is in it."""
        if not self.veh_slot:
            return None
        v = self._vector(self.veh_slot)
        if v is None or (local and local not in v):
            self.veh_slot = None                    # layout changed or stale: rediscover
            return None
        out = []
        for t in v:
            if not self._is_truck(t):
                continue
            rb = self._rigid_body(t)
            b = self.proc.read(rb + RB_TRANSFORM_OFF, 64) if rb else None
            if not b:
                continue
            f = struct.unpack("<16f", b)
            fwd, pos = f[0:3], f[12:15]
            if not all(math.isfinite(x) for x in pos + fwd) or max(abs(x) for x in pos) > MAX_ABS_COORD:
                continue
            d = self.proc.u64(t + TRUCK_DRIVER_OFF)
            driven = bool(d) and self.proc.u64(d + DRIVER_TRUCK_OFF) == t
            out.append({"key": t, "pos": pos, "fwd": fwd, "driven": driven, "local": t == local,
                        "model": self.vehicle_model(t), "cargo": self.cargo_on(t, pos)})
            out[-1]["origin"] = self.body_origin(t, out[-1]["model"])
        return out

    def _route_at(self, slot: int, need_points: bool = False) -> list[tuple[float, float, float]] | None:
        """Raw world (x, y, z) of route points 1..n-1, or None if the slot doesn't look like a route."""
        r = read_route(self.proc, slot, self.route_cls)
        if r is None or (need_points and not r["points"]):
            return None
        if self.img and r["cls"] and self.route_cls is None:
            if not self.img.base <= r["cls"] < self.img.base + self.img.size:
                return None                            # Vector3d class descriptor lives in the image
        return [p["xyz"] for p in r["points"]]

    def find_route(self, near: tuple | None = None) -> list[str]:
        """Locate the static route array (needs at least one destination point placed in game). `near` (the truck's
        raw position) picks between several look-alike arrays: the route's first slot sits at the truck."""
        addrs, vals = self._data_qwords()
        hdr = vals[1:]
        cnt, cap = (hdr & np.uint64(0xFFFFFFFF)), (hdr >> np.uint64(32))
        cand = np.nonzero((cnt >= 2) & (cnt <= cap) & (cap <= MAX_ROUTE))[0]
        hits = [int(addrs[i]) for i in cand.tolist() if self._route_at(int(addrs[i]), need_points=True)]
        if len(hits) > 1 and near:
            close = []
            for h in hits:
                r = read_route(self.proc, h)
                if r and r["start"] and math.hypot(r["start"][0] - near[0], r["start"][2] - near[2]) < ROUTE_NEAR_M:
                    close.append(h)
            if len(close) == 1:
                hits = close
        if len(hits) == 1:
            self.route_slot = hits[0]
            r = read_route(self.proc, hits[0])
            self.route_cls = r["cls"] if r else None
            self._persist()
            return [f"route:+0x{hits[0] - self.img.base:x}"]
        return [f"route:candidates={len(hits)}"]

    def route(self, near: tuple | None = None) -> list[tuple[float, float, float]] | None:
        """In-game destination points, or None when the route hasn't been located (see find_route)."""
        if not self.route_slot:
            if time.monotonic() - self.last_route_scan > 15:
                self.last_route_scan = time.monotonic()
                self.log("route: " + " ".join(self.find_route(near)))
            if not self.route_slot:
                return None
        pts = self._route_at(self.route_slot)
        if pts is None:
            now = time.monotonic()
            self.route_bad_since = self.route_bad_since or now
            head = self.proc.read(self.route_slot, 16)
            if (not head or not (lambda c, k: c <= k <= MAX_ROUTE)(*struct.unpack("<II", head[8:]))
                    or now - self.route_bad_since > ROUTE_BAD_S):       # stale or wrong slot: search again
                self.route_slot = self.route_cls = None
                self.route_bad_since = 0.0
        else:
            self.route_bad_since = 0.0
            if not pts and time.monotonic() - self.last_route_scan > 15:   # empty, or an unused look-alike?
                self.last_route_scan = time.monotonic()
                old = self.route_slot
                found = self.find_route(near)                      # only replaces the slot if exactly one has points
                if self.route_slot != old:
                    self.log("route: " + " ".join(found))
                    return self._route_at(self.route_slot)
        return pts

    # ------------------------------------------------------------------ vehicle identity
    def meshes(self) -> dict[str, tuple[str, str]]:
        if self._meshes is None:
            try:
                self._meshes = self.class_meshes() if self.class_meshes else {}
            except Exception:  # the catalog is optional; never break telemetry over it
                self._meshes = {}
        return self._meshes

    def identity_known(self) -> bool:
        return None not in (self.model_off, self.xmesh_off, self.mesh_str_off, self.addon_off)

    def learn_identity(self, objs: list[int]) -> list[str]:
        """Learn (by RTTI and known mesh names) where vehicles keep their body model, its mesh name and their
        addon list. Cheap and bounded; retried while anything is unknown."""
        mm = self.meshes()
        if not mm:
            return ["ident:no_catalog"]
        if not self.addon_vts or not self.xmesh_vts:
            return [f"ident:rtti_missing(addon={len(self.addon_vts)},xmesh={len(self.xmesh_vts)})"]
        reasons = []
        if self.model_off is None:
            self.model_off, n = vid.learn_pointer(self.proc, objs, self.addon_vts)
            reasons.append(f"model:{self.model_off and hex(self.model_off)}({n})")
        if self.model_off is not None and self.xmesh_off is None:
            models = [m for m in (self.proc.u64(t + self.model_off) for t in objs) if vid.ptr_ok(m)]
            self.xmesh_off, n = vid.learn_pointer(self.proc, models, self.xmesh_vts, 0x200)
            reasons.append(f"xmesh:{self.xmesh_off and hex(self.xmesh_off)}({n})")
        if self.xmesh_off is not None and self.mesh_str_off is None:
            xs = [self.proc.u64(m + self.xmesh_off) for m in (self.proc.u64(t + self.model_off) for t in objs) if m]
            self.mesh_str_off, n = vid.learn_string(self.proc, [x for x in xs if vid.ptr_ok(x)], mm)
            reasons.append(f"mesh_name:{self.mesh_str_off and hex(self.mesh_str_off)}({n})")
        if self.addon_off is None:
            is_addon = lambda x: vid.ptr_ok(x) and self.proc.u64(x) in self.addon_vts
            offs = [o for o in (vid.find_addon_vector(self.proc, t, is_addon) for t in objs[:16]) if o is not None]
            self.addon_off, n = vid._most_common(offs, min(len(objs), 16))
            reasons.append(f"addons:{self.addon_off and hex(self.addon_off)}({n})")
        if self.wheel_off is None and self.wheel_vts:
            is_wheel = lambda x: vid.ptr_ok(x) and self.proc.u64(x) in self.wheel_vts
            offs = [o for o in (vid.find_addon_vector(self.proc, t, is_wheel) for t in objs[:16]) if o is not None]
            self.wheel_off, n = vid._most_common(offs, min(len(objs), 16))
            reasons.append(f"wheels:{self.wheel_off and hex(self.wheel_off)}({n})")
        return reasons

    def model_class(self, model: int) -> tuple[str, str] | None:
        """(class, kind) of a TRUCK_ADDON_MODEL from its mesh name, or None. Validated by RTTI and the catalog."""
        if not vid.ptr_ok(model) or self.proc.u64(model) not in self.addon_vts:
            return None
        x = self.proc.u64(model + self.xmesh_off)
        if not vid.ptr_ok(x) or self.proc.u64(x) not in self.xmesh_vts:
            return None
        return self.meshes().get(vid.msvc_string(self.proc, x + self.mesh_str_off) or "")

    def _cached_class(self, key, model: int) -> tuple[str, str] | None:
        now = time.monotonic()
        hit = self._names.get(key)
        if hit and hit[1] == model and now - hit[0] < 2.0:
            return hit[2]
        res = self.model_class(model)
        if len(self._names) > 16 * MAX_VEHICLES:
            self._names.clear()
        self._names[key] = (now, model, res)
        return res

    def vehicle_model(self, t: int) -> str | None:
        """Class name of vehicle `t` (a truck or trailer with a drawing), or None."""
        if not self.identity_known():
            return None
        res = self._cached_class(t, self.proc.u64(t + self.model_off) or 0)
        return res[0] if res and res[1] in ("truck", "trailer") else None

    def cargo_on(self, t: int, chassis_pos) -> list[dict]:
        """Cargo loaded on vehicle `t`: [{key, model, pos, fwd}] (raw world frame)."""
        if not self.identity_known():
            return []
        out = []
        for a in vid.read_vector(self.proc, t + self.addon_off) or []:
            res = self._cached_class(("a", a), a)
            if not res or res[1] != "cargo":
                continue
            pose = self._addon_pose(a, t, chassis_pos)
            if pose:
                out.append({"key": a, "model": res[0], "pos": pose[0], "fwd": pose[1]})
        return out

    def _other_bodies(self, t: int) -> list[tuple[float, float, float]]:
        """Positions of the vehicle's other physics bodies (reached through its wheels and addons), relative to the
        reported body, in its frame (forward, up, left)."""
        rb = self._rigid_body(t)
        b = self.proc.read(rb + RB_TRANSFORM_OFF, 64) if rb else None
        if not b:
            return []
        f = struct.unpack("<16f", b)
        rows, P = (f[0:3], f[4:7], f[8:11]), f[12:15]
        out, seen = [], {rb}
        objs = []
        for off in (self.wheel_off, self.addon_off):
            if off is not None:
                objs += (vid.read_vector(self.proc, t + off) or [])[:64]
        for o in objs:
            q = np.frombuffer(self.proc.read_partial(o, 0x800)[: 0x800 // 8 * 8], "<u8").tolist()
            for v in q:
                if v in seen or not vid.ptr_ok(v) or pe.class_name(self.proc, v) != RIGID_BODY_RTTI:
                    continue
                seen.add(v)
                g = self.proc.read(v + RB_TRANSFORM_OFF, 64)
                if g:
                    p = struct.unpack("<16f", g)[12:15]
                    d = [p[i] - P[i] for i in range(3)]
                    out.append(tuple(sum(d[i] * r[i] for i in range(3)) for r in rows))
                break                                   # an object's first body is the one it hangs from
        return out

    def body_origin(self, t: int, cls: str | None) -> tuple[float, float]:
        """(forward, left) metres from the reported transform to the root body, where the drawings' origin is.
        Learned once per class from where its wheels and addons sit; (0, 0) = the root body itself."""
        bones = {}
        if cls and self.class_bodies:
            try:
                bones = self.class_bodies(cls)
            except Exception:  # the catalog is optional
                bones = {}
        if not bones:
            return 0.0, 0.0
        name = self._class_body.get(cls)
        if name is None:
            now = time.monotonic()
            last, tries = self._body_tries.get(t, (0.0, 0))
            if tries < 3 and now - last > 5:
                self._body_tries[t] = (now, tries + 1)
                wheels = self.class_wheels(cls) if self.class_wheels else []
                trailer = any(c == cls and k == "trailer" for c, k in self.meshes().values())
                found, score = vid.pick_reported_body(bones, self._other_bodies(t), wheels=wheels, require_wheel=trailer)
                if found and score:
                    name = self._class_body[cls] = found
                    self.log(f"vehicle {cls}: reported body is {found} ({score} matches)")
        if not name:
            return 0.0, 0.0
        p = bones[name]
        return -p[0], -p[2]

    def _addon_pose(self, a: int, t: int, near):
        """World (pos, fwd) of an addon from its own rigid body (not the chassis). Offset cached per addon."""
        off = self._rb_cache.get(("addon", a))
        if off is None:
            off = -1
            co = self._rb_cache.get(t)
            chassis = self.proc.u64(t + co) if co is not None else None
            b = self.proc.read_partial(a, 0x800)
            q = np.frombuffer(b[: len(b) // 8 * 8], "<u8")
            for j in np.nonzero((q & np.uint64(7)) == 0)[0].tolist():
                v = int(q[j])
                if v > 0x10000 and v != chassis and pe.class_name(self.proc, v) == RIGID_BODY_RTTI:
                    off = j * 8
                    break
            self._rb_cache[("addon", a)] = off
        if off < 0:
            return None
        rb = self.proc.u64(a + off)
        return vid.rigid_transform(self.proc.read(rb + RB_TRANSFORM_OFF, 64) or b"", near) if rb else None

    def raw_sample(self) -> dict:
        """Raw game-space reading. Keys: ok, reason, truck, pos(x,y,z), fwd(x,y,z), level."""
        if not self.proc.alive():
            raise ConnectionError("process_exited")
        out = {"ok": False, "level": self.level()}
        tc = self.proc.u64(self.tc_slot) if self.tc_slot else None
        if not tc:
            out["reason"] = "no_truck_control"
            return out
        if self.proc.u64(tc) != self.tc_vtable:
            out["reason"] = "truck_control_vtable_mismatch"
            return out
        truck = self.proc.u64(tc + TC_TRUCK_OFF)
        if not truck:
            out["reason"] = "no_active_truck"
            return out
        out["truck"] = truck
        rb = self._rigid_body(truck)
        if not rb:
            out["reason"] = "no_rigid_body"
            return out
        b = self.proc.read(rb + RB_TRANSFORM_OFF, 64)
        if not b:
            out["reason"] = "transform_unreadable"
            return out
        f = struct.unpack("<16f", b)
        fwd, pos = f[0:3], f[12:15]
        if not all(math.isfinite(v) for v in pos + fwd) or max(abs(v) for v in pos) > MAX_ABS_COORD:
            self._rb_cache.clear()
            out["reason"] = "transform_not_finite"
            return out
        n = math.sqrt(sum(v * v for v in fwd))
        if abs(n - 1) > 0.05:
            self._rb_cache.clear()
            out["reason"] = f"forward_not_unit:{n:.3f}"
            return out
        out.update(ok=True, pos=pos, fwd=fwd, side=f[8:11], w=(f[3], f[7], f[11], f[15]))
        if self.veh_slot is None and time.monotonic() - self.last_veh_scan > 10:
            self.last_veh_scan = time.monotonic()
            self.log("vehicle list: " + " ".join(self.find_vehicle_list(truck)))
        out["vehicles"] = self.vehicles(truck)
        if not self.identity_known() and time.monotonic() - self.last_ident_scan > 10:
            self.last_ident_scan = time.monotonic()
            objs = [truck] + [v["key"] for v in out["vehicles"] or () if v["key"] != truck]
            self.log("vehicle identity: " + " ".join(self.learn_identity(objs)))
        out["model"] = self.vehicle_model(truck)
        out["origin"] = self.body_origin(truck, out["model"])
        local = next((v for v in out["vehicles"] or () if v["local"]), None)
        out["cargo"] = local["cargo"] if local else self.cargo_on(truck, pos)
        out["route"] = self.route(pos)
        return out


def to_public(pos, fwd, m=None) -> tuple[float, float, float, float]:
    """Raw game (x, y, z) position and forward vector -> (east, north, up, heading)."""
    m = m or RAW_TO_PUBLIC
    east = m[0][0] * pos[0] + m[0][1] * pos[2]
    north = m[1][0] * pos[0] + m[1][1] * pos[2]
    fe = m[0][0] * fwd[0] + m[0][1] * fwd[2]
    fn = m[1][0] * fwd[0] + m[1][1] * fwd[2]
    heading = norm_heading(math.degrees(math.atan2(fe, fn)))
    return east, north, pos[1], heading


class GameProvider(TelemetryProvider):
    """Polls GameReader on a worker thread; sample() returns the latest validated state."""
    source = "live"

    def __init__(self, known_levels: set[str] | None = None, rate_hz: float = 10.0, log=print):
        self.reader = GameReader(known_levels, log=log)
        self.log = log
        self.io_lock = threading.Lock()          # serialises reader steps
        self.period = 1.0 / rate_hz
        self._lock = threading.Lock()
        self._state = TelemetryState("live", "connecting", reasons=["starting"])
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._prev: tuple[float, float, float, int] | None = None   # (t, east, north, truck)
        self._speed_ema: float | None = None
        self.last_raw: dict | None = None
        self.read_ms: float | None = None

    def start(self):
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="game-telemetry", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        self.reader.detach()

    def sample(self) -> TelemetryState:
        with self._lock:
            return self._state

    def _publish(self, st: TelemetryState):
        st.gameBuild = self.reader.build
        st.sessionId = self.reader.session_id
        with self._lock:
            self._state = st

    def _run(self):
        backoff = 0.0
        while not self._stop.is_set():
            try:
                with self.io_lock:
                    self._step()
                backoff = 0.0
            except ConnectionError as e:
                self.log(f"game lost: {e}")
                self.reader.detach()
                self._prev = None
                self._publish(TelemetryState("live", "game_not_running", reasons=[str(e)]))
            except Exception as e:  # never crash the bridge; report and back off
                self.log(f"telemetry error: {e!r}")
                self.reader.detach()
                self._publish(TelemetryState("live", "error", reasons=[type(e).__name__]))
                backoff = min(10.0, backoff + 2.0)
            self._stop.wait(self.period + backoff)

    def _step(self):
        r = self.reader
        now = time.monotonic()
        if not r.attached():
            if now - r.last_attach_try < 2.0:
                return
            r.last_attach_try = now
            status, reasons = r.attach()
            self._publish(TelemetryState("live", status, reasons=reasons))
            if not r.attached():
                return
        if (r.tc_slot is None or r.level_slot is None) and now - r.last_scan >= 3.0:
            r.last_scan = now
            reasons = r.scan_slots()
            if r.tc_slot is None:
                self._publish(TelemetryState("live", "loading", reasons=["truck_control_not_found"] + reasons))
        if r.tc_slot is None:
            return
        t0 = time.perf_counter()
        raw = r.raw_sample()
        self.read_ms = (time.perf_counter() - t0) * 1000
        self.last_raw = raw
        level = raw.get("level")
        if not raw["ok"]:
            self._prev = None
            status = "garage" if raw.get("reason") == "no_active_truck" else "loading"
            self._publish(TelemetryState("live", status, levelId=level, reasons=[raw["reason"]]))
            return
        east, north, up, heading = to_public(raw["pos"], raw["fwd"])
        truck = raw["truck"]
        speed = None
        reasons = []
        if self._prev and self._prev[3] == truck:
            dt = now - self._prev[0]
            if dt > 0:
                d = math.hypot(east - self._prev[1], north - self._prev[2])
                v = d / dt
                if v > 80:          # >288 km/h: teleport / map change / truck reset
                    reasons.append("position_jump")
                    self._speed_ema = None
                else:
                    self._speed_ema = v if self._speed_ema is None else 0.6 * self._speed_ema + 0.4 * v
                    speed = self._speed_ema
        else:
            self._speed_ema = None
        self._prev = (now, east, north, truck)
        if level is None:
            reasons.append("level_unknown")
        vehicles = None
        if raw.get("vehicles") is not None:
            vehicles = []
            for v in raw["vehicles"]:
                if v["local"]:
                    continue
                e, n, u, h = to_public(v["pos"], v["fwd"])
                item = {"id": f"{v['key']:x}", "eastM": round(e, 2), "northM": round(n, 2),
                        "elevationM": round(u, 2), "headingDeg": round(h, 1),
                        "kind": "player" if v["driven"] else "parked"}
                if v.get("model"):
                    item["model"] = v["model"]
                if any(v.get("origin") or ()):
                    item["origin"] = [round(x, 3) for x in v["origin"]]
                vehicles.append(item)
        else:
            reasons.append("vehicles_unavailable")
        game_route = None
        if raw.get("route") is not None:
            game_route = []
            for x, y, z in raw["route"]:
                e, n, u, _ = to_public((x, y, z), (0.0, 0.0, 1.0))
                game_route.append({"eastM": round(e, 2), "northM": round(n, 2), "elevationM": round(u, 2)})
        cargo = []
        for v in raw.get("vehicles") or [{"key": truck, "local": True, "cargo": raw.get("cargo") or []}]:
            on = "self" if v["local"] else f"{v['key']:x}"
            for c in v.get("cargo") or ():
                ce, cn, _, ch = to_public(c["pos"], c["fwd"])
                cargo.append({"id": f"{c['key']:x}", "model": c["model"], "eastM": round(ce, 2),
                              "northM": round(cn, 2), "headingDeg": round(ch, 1), "on": on})
        remote = r.names.remote_names() if r.names else []
        players = [v for v in vehicles or [] if v["kind"] == "player"]
        if len(players) == 1 and len(remote) == 1:
            players[0]["name"] = remote[0]          # unambiguous: one other player, one driven truck
        st = TelemetryState("live", "driving", levelId=level,
                            pose=Pose(east, north, up, heading, speed),
                            truckKey=f"{truck:x}", truckModel=raw.get("model"), cargo=cargo,
                            truckOrigin=[round(x, 3) for x in raw["origin"]] if any(raw.get("origin") or ()) else None,
                            reasons=reasons, vehicles=vehicles,
                            sessionPlayers=remote or None, gameRoute=game_route,
                            gameRouteStatus="ok" if game_route is not None else "not_found")
        self._publish(st)
