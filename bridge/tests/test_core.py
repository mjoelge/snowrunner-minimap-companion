import io
import json
import math
import struct
import zipfile

import numpy as np
import pytest
from PIL import Image

from trailnav.api.pairing import Pairing
from trailnav.api.server import public_manifest
from trailnav.maps import extract
from trailnav.navigation.geometry import distance_bearing
from trailnav.telemetry import pe
from trailnav.telemetry.base import Pose, TelemetryState, angle_diff, norm_heading
from trailnav.telemetry.game import RAW_TO_PUBLIC, to_public
from trailnav.telemetry.mock import MockProvider, ReplayProvider


# ---------------------------------------------------------------- angles / axes
def test_norm_and_diff():
    assert norm_heading(-90) == 270
    assert norm_heading(360) == 0
    assert norm_heading(725) == 5
    assert angle_diff(350, 10) == 20
    assert angle_diff(10, 350) == -20
    assert angle_diff(0, 180) == 180


def test_axis_mapping_is_rotation():
    (a, b), (c, d) = RAW_TO_PUBLIC
    assert sorted(abs(v) for v in (a, b, c, d)) == [0, 0, 1, 1]
    assert a * d - b * c == 1          # proper rotation, never a mirror


def test_to_public_cardinals_verified_mapping():
    # verified on build 26218478: in-game north = raw +z, east = raw +x
    e, n, up, h = to_public((3, 5, 10), (0, 0, 1))
    assert (e, n, up, h) == (3, 10, 5, 0)
    assert to_public((0, 0, 0), (1, 0, 0))[3] == 90
    assert to_public((0, 0, 0), (0, 0, -1))[3] == 180
    assert to_public((0, 0, 0), (-1, 0, 0))[3] == 270


def test_to_public_custom_matrix():
    rot = ((0.0, -1.0), (1.0, 0.0))            # e = -z, n = x
    assert to_public((1, 0, 2), (1, 0, 0), rot) == (-2, 1, 0, 0)


# ---------------------------------------------------------------- manifest affine
def _manifest(w=1000, h=600, mpp=0.5):
    return {"schemaVersion": 1, "levelId": "level_x", "mapRevision": "r", "widthPx": w, "heightPx": h,
            "tileSizePx": 256, "tileFormat": "jpg", "minZoom": 0, "maxZoom": 2, "metersPerPx": mpp,
            "assetSource": "t", "calibrationStatus": "unverified", "imageYAxis": "-z",
            "rawBounds": {"xMin": -250, "xMax": 250, "zMin": -150, "zMax": 150}}


def apply(A, e, n):
    return A[0] * e + A[1] * n + A[2], A[3] * e + A[4] * n + A[5]


def test_affine_matches_raster_layout():
    m = public_manifest(_manifest())
    A = m["publicToPixel"]
    # raw (x, z) -> pixel: px = (x - xMin)/mpp, py = (zMax - z)/mpp ; public from to_public
    for x, z in [(-250, 150), (250, -150), (0, 0), (123.4, -77.7)]:
        e, n, _, _ = to_public((x, 0, z), (1, 0, 0))
        px, py = apply(A, e, n)
        assert px == pytest.approx((x + 250) / 0.5)
        assert py == pytest.approx((150 - z) / 0.5)


def test_affine_inverse_roundtrip_nonsquare():
    A = public_manifest(_manifest(1000, 600))["publicToPixel"]
    det = A[0] * A[4] - A[1] * A[3]
    for e, n in [(0, 0), (37.5, -12.25), (-200, 140)]:
        px, py = apply(A, e, n)
        dx, dy = px - A[2], py - A[5]
        e2, n2 = (A[4] * dx - A[1] * dy) / det, (-A[3] * dx + A[0] * dy) / det
        assert (e2, n2) == pytest.approx((e, n))


def test_affine_not_mirrored_for_y_down_screen():
    A = public_manifest(_manifest())["publicToPixel"]
    assert A[0] * A[4] - A[1] * A[3] < 0     # y-down pixels: a proper rotation has negative det


def test_manifest_rejects_stale_layout():
    m = _manifest()
    del m["imageYAxis"]
    with pytest.raises(ValueError):
        public_manifest(m)


# ---------------------------------------------------------------- telemetry contract
def test_state_validation_and_wire():
    good = TelemetryState("live", "driving", levelId="level_a", pose=Pose(1, 2, 3, 45, 1.0))
    assert good.valid and good.to_wire()["valid"]
    bad = TelemetryState("live", "driving", levelId="level_a", pose=Pose(float("nan"), 2, 3, 45))
    w = bad.to_wire()
    assert not w["valid"] and w["pose"] is None
    nolevel = TelemetryState("live", "driving", pose=Pose(1, 2, 3, 45))
    assert not nolevel.valid
    with pytest.raises(ValueError):
        TelemetryState("simulated", "driving")
    with pytest.raises(ValueError):
        TelemetryState("live", "flying")


