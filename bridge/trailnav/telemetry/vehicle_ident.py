"""Which truck / trailer / cargo a vehicle object is, and where its loaded cargo sits (read-only).

Observed on build 26218478 (Factory Grounds, a Pacific P512, parked trucks and trailers, planks on a trailer):

    vehicle +0x60  -> TRUCK_ADDON_MODEL (the vehicle's body model)
    model   +0x60  -> XMESH
    XMESH   +0x10  =  std::string, the 3D mesh name: "trucks_pacific_p512", "trucks_trailers_trailer_generator"
    vehicle +0x1E8 =  std::vector<TRUCK_ADDON_MODEL*>, the installed addons; cargo is an addon whose mesh is a
                      cargo class ("trucks_cargo_cargo_wooden_planks_1"); each has its own hkpRigidBody (+0x230)

The mesh name is the class XML's `<PhysicsModel Mesh="trucks/...">` with "/" -> "_", which names the class.
None of these offsets are trusted: each is *learned* on attach by RTTI (TRUCK_ADDON_MODEL, XMESH vtables) and by
the mesh name being a known class, then every read is re-validated the same way. A failed check yields
"unknown" (the client draws its arrow), never a wrong vehicle.
"""
from __future__ import annotations

import math
import struct

import numpy as np

ADDON_RTTI = ".?AVTRUCK_ADDON_MODEL@combine@@"
XMESH_RTTI = ".?AVXMESH@combine@@"
MAX_ADDONS = 128
USER_LO, USER_HI = 0x10000, 0x7FFF_FFFF_FFFF


def ptr_ok(v) -> bool:
    return bool(v) and USER_LO < v < USER_HI and v % 8 == 0


def msvc_string(proc, at: int, limit: int = 160) -> str | None:
    """MSVC x64 std::string at `at`: 16-byte buffer/pointer, size, capacity (inline when capacity < 16)."""
    b = proc.read(at, 32)
    if not b:
        return None
    size, cap = struct.unpack_from("<QQ", b, 16)
    if not 0 < size <= cap or size > limit or cap > 1 << 20 or cap < 15:
        return None
    if cap < 16:
        raw = b[:size]
    else:
        p = struct.unpack_from("<Q", b)[0]
        if not ptr_ok(p) and not (USER_LO < p < USER_HI):
            return None
        raw = proc.read(p, size)
    if not raw or not all(32 < c < 127 for c in raw):
        return None
    return raw.decode("ascii").lower()


def _most_common(offs: list[int], of: int) -> tuple[int | None, str]:
    if not offs:
        return None, f"0/{of}"
    best = max(set(offs), key=lambda o: (offs.count(o), -o))
    n = offs.count(best)
    return (best if n >= max(1, math.ceil(0.6 * len(offs))) else None), f"{n}/{of}"


def learn_pointer(proc, objs: list[int], vtables: set[int], span: int = 0x400) -> tuple[int | None, str]:
    """Offset (most common over `objs`) of a pointer to an object whose vtable is in `vtables`."""
    found = []
    for o in objs:
        q = np.frombuffer(proc.read_partial(o, span)[: span // 8 * 8], "<u8").tolist()
        hit = next((8 * i for i, v in enumerate(q) if ptr_ok(v) and proc.u64(v) in vtables), None)
        if hit is not None:
            found.append(hit)
    return _most_common(found, len(objs))


def learn_string(proc, objs: list[int], names: dict, span: int = 0x80) -> tuple[int | None, str]:
    """Offset of a std::string holding a known name, most common over `objs`."""
    found = []
    for o in objs:
        hit = next((k for k in range(0, span, 8) if msvc_string(proc, o + k) in names), None)
        if hit is not None:
            found.append(hit)
    return _most_common(found, len(objs))


def read_vector(proc, at: int, limit: int = MAX_ADDONS) -> list[int] | None:
    b, e = proc.u64(at), proc.u64(at + 8)
    if not b or not e or not ptr_ok(b) or e <= b or (e - b) % 8 or e - b > 8 * limit:
        return None
    raw = proc.read(b, e - b)
    if raw is None:
        return None
    return list(struct.unpack(f"<{len(raw) // 8}Q", raw))


def find_addon_vector(proc, obj: int, is_addon) -> int | None:
    """Offset in `obj` of a vector whose elements are all addon objects."""
    b0 = proc.read_partial(obj, 0x1000)
    q = np.frombuffer(b0[: len(b0) // 8 * 8], "<u8").tolist()
    for i in range(len(q) - 1):
        bb, ee = int(q[i]), int(q[i + 1])
        if not (ptr_ok(bb) and bb < ee <= bb + 8 * MAX_ADDONS and (ee - bb) % 8 == 0):
            continue
        v = read_vector(proc, obj + 8 * i)
        if v and all(is_addon(x) for x in v):
            return 8 * i
    return None


def rigid_transform(b: bytes, near, radius: float = 40.0) -> tuple | None:
    """(pos, fwd) if the 64 bytes are a 4x4 rigid transform whose translation lies within `radius` of `near`."""
    if len(b) < 64:
        return None
    f = struct.unpack("<16f", b[:64])
    if not all(math.isfinite(x) for x in f):
        return None
    rows = [f[0:3], f[4:7], f[8:11]]
    for r in rows:
        if abs(math.sqrt(sum(x * x for x in r)) - 1) > 0.02:
            return None
    for a in range(3):
        for c in range(a + 1, 3):
            if abs(sum(x * y for x, y in zip(rows[a], rows[c]))) > 0.02:
                return None
    pos = f[12:15]
    if math.dist(pos, near) > radius:
        return None
    return pos, rows[0]


# ---------------------------------------------------------------------------------------------- reported body
WHEEL_RTTI = ".?AVTRUCK_WHEEL_MODEL@combine@@"


def pick_reported_body(bones: dict, observed: list, tol: float = 0.2, wheels: list = (),
                       require_wheel: bool = False) -> tuple[str | None, int]:
    """Which of a vehicle's physics bodies the game reports as the vehicle's transform.

    `bones`: {bone: (forward, up, left)} in the root body's frame. `observed`: positions of the vehicle's other
    bodies (seen through its wheels and addons) relative to the reported one, in its frame. Each hypothesis "the
    reported body is bone A" predicts those as bone B - bone A; the bone explaining the most observations wins.
    `wheels`: the class file's wheel positions in the root frame; observed wheel bodies that match them are far
    stronger evidence than bone spacing (equally spaced parts otherwise mislead), so they rank first.
    (None, 0) when nothing is explained, so callers fall back to the root body."""
    obs = [o for o in observed if math.hypot(o[0], o[2]) > 0.3]
    best, score = None, (0, 0)
    for a, pa in bones.items():
        w = sum(1 for o in obs if any(abs(o[0] - (q[0] - pa[0])) <= tol and abs(abs(o[2]) - abs(q[2])) <= tol
                                      for q in wheels))
        pred = [(pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]) for b, pb in bones.items() if b != a]
        n = sum(1 for o in obs if any(abs(o[0] - p[0]) <= tol and abs(o[2] - p[2]) <= tol and abs(o[1] - p[1]) <= 2 * tol
                                      for p in pred))
        key = (w, n)
        if key > score or (key == score and any(key) and best is not None and math.hypot(*pa) < math.hypot(*bones[best])):
            best, score = a, key
    if require_wheel and not score[0]:                  # trailers: bone spacing alone is not trustworthy
        return None, 0
    return best, max(score)
