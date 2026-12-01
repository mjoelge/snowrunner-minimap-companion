"""Top-down vehicle drawings from the player's own SnowRunner install (read-only, nothing redistributed).

The in-game map draws every truck, trailer and piece of cargo with a low-poly "landmark" mesh
(`[meshes]/landmarks_<name>` in shared.pak) painted from a small colour palette texture
(`models_landmark__d`, shared_textures_base.pak). A class XML names its mesh with
`<Landmark Mesh="landmarks/<name>"/>`. This module maps class names (the names the game uses for
vehicles and cargo, e.g. `chevrolet_ck1500`, `cargo_wooden_planks_1`) to those meshes and flattens
each mesh to coloured, shaded triangles seen from above, in metres:

    x = forward (+ is the front), y = left (+ is the left-hand side)

Mesh layout (identical for every landmark on build 26218478): u32 xml length + xml, header, one node
(name + 4x4 matrix), a submesh table {material, first triangle, triangles, first vertex, vertices},
a D3D9 vertex declaration (FLOAT3 position first, END marker ff 00 00 00 11 00 00 00), interleaved
vertices, then u16 (u32 above 65535 vertices) absolute triangle indices. Everything is bounds-checked;
an unexpected file yields None and the client keeps its arrow.
"""
from __future__ import annotations

import math
import os
import re
import struct
import threading
import zipfile

import numpy as np

from .maps import extract

DECL_END = bytes.fromhex("ff00000011000000")
DECL_SIZE = {0: 4, 1: 8, 2: 12, 3: 16, 4: 4, 5: 4, 6: 4, 7: 8, 8: 4, 9: 4, 10: 8, 11: 4, 12: 8, 15: 4, 16: 8}
POSITION, TEXCOORD = 0, 5
MAX_MESH = 4 << 20
MAX_TRIS = 20000
NAME_RE = re.compile(r"^[a-z0-9_]{1,80}$")
PALETTE = "[textures]/pct/models_landmark__d.pct_base"
PALETTE_SIZE = (128, 128)
LIGHT = np.array([-0.35, 0.85, 0.4])        # from above, slightly ahead-left, as a top-down map reads best
LIGHT = LIGHT / np.linalg.norm(LIGHT)
NEUTRAL = (128, 124, 108)                   # parts whose UVs fall outside the palette swatches (body paint)


class MeshError(ValueError):
    pass


def _node_matrix(b: bytes) -> np.ndarray | None:
    """The single node's 4x4 matrix, or None if the header isn't the expected shape."""
    try:
        p = 4 + struct.unpack_from("<I", b, 0)[0] + 8 + 24
        if struct.unpack_from("<I", b, p)[0] != 1:
            return None
        n = struct.unpack_from("<I", b, p + 12)[0]
        if not 0 < n < 256:
            return None
        m = np.array(struct.unpack_from("<16f", b, p + 16 + n), dtype=np.float64).reshape(4, 4)
    except struct.error:
        return None
    if not np.all(np.isfinite(m)) or abs(abs(np.linalg.det(m[:3, :3])) - 1) > 1e-3 or np.abs(m[3, :3]).max() > 50:
        return None
    return m


def parse_landmark(b: bytes) -> dict:
    """-> {pos (N,3), uv (N,2), normal (N,3) or None, tris (M,3)} in the mesh's model frame."""
    if len(b) > MAX_MESH:
        raise MeshError("too_large")
    i = b.find(DECL_END)
    while i >= 0:
        for n in range(1, 9):
            s = i - 8 * n
            if s < 32 or struct.unpack_from("<I", b, s - 4)[0] != n:
                continue
            els = [struct.unpack_from("<HHBBBB", b, s + 8 * k) for k in range(n)]
            if els[0][:5] != (0, 0, 2, 0, POSITION) or any(e[2] not in DECL_SIZE for e in els):
                continue
            stride = max(e[1] + DECL_SIZE[e[2]] for e in els)
            for k in range(1, 33):
                t0 = s - 4 - 20 * k
                if t0 < 4 or struct.unpack_from("<I", b, t0 - 4)[0] != k:
                    continue
                subs = [struct.unpack_from("<5I", b, t0 + 20 * j) for j in range(k)]
                nv, nt = sum(x[4] for x in subs), sum(x[2] for x in subs)
                v0 = i + 8
                isz = 4 if nv > 65535 else 2
                end = v0 + nv * stride + nt * 3 * isz
                if not (0 < nv and 0 < nt <= MAX_TRIS) or end > len(b):
                    continue
                return _decode(b, els, stride, nv, nt, v0, isz)
        i = b.find(DECL_END, i + 8)
    raise MeshError("no_mesh")