def test_mock_is_labelled_and_heading_matches_motion():
    t = [0.0]
    p = MockProvider(level="level_m", radius=100, speed=10, clock=lambda: t[0])
    s0 = p.sample()
    t[0] = 0.5
    s1 = p.sample()
    assert s0.source == "mock" and s1.source == "mock"
    de, dn = s1.pose.eastM - s0.pose.eastM, s1.pose.northM - s0.pose.northM
    travel = norm_heading(math.degrees(math.atan2(de, dn)))
    assert abs(angle_diff(travel, s0.pose.headingDeg)) < 5


def test_replay_requires_valid_samples_and_labels(tmp_path):
    f = tmp_path / "t.jsonl"
    rows = [{"capturedAtUnixMs": 1000 + 100 * i, "valid": True, "levelId": "level_a", "truckKey": "k",
             "pose": {"eastM": i, "northM": 0, "elevationM": 0, "headingDeg": 90, "speedMps": 10}} for i in range(5)]
    f.write_text("\n".join(json.dumps(r) for r in rows))
    p = ReplayProvider(str(f), clock=lambda: 0.0)
    assert p.sample().source == "replay"
    (tmp_path / "e.jsonl").write_text(json.dumps({"valid": False, "pose": None}))
    with pytest.raises(ValueError):
        ReplayProvider(str(tmp_path / "e.jsonl"))


# ---------------------------------------------------------------- navigation
def test_distance_bearing():
    d, b = distance_bearing(0, 0, 0, 100)
    assert (d, b) == (100, 0)
    assert distance_bearing(0, 0, 100, 0)[1] == 90
    assert distance_bearing(0, 0, -1, -1)[1] == pytest.approx(225)


# ---------------------------------------------------------------- pairing
def test_pairing_single_use_expiry_ratelimit():
    t = [0.0]
    p = Pairing(clock=lambda: t[0])
    code = p.issue()
    sid = p.redeem(code, "1.2.3.4")
    assert sid and p.valid_session(sid)
    assert p.redeem(code, "1.2.3.4") is None             # single use
    code2 = p.issue()
    t[0] += Pairing.CODE_TTL + 1
    assert p.redeem(code2, "1.2.3.5") is None             # expired
    t[0] += Pairing.SESSION_TTL
    assert not p.valid_session(sid)                       # session expiry
    for _ in range(Pairing.MAX_ATTEMPTS_PER_MIN):
        p.redeem("wrong-code-xx", "9.9.9.9")
    good = p.issue()
    assert p.redeem(good, "9.9.9.9") is None              # rate limited
    p.revoke(sid)


def test_pairing_sessions_survive_restart_hashed(tmp_path):
    f = tmp_path / "s.json"
    p = Pairing(path=str(f))
    sid = p.redeem(p.issue(), "1.2.3.4")
    assert sid not in f.read_text()                       # only hashes on disk
    p2 = Pairing(path=str(f))
    assert p2.valid_session(sid)
    p2.revoke(sid)
    assert not Pairing(path=str(f)).valid_session(sid)


# ---------------------------------------------------------------- RTTI
def test_vtables_for_synthetic_image():
    base = 0x140000000
    img = bytearray(0x3000)
    name = b".?AVFOO@ns@@\0"
    td = 0x1000
    img[td + 0x10:td + 0x10 + len(name)] = name
    col = 0x2000
    struct.pack_into("<6I", img, col, 1, 0, 0, td, 0, col)
    struct.pack_into("<Q", img, 0x2800, base + col)        # vtable[-1] -> COL
    image = pe.Image(base, len(img), bytes(img), [])
    assert pe.vtables_for(image, ".?AVFOO@ns@@") == [(base + 0x2808, 0)]
    assert pe.vtables_for(image, ".?AVBAR@@") == []


# ---------------------------------------------------------------- synthetic map archive (CI, no game assets)
def _pct(w, h, payload: bytes) -> bytes:
    d = bytearray(0x52)
    d[6:10] = b"TCIP"
    struct.pack_into("<II", d, 0x10, w, h)
    struct.pack_into("<Q", d, 0x36, 0x48)                 # table_end
    struct.pack_into("<H", d, 0x48, 0x00FF)               # marker -> terminal = table_end
    return bytes(d[:0x48 + 6]) + payload + b"\x01\x00" + struct.pack("<I", 0)


