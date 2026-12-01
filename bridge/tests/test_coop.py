"""Co-op check report: session fingerprints (never raw IDs) and the player trucks it lists."""
from trailnav import coop

UID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


class Region:
    perms, start = "rw-p", 0x10000

    def __init__(self, end):
        self.end = end


class Mem:
    def __init__(self, data):
        self.data = data

    def regions(self):
        return [Region(0x10000 + len(self.data))]

    def read_partial(self, a, n):
        return self.data[a - 0x10000: a - 0x10000 + n]


def test_scan_reports_fingerprints_and_names_only():
    blob = (b'{"gameSettings":{"partyUid": "' + UID.upper().lower().encode() + b'"}} PARTY_SESSION_ID ' + UID.encode()
            + b' {"userId":"76561190000000001","provider":1,"platform":0,"nickname":"Driver One"}')
    found, names = coop.scan_session(Mem(blob))
    f = coop.fingerprint(UID)
    assert found["party"] == {f: 1} and found["party-context"] == {f: 1} and found["game-session"] == {}
    assert names == {"Driver One"} and len(f) == 8 and f not in UID
    assert coop.fingerprint(UID.upper()) == f                             # both PCs agree whatever the case


def test_vehicle_lines_list_player_trucks_with_trailers():
    kinds = {"truck_a": "truck", "trailer_b": "trailer"}
    v = lambda m, pos, local=False, driven=False, cargo=(): {"model": m, "pos": pos, "local": local, "driven": driven,
                                                             "cargo": list(cargo)}
    lines = coop.vehicle_lines({"vehicles": [v("truck_a", (0, 0, 0), local=True, driven=True),
                                             v("truck_a", (100, 0, 0), driven=True, cargo=[1]),
                                             v("trailer_b", (108, 0, 0), cargo=[1, 2]),
                                             v("trailer_b", (500, 0, 0)), v("truck_a", (300, 0, 0))]}, kinds)
    assert lines == ["  you: truck_a, cargo on truck: 0", "  other player: truck_a, cargo on truck: 1",
                     "     trailer near it: trailer_b (8.0 m, cargo 2)"]


def test_map_points_finds_every_route_point_object():
    import struct
    CLS = 0x1421F68E0
    blob = bytearray(0x400)
    for off, e, n, refs in ((0x40, 150.0, -300.0, 1), (0x100, 450.0, 75.0, 2), (0x200, 9e9, 0.0, 1), (0x300, 10.0, 10.0, 0)):
        struct.pack_into("<I", blob, off, refs)
        struct.pack_into("<Q", blob, off + 0x30, CLS)
        struct.pack_into("<3f", blob, off + 0x38, e / 150, 0.0, n / 150)

    class M(Mem):
        def read(self, a, n):
            return self.read_partial(a, n)
    assert coop.map_points(M(bytes(blob)), CLS) == [(150, -300), (450, 75)]     # junk and dead objects skipped


def test_compare_two_reports():
    base = "map: level_x\n  party: aaaaaaaa x3\n  party-context: none\n"
    a = base + "  my route point: 10, 20\n  my route point: 30, 40\n  point in memory: 501, 600\n"
    b = base + "  my route point: 500, 600\n  point in memory: 700, 700\n"
    out = coop.compare(a, b)
    assert out[0] == "same map: yes" and "session 'party' shared by both: aaaaaaaa" in out
    assert "A's route points found in the other game's memory: 0 of 2" in out
    assert "B's route points found in the other game's memory: 1 of 1" in out    # within 1.5 m