def _decode(b, els, stride, nv, nt, v0, isz) -> dict:
    raw = np.frombuffer(b, np.uint8, nv * stride, v0).reshape(nv, stride)
    pos = raw[:, 0:12].copy().view("<f4").reshape(nv, 3).astype(np.float64)
    uv_el = next((e for e in els if e[2] == 1 and e[4] == TEXCOORD and e[5] == 0), None)
    uv = raw[:, uv_el[1]:uv_el[1] + 8].copy().view("<f4").reshape(nv, 2).astype(np.float64) if uv_el else None
    n_el = next((e for e in els if e[2] == 8 and e[4] == TEXCOORD and e[5] == 1), None)
    normal = raw[:, n_el[1]:n_el[1] + 3].astype(np.float64) / 127.5 - 1.0 if n_el else None
    tris = np.frombuffer(b, "<u2" if isz == 2 else "<u4", nt * 3, v0 + nv * stride).reshape(nt, 3).astype(np.int64)
    if tris.max() >= nv or not np.all(np.isfinite(pos)) or np.abs(pos).max() > 200:
        raise MeshError("bad_geometry")
    m = _node_matrix(b)
    if m is not None:
        pos = pos @ m[:3, :3] + m[3, :3]
    return {"pos": pos, "uv": uv, "normal": normal, "tris": tris}


def top_down(mesh: dict, palette: np.ndarray | None) -> dict:
    """Flatten to upward-facing triangles, back to front, shaded. Coordinates in cm (x forward, y left)."""
    pos, tris = mesh["pos"], mesh["tris"]
    a, b, c = pos[tris[:, 0]], pos[tris[:, 1]], pos[tris[:, 2]]
    fn = np.cross(b - a, c - a)
    ln = np.linalg.norm(fn, axis=1)
    keep = ln > 1e-9
    fn[keep] /= ln[keep, None]
    if mesh["normal"] is not None:
        vn = mesh["normal"][tris].mean(axis=1)
        flip = np.einsum("ij,ij->i", fn, vn) < 0          # winding vs the authored normals
        fn[flip] *= -1
    elif np.sum(fn[:, 1] * ln) < 0:                     # no normals: a closed solid's top dominates
        fn *= -1
    keep &= fn[:, 1] > 0.02
    if palette is not None and mesh["uv"] is not None:
        uv = mesh["uv"][tris].mean(axis=1) % 1.0
        h, w = palette.shape[:2]
        px = np.clip((uv[:, 0] * w).astype(int), 0, w - 1)
        py = np.clip((uv[:, 1] * h).astype(int), 0, h - 1)
        base = palette[py, px, :3].astype(np.float64)
        unused = np.all(np.abs(base - palette[-1, -1, :3]) < 6, axis=1)   # outside the swatches (paintable parts)
        base[unused] = NEUTRAL
    else:
        base = np.full((len(tris), 3), 150.0)
    shade = 0.62 + 0.38 * np.clip(fn @ LIGHT, 0, 1)
    col = np.clip(base * shade[:, None], 0, 255).astype(int)
    height = np.maximum(np.maximum(a[:, 1], b[:, 1]), c[:, 1]) + (a[:, 1] + b[:, 1] + c[:, 1]) / 30
    order = [i for i in np.argsort(height, kind="stable") if keep[i]]
    # model frame: x forward, y up, z = the truck's left (the game's world is left-handed: east, up, north)
    pts = np.stack([a, b, c], axis=1)[:, :, [0, 2]] * 100
    colors, cidx, out = [], {}, []
    for i in order:
        hexc = "#%02x%02x%02x" % tuple(col[i])
        if hexc not in cidx:
            cidx[hexc] = len(colors)
            colors.append(hexc)
        out.append([cidx[hexc]] + [int(round(v)) for v in pts[i].ravel()])
    if not out:
        raise MeshError("nothing_visible")
    xy = pts[order].reshape(-1, 2) / 100
    return {"v": 1, "colors": colors, "tris": out,
            "bounds": [round(float(xy[:, 0].min()), 2), round(float(xy[:, 0].max()), 2),
                       round(float(xy[:, 1].min()), 2), round(float(xy[:, 1].max()), 2)]}