def _dds_tile(color):
    buf = io.BytesIO()
    Image.new("RGBA", (64, 64), color).save(buf, "DDS", pixel_format="DXT5")
    return buf.getvalue()


def make_synthetic_pak(path, level="level_test_01"):
    tw = th = 2 * extract.CELL_TEXELS + 1                 # 2x2 baked cells
    hm = np.arange(tw * th, dtype="<u2").tobytes()
    recs = b""
    for i, col in enumerate([(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)]):
        body = b"\x00\x80\x10\x00\x00" + _dds_tile(col)
        recs += struct.pack("<I", len(body)) + body
    stg = struct.pack("<4I", 16, 16, 16, 16 + len(recs)) + recs
    with zipfile.ZipFile(path, "w") as z:
        name = f"[textures]\\pct\\{level}_height_map.pct"
        z.writestr(name, _pct(tw, th, hm))
        z.writestr(name + "_header", _pct(tw, th, b""))
        z.writestr("[scene]\\data.stg", stg)
    return level


def test_extract_synthetic_map(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path / "home"))
    pak = tmp_path / "level_test_01.pak"
    level = make_synthetic_pak(str(pak))
    m = extract.build_level(level, str(pak))
    assert (m["widthPx"], m["heightPx"]) == (256, 256)          # 96 m at 0.375 m/px
    assert m["rawBounds"] == {"xMin": -48.0, "xMax": 48.0, "zMin": -48.0, "zMax": 48.0}
    d, m2 = extract.find_built(level, str(pak))
    assert m2["mapRevision"] == m["mapRevision"]
    img = np.asarray(Image.open(f"{d}/tiles/{m['maxZoom']}/0_0.jpg").convert("RGB")).astype(int)
    # stored row 0 (red, green) is raw zMin = south: after the north-up flip it is at the bottom
    assert img[200, 20, 0] > img[200, 20, 1] + 80 and img[200, 20, 0] > img[200, 20, 2] + 80   # red bottom-left
    assert img[20, 20, 2] > img[20, 20, 0] + 80 and img[20, 20, 2] > img[20, 20, 1] + 80       # blue top-left
    assert extract.build_level(level, str(pak))["buildSeconds"] == m["buildSeconds"]   # cached


def test_extract_rejects_corrupt(tmp_path):
    p = tmp_path / "level_bad.pak"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("[textures]\\pct\\level_bad_height_map.pct_header", b"garbage" * 20)
    with pytest.raises(extract.PakError):
        extract.read_heightmap(extract.Pak(str(p)), "level_bad")


def test_display_state_validation_and_heartbeat(tmp_path):
    from trailnav.navigation.display import DisplayState
    t = [0.0]
    d = DisplayState(str(tmp_path / "d.json"), clock=lambda: t[0])
    assert not d.snapshot()["pcMinimapHost"]["connected"]
    d.host_ping()
    assert d.snapshot()["pcMinimapHost"]["connected"]
    t[0] = 5
    assert not d.snapshot()["pcMinimapHost"]["connected"]          # stale heartbeat
    d.update({"visible": False, "scale": 2})
    assert DisplayState(str(tmp_path / "d.json")).snapshot()["pcMinimap"]["visible"] is False   # persisted
    with pytest.raises(ValueError):
        d.update({"scale": True})


def test_level_name_regex():
    from trailnav.maps.inventory import _NAME_RE
    txt = 'US_01_01_NAME\t\t"Black River"\nlevel_ru_05_01_NAME\t"Factory Grounds"\nUS_01_02_WOODEN_BRIDGE_TSK\t"x"\n'
    assert _NAME_RE.findall(txt) == [("US_01_01", "Black River"), ("ru_05_01", "Factory Grounds")]


def _lps(s: str) -> bytes:
    b = s.encode() + b"\0"
    return struct.pack("<H", len(b)) + b


def test_poi_parser_synthetic():
    from trailnav.maps.pois import name_for, parse_markers, string_table
    rec = (struct.pack("<5f", 362.6, -601.3, 1.0, 0.0, -1.0) + _lps("US_01_01_GARAGE_ENTRANCE")
           + _lps("garageImg30") + _lps("garageImg") + _lps("US_01_01_GARAGE_ENTRANCE"))
    junk = struct.pack("<5f", 1e30, 2, 0, 0, -1) + _lps("BAD_COORD") + _lps("fuelStationImg30") + _lps("fuelStationImg") + _lps("x")
    ms = parse_markers(b"\x00" * 40 + rec + junk + rec)
    assert len(ms) == 1                                   # duplicate ident and bad coordinates dropped
    m = ms[0]
    assert (m["category"], round(m["x"], 1), round(m["z"], 1)) == ("garage", 362.6, -601.3)
    st = string_table('US_01_01_GARAGE_ENTRANCE\t\t"<b>Garage</b>"\n')
    assert name_for(m, st) == "Garage"
    assert name_for(dict(m, nameKey="", id="NOPE"), {}) == "Garage"


