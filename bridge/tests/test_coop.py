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