_LANDMARK = re.compile(rb'<Landmark[^>]*?\bMesh\s*=\s*"landmarks/([A-Za-z0-9_]+)"')
_ATTR = lambda name: re.compile(rb'\b' + name + rb'\s*=\s*"([^"]*)"')
_CARGO_TYPE, _CARGO_LEN = _ATTR(rb"CargoType"), _ATTR(rb"CargoLength")
_LOAD_TYPE, _SLOTS = _ATTR(rb"LoadType"), _ATTR(rb"PackSlotsNumber")
_PHYSICS = re.compile(rb'<PhysicsModel[^>]*?\bMesh\s*=\s*"([^"]+)"')
_BODY = re.compile(rb'<Body\b[^>]*>')
_FRAME = re.compile(rb'\bModelFrame\s*=\s*"([A-Za-z0-9_.\-]+)"')
_WHEEL = re.compile(rb'<Wheel\b[^>]*?\bPos\s*=\s*"\(\s*(-?[\d.]+)\s*;\s*(-?[\d.]+)\s*;\s*(-?[\d.]+)\s*\)"')
_NODE = re.compile(rb'([\x02-\x60])\x00\x00\x00([A-Za-z0-9_.\-]{1,95})\x00')
NODE_SCAN = 1 << 19
_CLASS = re.compile(r"(?:^|/)classes/(trucks(?:/trailers|/cargo)?|models)/([A-Za-z0-9_]+)\.xml$")


def class_index(initial: zipfile.ZipFile) -> dict[str, dict]:
    """class name (lower case) -> {mesh, kind: truck|trailer|cargo|model, physics}. Cargo addons map to the
    landmark of the matching cargo model (same load type and length), as the in-game map draws them.
    `physics` is the class's own 3D mesh as the game names it in memory ("trucks/cargo/x" -> "trucks_cargo_x")."""
    out, cargo, models_by_load = {}, {}, {}
    for info in initial.infolist():
        name = info.filename.replace("\\", "/")
        m = _CLASS.search(name)
        if not m or info.file_size > 1 << 20:
            continue
        folder, cls = m.group(1), m.group(2).lower()
        body = initial.read(info)
        lm = _LANDMARK.search(body)
        pm = _PHYSICS.search(body)
        physics = pm.group(1).decode(errors="replace").lower().replace("/", "_").replace("\\", "_") if pm else None
        frame, bodies = None, []
        if pm:                                     # the root body hangs from this bone of the 3D mesh
            bd = _BODY.search(body, pm.end())
            fr = _FRAME.search(bd.group()) if bd else None
            frame = fr.group(1).decode() if fr else None
            end = body.find(b"</PhysicsModel>", pm.end())
            block = body[pm.end():end if end > 0 else pm.end() + 20000]
            bodies = sorted({f.group(1).decode() for b in _BODY.finditer(block) for f in [_FRAME.search(b.group())] if f})
        wheels = []
        for w in _WHEEL.finditer(body):
            try:
                wheels.append(tuple(float(w.group(i)) for i in (1, 2, 3)))
            except ValueError:
                pass
        if folder == "trucks/cargo":
            ct, cl = _CARGO_TYPE.search(body), _CARGO_LEN.search(body)
            cargo[cls] = ((ct.group(1).decode(), cl.group(1).decode() if cl else "1") if ct else None,
                          lm.group(1).decode().lower() if lm else None, physics, frame, bodies)
            continue
        if not lm:
            continue
        kind = {"trucks": "truck", "trucks/trailers": "trailer", "models": "model"}[folder]
        out.setdefault(cls, {"mesh": lm.group(1).decode().lower(), "kind": kind, "physics": physics, "frame": frame,
                             "bodies": bodies, "wheels": wheels})
        if folder == "models":
            lt, sl = _LOAD_TYPE.search(body), _SLOTS.search(body)
            if lt:
                models_by_load.setdefault((lt.group(1).decode(), sl.group(1).decode() if sl else "1"),
                                          lm.group(1).decode().lower())
    for cls, (load, own, physics, frame, bodies) in cargo.items():
        mesh = own or (out.get("cargo_unit_" + cls[len("cargo_"):], {}).get("mesh") if cls.startswith("cargo_") else None) \
            or (models_by_load.get(load) if load else None)
        if mesh:
            out[cls] = {"mesh": mesh, "kind": "cargo", "physics": physics, "frame": frame, "bodies": bodies}
    return out


