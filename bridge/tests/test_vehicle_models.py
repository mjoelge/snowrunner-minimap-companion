"""Top-down vehicle drawings (landmark meshes) and learning which vehicle / cargo an object is."""
import struct
import zipfile

import numpy as np
from fastapi.testclient import TestClient

from trailnav import vehicle_models as vm
from trailnav.api.server import create_app
from trailnav.telemetry import vehicle_ident as vid
from trailnav.telemetry.mock import MockProvider

DECL = [(0, 0, 2, 0, 0, 0), (0, 12, 1, 0, 5, 0), (0, 20, 8, 0, 5, 1), (0, 24, 8, 0, 5, 2)]


def landmark(verts, tris, normals, translate=(0.0, 0.0, 0.0)):
    """A mesh in the observed layout: xml, header, one node with a matrix, submesh table, D3D9 decl, data."""
    xml = b'<CombineXMesh>\n</CombineXMesh>\n\0'
    m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *translate, 1]
    out = struct.pack("<I", len(xml)) + xml + struct.pack("<II6f", 0x0133EF63, 1, *([0.0] * 6))
    out += struct.pack("<IHHI", 1, 0xFFFE, 0, 1) + struct.pack("<I", 4) + b"lmk\0" + struct.pack("<16f", *m)
    out += struct.pack("<II", len(verts), len(tris)) + b"\0" * 24
    out += struct.pack("<I", 1) + struct.pack("<5I", 0, 0, len(tris), 0, len(verts))
    out += struct.pack("<I", len(DECL)) + b"".join(struct.pack("<HHBBBB", *e) for e in DECL)
    out += bytes.fromhex("ff00000011000000")
    for (x, y, z), (nx, ny, nz) in zip(verts, normals):
        n = bytes(int(round((c + 1) * 127.5)) for c in (nx, ny, nz)) + b"\xff"
        out += struct.pack("<3f2f", x, y, z, 0.07, 0.07) + n + b"\x80\x00\x80\x00"
    out += b"".join(struct.pack("<3H", *t) for t in tris) + b"\0" * 28
    return out


# a 4 m x 2 m box roof at 1.5 m (two triangles, wound either way) and a floor that must be dropped
VERTS = [(2, 1.5, 1), (2, 1.5, -1), (-2, 1.5, -1), (-2, 1.5, 1), (2, 0, 1), (2, 0, -1), (-2, 0, -1)]
UP, DOWN = (0, 1, 0), (0, -1, 0)
NORMALS = [UP] * 4 + [DOWN] * 3
TRIS = [(0, 1, 2), (0, 3, 2), (4, 5, 6)]


def test_parse_and_top_down():
    mesh = vm.parse_landmark(landmark(VERTS, TRIS, NORMALS, translate=(0.5, 0, 0)))
    assert mesh["pos"].shape == (7, 3) and mesh["tris"].tolist() == [list(t) for t in TRIS]
    assert mesh["pos"][0].tolist() == [2.5, 1.5, 1.0]                      # node matrix applied
    pal = np.zeros((128, 128, 4), np.uint8)
    pal[:, :, :3] = (48, 73, 225)                                          # "unused" fill colour
    pal[0:16, 0:16, :3] = (200, 100, 50)                                   # the swatch the UVs point at
    d = vm.top_down(mesh, pal)
    assert len(d["tris"]) == 2                                             # roof only, floor culled
    assert d["bounds"] == [-1.5, 2.5, -1.0, 1.0]
    assert all(c.startswith("#") and c != "#000000" for c in d["colors"])
    assert d["tris"][0][1:3] == [250, 100]                                 # cm, (forward, left)
    try:
        vm.parse_landmark(b"\0" * 64)
        assert False
    except vm.MeshError:
        pass