def test_vehicle_wire_hidden_when_invalid():
    st = TelemetryState("live", "garage", vehicles=[{"id": "1"}])
    assert st.to_wire()["vehicles"] is None


def test_session_member_regex_and_local_filter():
    from trailnav.telemetry.session import _MEMBER, SessionNames
    blob = (b'xx{"userId":"76561190000000001","provider":1,"platform":0,"nickname":"Driver One"}yy'
            b'{"userId":"76561190000000002","provider":1,"platform":0,"nickname":"Dr\xc3\xb8ver Two"}')
    got = {m.group(1).decode(): m.group(2).decode() for m in _MEMBER.finditer(blob)}
    assert got == {"76561190000000001": "Driver One", "76561190000000002": "Drøver Two"}
    s = SessionNames(proc=None, local_id="76561190000000002")
    s.members = got
    assert s.remote_names() == ["Driver One"]


def test_game_route_hidden_when_invalid():
    st = TelemetryState("live", "loading", gameRoute=[{"eastM": 1, "northM": 2}])
    assert st.to_wire()["gameRoute"] is None


def test_route_search_picks_the_array_at_the_truck_and_rediscovers_stale_slots(monkeypatch):
    """Several look-alike arrays: the one whose first slot is at the truck wins; a slot that keeps failing is
    searched for again (otherwise the phone would report no route for the rest of the session)."""
    import numpy as np
    from trailnav.telemetry import game as G
    r = G.GameReader.__new__(G.GameReader)
    r.route_slot = r.route_cls = None
    r.last_route_scan, r.route_bad_since, r.img, r.proc = -1e9, 0.0, None, None
    r.log = lambda *a: None
    r._persist = lambda: None
    starts = {0x1000: (5.0, 0.0, 5.0), 0x2000: (900.0, 0.0, 900.0)}
    r._data_qwords = lambda: (np.array([0x1000, 0x1008, 0x2000, 0x2008], np.uint64),
                              np.array([0x5000, (3 << 32) | 3, 0x6000, (3 << 32) | 3], np.uint64))
    r._route_at = lambda slot, need_points=False: [(1.0, 0.0, 1.0)] if slot in (0x1000, 0x2000) else None
    monkeypatch.setattr(G, "read_route", lambda p, slot, cls=None: {"start": starts[slot], "cls": 7, "points": [1]})
    assert r.find_route() == ["route:candidates=2"]                        # ambiguous without the truck position
    r.img = type("I", (), {"base": 0})()
    assert r.find_route(near=(0.0, 0.0, 0.0)) == ["route:+0x1000"] and r.route_slot == 0x1000
    # a slot that keeps failing is forgotten and searched again
    r.proc = type("P", (), {"read": lambda s, a, n: b"\0" * 8 + (b"\x01\0\0\0" * 2)})()
    r._route_at = lambda slot, need_points=False: None
    r.last_route_scan = 1e12                                               # no immediate rescan
    assert r.route((0.0, 0.0, 0.0)) is None and r.route_slot == 0x1000     # tolerated briefly
    r.route_bad_since -= G.ROUTE_BAD_S + 1
    assert r.route((0.0, 0.0, 0.0)) is None and r.route_slot is None
    # a cached slot that only ever reads empty is checked against a fresh search
    r.route_slot, r.last_route_scan = 0x2000, -1e9
    r._route_at = lambda slot, need_points=False: [] if slot == 0x2000 else [(1.0, 0.0, 1.0)]
    r._data_qwords = lambda: (np.array([0x1000, 0x1008], np.uint64), np.array([0x5000, (3 << 32) | 3], np.uint64))
    assert r.route((0.0, 0.0, 0.0)) == [(1.0, 0.0, 1.0)] and r.route_slot == 0x1000


@pytest.mark.parametrize("downloads", [True, False])
def test_serve_startup_runs(monkeypatch, tmp_path, downloads):
    """`serve` builds the whole app (as the packaged app does, which also downloads maps) without a game."""
    import argparse
    import uvicorn
    from trailnav.api import server
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    monkeypatch.setattr(server, "find_install", lambda *a: None)
    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: started.append(app))
    server.run(argparse.Namespace(provider="mock", replay_file=None, lan=False, host="127.0.0.1", port=8765, rate=10,
                                  record=None, satellite=str(tmp_path), map_downloads=downloads, game_dir=None))
    assert started and (started[0].state.maps.downloader is not None) == downloads