def frame_matrix(b: bytes, frame: str | None) -> np.ndarray | None:
    """Model-space 4x4 (row-vector convention) of the node named `frame` in a mesh's node tree (the root node
    when `frame` is None: a body without a ModelFrame sits on the mesh's root bone).

    Nodes are {i16 parent, u16 index, u32 children, u32 name length, name, 16 floats local matrix}; the matrix
    of a node is composed with its parents'. None if the node or its chain isn't found."""
    nodes = {}
    for m in _NODE.finditer(b, 0, min(len(b), NODE_SCAN)):
        if m.group(1)[0] != len(m.group(2)) + 1 or m.start() < 8:
            continue
        try:
            parent, index, _ = struct.unpack_from("<hHI", b, m.start() - 8)
            mat = np.array(struct.unpack_from("<16f", b, m.end()), dtype=np.float64).reshape(4, 4)
        except struct.error:
            continue
        if not np.all(np.isfinite(mat)) or abs(mat[3, 3] - 1) > 1e-4 or np.abs(mat[:3, 3]).max() > 1e-4:
            continue
        nodes.setdefault(index, (parent, mat, m.group(2).decode()))
    start = next((i for i, (p, _, n) in nodes.items() if (n == frame if frame else p < 0)), None)
    if start is None:
        return None
    out, i, seen = np.eye(4), start, set()
    while i in nodes and i not in seen:
        seen.add(i)
        parent, mat, _ = nodes[i]
        out = out @ mat
        if parent < 0:
            break
        i = parent
    else:
        return None
    rot = out[:3, :3]
    if abs(abs(np.linalg.det(rot)) - 1) > 1e-2 or np.abs(out[3, :3]).max() > 50:
        return None
    return out