def test_class_index_and_endpoint(tmp_path, monkeypatch):
    with zipfile.ZipFile(tmp_path / "initial.pak", "w") as z:
        z.writestr("[media]\\classes\\trucks\\my_truck.xml", '<Truck><PhysicsModel Mesh="trucks/My_Truck"/><Landmark Mesh="landmarks/my_truck_lmk"/></Truck>')
        z.writestr("[media]\\_dlc\\x\\classes\\trucks\\trailers\\my_trailer.xml", '<Truck><Landmark Mesh="landmarks/tr_lmk"/></Truck>')
        z.writestr("[media]\\classes\\trucks\\cargo\\cargo_planks_2.xml", '<TruckAddon><PhysicsModel Mesh="trucks/cargo/cargo_planks_2"/><InstallSlot CargoLength="2" CargoType="CargoPlanks"/></TruckAddon>')
        z.writestr("[media]\\classes\\models\\cargo_unit_boxes.xml", '<ModelBrand><GameData PackSlotsNumber="2" LoadType="CargoPlanks"/><Landmark Mesh="landmarks/boxes_lmk"/></ModelBrand>')
    with zipfile.ZipFile(tmp_path / "shared.pak", "w") as z:
        for n in ("my_truck_lmk", "tr_lmk", "boxes_lmk"):
            z.writestr(f"[meshes]\\landmarks_{n}", landmark(VERTS, TRIS, NORMALS))
    models = vm.VehicleModels(str(tmp_path))
    assert models.kinds() == {"my_truck": "truck", "my_trailer": "trailer", "cargo_planks_2": "cargo"}
    assert models.get("cargo_planks_2")["kind"] == "cargo"                # via the cargo model's load type
    assert models.mesh_classes() == {"trucks_my_truck": ("my_truck", "truck"),       # as the game names meshes
                                     "trucks_cargo_cargo_planks_2": ("cargo_planks_2", "cargo")}
    assert models.get("Nope/../x") is None and models.get("cargo_unit_missing") is None
    monkeypatch.setattr("trailnav.api.server.lan_ip", lambda: "192.168.1.5")
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    app = create_app(MockProvider(level="level_tx"), {"level_tx": "x.pak"}, 8765, lan=True, models=models)
    with TestClient(app) as c:
        h = {"host": "127.0.0.1:8765"}
        assert c.get("/api/v1/models/my_truck", headers=h).status_code == 401             # paired devices only
        origin = {"origin": "http://127.0.0.1:8765", **h}
        assert c.post("/api/v1/pair", json={"code": app.state.pairing.issue()}, headers=origin).status_code == 200
        r = c.get("/api/v1/models/my_truck", headers=h)
        assert r.status_code == 200 and r.json()["name"] == "my_truck" and r.json()["kind"] == "truck"
        assert c.get("/api/v1/models/unknown_truck", headers=h).status_code == 404
        assert c.get("/api/v1/models/..%2Fx", headers=h).status_code == 404


def test_mock_wire_carries_models():
    st = MockProvider(level="level_tx", truck_model="my_truck", trailer=("my_trailer", 8.0),
                      cargo=[("cargo_planks_2", -1.0)]).sample()
    d = st.to_wire()
    assert d["truckModel"] == "my_truck" and d["vehicles"][0]["model"] == "my_trailer"
    assert d["cargo"][0]["on"] == "self" and d["cargo"][0]["model"] == "cargo_planks_2"


class Mem:
    def __init__(self):
        self.m = {}

    def put(self, a, b):
        for i, x in enumerate(b):
            self.m[a + i] = x

    def read_partial(self, a, n):
        out = bytearray()
        for i in range(n):
            if a + i not in self.m:
                break
            out.append(self.m[a + i])
        return bytes(out)

    def read(self, a, n):
        b = self.read_partial(a, n)
        return b if len(b) == n else None

    def u64(self, a):
        b = self.read(a, 8)
        return struct.unpack("<Q", b)[0] if b else None


MESHES = {"trucks_pacific_p512": ("pacific_p512", "truck"), "trucks_cargo_cargo_wooden_planks_1": ("cargo_wooden_planks_1", "cargo")}


def msvc(mem, at, text, heap):
    """Write an MSVC std::string at `at` (inline when short, else on the 'heap' at `heap`)."""
    raw = text.encode()
    if len(raw) < 16:
        mem.put(at, raw.ljust(16, b"\0") + struct.pack("<QQ", len(raw), 15))
    else:
        mem.put(heap, raw + b"\0")
        mem.put(at, struct.pack("<Q", heap) + b"\0" * 8 + struct.pack("<QQ", len(raw), 31))


def test_mesh_name_chain():
    """vehicle +0x60 -> body model (vtable A) +0x60 -> XMESH (vtable X) +0x10 std::string mesh name."""
    mem = Mem()
    VA, VX = 0x140001000, 0x140002000
    vehicles = []
    for i, name in enumerate(["trucks_pacific_p512", "trucks_cargo_cargo_wooden_planks_1", "trucks_unknown_thing"]):
        t, m, x = 0x10000000 + i * 0x10000, 0x20000000 + i * 0x10000, 0x30000000 + i * 0x10000
        mem.put(t, b"\0" * 0x400)
        mem.put(m, struct.pack("<Q", VA) + b"\0" * 0x1F8)
        mem.put(x, struct.pack("<Q", VX) + b"\0" * 0x78)
        mem.put(t + 0x60, struct.pack("<Q", m))
        mem.put(m + 0x60, struct.pack("<Q", x))
        msvc(mem, x + 0x10, name, 0x40000000 + i * 0x1000)
        vehicles.append(t)
    assert vid.learn_pointer(mem, vehicles, {VA}) == (0x60, "3/3")
    models = [mem.u64(t + 0x60) for t in vehicles]
    assert vid.learn_pointer(mem, models, {VX}, 0x200)[0] == 0x60
    xs = [mem.u64(m + 0x60) for m in models]
    assert vid.learn_string(mem, xs, MESHES)[0] == 0x10                  # 2 of 3 known: enough
    assert vid.msvc_string(mem, xs[0] + 0x10) == "trucks_pacific_p512"
    msvc(mem, 0x50000000, "short", 0)
    assert vid.msvc_string(mem, 0x50000000) == "short"                  # inline (small string)
    mem.put(0x50000000 + 16, struct.pack("<QQ", 40, 15))                 # size > capacity: not a string
    assert vid.msvc_string(mem, 0x50000000) is None
    assert vid.learn_pointer(mem, vehicles, {0x999})[0] is None          # no such class: nothing learned