class VehicleModels:
    """Lazy, cached top-down drawings keyed by the game's class names."""

    def __init__(self, paks_dir: str | None):
        self.paks_dir = paks_dir
        self.lock = threading.Lock()
        self.index: dict[str, dict] | None = None
        self.meshes: dict[str, str] | None = None
        self.all_meshes: dict[str, str] = {}
        self.palette: np.ndarray | None = None
        self.cache: dict[str, dict | None] = {}

    def _load(self):
        if self.index is not None:
            return
        self.index, self.meshes = {}, {}
        if not self.paks_dir:
            return
        try:
            with zipfile.ZipFile(os.path.join(self.paks_dir, "initial.pak")) as ini:
                self.index = class_index(ini)
            with zipfile.ZipFile(os.path.join(self.paks_dir, "shared.pak")) as sh:
                for n in sh.namelist():
                    k = n.replace("\\", "/")
                    if k.startswith("[meshes]/landmarks_"):
                        self.meshes[k[len("[meshes]/landmarks_"):].lower()] = n
                    if k.startswith("[meshes]/"):
                        self.all_meshes[k[len("[meshes]/"):].lower()] = n
            self.palette = load_palette(self.paks_dir)
        except (OSError, zipfile.BadZipFile, extract.PakError, ValueError):
            self.index = self.index or {}

    def kinds(self) -> dict[str, str]:
        """class name -> truck | trailer | cargo, for every class that has a drawing."""
        with self.lock:
            self._load()
            return {k: v["kind"] for k, v in self.index.items() if v["kind"] != "model" and v["mesh"] in self.meshes}

    def mesh_classes(self) -> dict[str, tuple[str, str]]:
        """The game's in-memory mesh name -> (class, kind), for every truck, trailer and cargo with a drawing."""
        with self.lock:
            self._load()
            out = {}
            for k, v in sorted(self.index.items()):
                if v["kind"] != "model" and v.get("physics") and v["mesh"] in self.meshes:
                    out.setdefault(v["physics"], (k, v["kind"]))
            return out

    def get(self, cls: str) -> dict | None:
        cls = (cls or "").lower()
        if not NAME_RE.match(cls):
            return None
        with self.lock:
            self._load()
            if cls in self.cache:
                return self.cache[cls]
            entry = self.index.get(cls)
            res = None
            if entry and entry["mesh"] in self.meshes:
                try:
                    with zipfile.ZipFile(os.path.join(self.paks_dir, "shared.pak")) as sh:
                        info = sh.getinfo(self.meshes[entry["mesh"]])
                        if info.file_size <= MAX_MESH:
                            mesh = parse_landmark(sh.read(info))
                            shift = self._landmark_shift(sh, entry, mesh)
                            if shift:                # the map model's origin differs from the 3D model's
                                mesh["pos"][:, 0] += shift
                            frame = self._body_frame(sh, entry)
                            if frame is not None:   # draw in the root body's frame: that is what the game reports
                                mesh["pos"] = (mesh["pos"] - frame[3, :3]) @ frame[:3, :3].T
                            res = top_down(mesh, self.palette)
                            res.update(name=cls, kind=entry["kind"])
                            res.update(self._joints(entry, frame, sh))
                except (OSError, zipfile.BadZipFile, KeyError, MeshError, struct.error, ValueError):
                    res = None
            self.cache[cls] = res
            return res


    def _mesh_head(self, sh: zipfile.ZipFile, entry: dict) -> bytes | None:
        name = self.all_meshes.get(entry.get("physics") or "")
        if not name:
            return None
        try:
            with sh.open(name) as f:
                return f.read(NODE_SCAN)
        except (OSError, KeyError, zipfile.BadZipFile):
            return None

    def _body_frame(self, sh: zipfile.ZipFile, entry: dict) -> np.ndarray | None:
        head = self._mesh_head(sh, entry)
        return frame_matrix(head, entry.get("frame")) if head else None

    def _landmark_shift(self, sh: zipfile.ZipFile, entry: dict, mesh: dict) -> float:
        """Metres to move the map model forward so it lines up with the vehicle's 3D model (whose bones the game's
        positions refer to). Most map models share the 3D model's origin; some (e.g. trailer_sideboard_2, 4.9 m)
        don't. Compared by length-wise extent (mesh header bounding box): when front and rear agree they are averaged,
        otherwise the 3D model has extra parts (ramps, booms) and the end that needs less correction is used."""
        head = self._mesh_head(sh, entry)
        if not head:
            return 0.0
        try:
            xl = struct.unpack_from("<I", head, 0)[0]
            bb = struct.unpack_from("<6f", head, 4 + xl + 8)
        except struct.error:
            return 0.0
        if not all(math.isfinite(v) for v in bb) or not bb[0] < bb[3] or bb[3] - bb[0] > 60:
            return 0.0
        lo, hi = float(mesh["pos"][:, 0].min()), float(mesh["pos"][:, 0].max())
        front, rear = bb[3] - hi, bb[0] - lo
        d = (front + rear) / 2 if abs(front - rear) <= 0.6 else min(front, rear, key=abs)
        return round(d, 3) if 0.15 < abs(d) < 25 else 0.0

    def _joints(self, entry: dict, root, sh) -> dict:
        """Where a trailer's front section swivels ("pivot") and where a truck tows ("hitch"), in metres in the
        drawing's frame (forward, left), from the 3D mesh's bones. Lets the phone bend a drawbar towards the truck."""
        head = self._mesh_head(sh, entry) if root is not None else None
        if not head:
            return {}
        def at(bone):
            m = frame_matrix(head, bone)
            if m is None:
                return None
            p = (m[3, :3] - root[3, :3]) @ root[:3, :3].T
            return [round(float(p[0]), 3), round(float(p[2]), 3)]
        out = {}
        if entry["kind"] == "trailer":
            pivot = at("BoneFrontCart_cdt") or at("BoneHandle_cdt") or at("BoneDrawbar_cdt")
            if pivot and abs(pivot[1]) < 0.1:          # a centred drawbar / front axle (semitrailers don't bend)
                out["pivot"] = pivot
        elif entry["kind"] == "truck":
            hitch = at("BoneHitch_cdt")
            if hitch:
                out["hitch"] = hitch
        return out

    def wheel_points(self, cls: str) -> list[tuple[float, float, float]]:
        """The class file's wheel positions in the root body's frame (forward, up, left)."""
        cls = (cls or "").lower()
        with self.lock:
            self._load()
            key = ("wheels", cls)
            if key in self.cache:
                return self.cache[key]
            entry, out = self.index.get(cls), []
            if entry and entry.get("wheels"):
                try:
                    with zipfile.ZipFile(os.path.join(self.paks_dir, "shared.pak")) as sh:
                        root = self._body_frame(sh, entry)
                    if root is not None:                 # wheel Pos is in mesh coordinates
                        out = [tuple(round(float(v), 3) for v in (np.array(w) - root[3, :3]) @ root[:3, :3].T)
                               for w in entry["wheels"]]
                except (OSError, zipfile.BadZipFile, ValueError):
                    out = []
            self.cache[key] = out
            return out

    def body_bones(self, cls: str) -> dict[str, tuple[float, float, float]]:
        """Where each physics body of a vehicle sits, in metres in the ROOT body's frame (which the drawings use):
        {bone name: (forward, up, left)}. The game may report any of these bodies as the vehicle's position."""
        cls = (cls or "").lower()
        with self.lock:
            self._load()
            key = ("bodies", cls)
            if key in self.cache:
                return self.cache[key]
            entry, out = self.index.get(cls), {}
            if entry and entry.get("bodies"):
                try:
                    with zipfile.ZipFile(os.path.join(self.paks_dir, "shared.pak")) as sh:
                        head = self._mesh_head(sh, entry)
                    root = frame_matrix(head, entry.get("frame")) if head else None
                    if root is not None:
                        out[entry.get("frame") or "root"] = (0.0, 0.0, 0.0)     # the root body is a candidate too
                    for b in entry["bodies"]:
                        m = frame_matrix(head, b) if root is not None else None
                        if m is not None:
                            out[b] = tuple(round(float(v), 3) for v in (m[3, :3] - root[3, :3]) @ root[:3, :3].T)
                except (OSError, zipfile.BadZipFile, ValueError):
                    out = {}
            self.cache[key] = out
            return out


def load_palette(paks_dir: str) -> np.ndarray | None:
    from PIL import Image
    try:
        with zipfile.ZipFile(os.path.join(paks_dir, "shared_textures_base.pak")) as z:
            info = next(i for i in z.infolist() if i.filename.replace("\\", "/") == PALETTE)
            if info.file_size > 1 << 20:
                return None
            px = extract.pct_payload(z.read(info))
        w, h = PALETTE_SIZE
        if len(px) < w * h:
            return None
        return np.asarray(Image.frombytes("RGBA", PALETTE_SIZE, px[: w * h], "bcn", (7,)))
    except (OSError, StopIteration, zipfile.BadZipFile, extract.PakError, ValueError, NotImplementedError):
        return None