def test_addon_vector_and_transform():
    mem = Mem()
    truck, vt = 0x30000000, 0x140000000
    addons = [0x31000000, 0x31001000]
    for a in addons:
        mem.put(a, struct.pack("<Q", vt) + b"\0" * 0x80)
    mem.put(truck, b"\0" * 0x100)
    mem.put(0x32000000, struct.pack("<2Q", *addons))
    mem.put(truck + 0x58, struct.pack("<3Q", 0x32000000, 0x32000010, 0x32000010))
    assert vid.find_addon_vector(mem, truck, lambda a: mem.u64(a) == vt) == 0x58
    assert vid.read_vector(mem, truck + 0x58) == addons
    c, s = np.cos(0.3), np.sin(0.3)
    m = [c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, 105.0, 3.0, -40.0, 1]
    pos, fwd = vid.rigid_transform(struct.pack("<16f", *m), (100.0, 2.0, -42.0))
    assert abs(pos[0] - 105) < 1e-4 and abs(fwd[0] - c) < 1e-6
    assert vid.rigid_transform(struct.pack("<16f", *m), (900.0, 0, 0)) is None       # far from the vehicle
    m[0] = 2.0
    assert vid.rigid_transform(struct.pack("<16f", *m), (100.0, 2.0, -42.0)) is None  # not a rotation


def test_body_frame_from_mesh_nodes():
    """The reported position is the root body's bone; drawings are shifted into that frame."""
    def node(parent, index, children, name, t):
        m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *t, 1]
        return struct.pack("<hHI", parent, index, children) + struct.pack("<I", len(name) + 1) + name.encode() + b"\0" \
            + struct.pack("<16f", *m)
    blob = b"\0" * 32 + node(-2, 0, 1, "BoneChassis_cdt", (-2.9, 1.2, 0)) + node(0, 1, 0, "BoneCabin_cdt", (5.5, 0, 0))
    assert np.allclose(vm.frame_matrix(blob, "BoneChassis_cdt")[3, :3], [-2.9, 1.2, 0], atol=1e-5)
    assert np.allclose(vm.frame_matrix(blob, "BoneCabin_cdt")[3, :3], [2.6, 1.2, 0], atol=1e-5)   # composed
    assert np.allclose(vm.frame_matrix(blob, None)[3, :3], [-2.9, 1.2, 0], atol=1e-5)              # root bone
    assert vm.frame_matrix(blob, "BoneMissing") is None


def test_pick_reported_body():
    """The game reports some vehicles at a body other than the root (the M917 at its cab): found from where
    the vehicle's other bodies sit. Bones and observations are the live values from Black River."""
    m917 = {"BoneChassis_cdt": (0.0, 0.0, 0.0), "BoneCabin_cdt": (4.765, 0.238, 0.0), "BoneHitch_cdt": (-2.155, -0.038, 0.0)}
    seen = [(-4.77, -0.24, 0.01), (-4.76, -0.24, 0.0), (0.0, 0.0, 0.0), (-4.94, -0.07, 0.0)]
    assert vid.pick_reported_body(m917, seen) == ("BoneCabin_cdt", 3)
    ramps = {"root": (0.0, 0.0, 0.0), "BoneCargo_2_cdt": (2.559, 0, 0), "BoneCargo_3_cdt": (5.118, 0, 0),
             "BoneCargo_4_cdt": (7.677, 0, 0)}
    assert vid.pick_reported_body(ramps, [(7.59, 0.0, 0.02), (5.04, 0, 0), (2.48, 0, 0), (-0.08, 0, 0)]) == ("root", 3)
    # live Black River values for trailer_flatbed_special_2: equal bone spacing made BoneCargo_2 look right,
    # but the wheels sit exactly where the class file puts them relative to the root
    special = {"root": (0.0, 0.0, 0.0), "BoneCargo_2_cdt": (2.56, 0.0, 0.0), "BoneHandle_cdt": (3.76, 0.0, 0.0)}
    wheels = [(-1.37, -0.8, 0.955), (-0.05, -0.8, 0.955), (-1.37, -0.8, -0.955), (-0.05, -0.8, -0.955)]
    seen = [(-1.37, -0.86, -0.96), (-0.05, -0.86, 0.95), (3.76, -0.04, 0.0), (-2.56, 0.0, 0.0)]
    assert vid.pick_reported_body(special, seen, wheels=wheels)[0] == "root"
    # a partial read of a trailer (legs only, no wheels) must not teach an offset
    legs = {"root": (0.0, 0.0, 0.0), "BoneLegLeft_cdt": (-2.75, -0.6, 1.07), "BoneCargo_2_cdt": (2.56, 0.0, 0.0)}
    assert vid.pick_reported_body(legs, [(2.75, 0.6, 0.0), (5.31, 0.6, 0.0)], wheels=wheels, require_wheel=True) == (None, 0)
    assert vid.pick_reported_body(m917, []) == (None, 0)                     # no evidence: callers use the root
    assert vid.pick_reported_body(m917, [(9.0, 0, 0)]) == (None, 0)
