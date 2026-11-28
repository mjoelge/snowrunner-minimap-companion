"""Satellite maps: TIFF tile access, discovery, georeference model, and native tile serving (no game files)."""
import io
import json
import os
import struct

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from trailnav.api.server import create_app
from trailnav.maps import extract, satellite as sat
from trailnav.telemetry.mock import MockProvider

COLORS = [(200, 30, 30), (30, 200, 30), (30, 30, 200), (200, 200, 30)]


def make_tiff(path, nx=2, ny=2, compression=50001, tile=256):
    """Minimal tiled TIFF whose tiles are standalone WebP images (like the MapRunner exports)."""
    tiles = []
    for i in range(nx * ny):
        b = io.BytesIO(); Image.new("RGB", (tile, tile), COLORS[i % 4]).save(b, "WEBP", quality=90)
        tiles.append(b.getvalue())
    tags = [(256, 4, [nx * tile]), (257, 4, [ny * tile]), (258, 3, [8, 8, 8]), (259, 3, [compression]),
            (262, 3, [2]), (277, 3, [3]), (284, 3, [1]), (322, 3, [tile]), (323, 3, [tile]),
            (324, 4, None), (325, 4, [len(t) for t in tiles])]
    n = len(tags)
    ifd_size = 2 + 12 * n + 4
    extra_at = 8 + ifd_size
    blobs, entries, cursor = [], [], extra_at
    data_at = extra_at + sum(len(v) * (2 if t == 3 else 4) for _, t, v in tags if v and len(v) * (2 if t == 3 else 4) > 4) \
        + 4 * len(tiles)
    offsets, o = [], data_at
    for t in tiles:
        offsets.append(o); o += len(t)
    for tag, typ, vals in tags:
        vals = offsets if tag == 324 else vals
        fmt = "H" if typ == 3 else "I"
        raw = struct.pack(f"<{len(vals)}{fmt}", *vals)
        if len(raw) <= 4:
            entries.append(struct.pack("<HHI", tag, typ, len(vals)) + raw.ljust(4, b"\0"))
        else:
            entries.append(struct.pack("<HHII", tag, typ, len(vals), cursor)); blobs.append(raw); cursor += len(raw)
    assert cursor == data_at
    with open(path, "wb") as f:
        f.write(b"II*\0" + struct.pack("<I", 8) + struct.pack("<H", n) + b"".join(entries) + b"\0\0\0\0")
        for bl in blobs:
            f.write(bl)
        for t in tiles:
            f.write(t)
    return tiles


def test_tiff_tiles_raw_and_mosaic(tmp_path):
    p = tmp_path / "m__satellite.tif"
    tiles = make_tiff(p)
    t = sat.TiffTiles(str(p))
    assert (t.width, t.height, t.nx, t.ny) == (512, 512, 2, 2)
    assert t.raw(1, 0) == tiles[1] and t.raw(0, 1) == tiles[2]
    with pytest.raises(IndexError):
        t.raw(2, 0)
    m = t.mosaic(4)
    assert m.shape == (8, 8, 3) and abs(int(m[0, 6, 1]) - 200) < 12 and abs(int(m[6, 0, 2]) - 200) < 12


def test_non_webp_tiff_is_refused(tmp_path):
    p = tmp_path / "x.tif"
    make_tiff(p, compression=5)
    with pytest.raises(sat.SatelliteError):
        sat.TiffTiles(str(p))


def test_discover_reads_level_from_details(tmp_path):
    root = tmp_path / "snowrunner"; root.mkdir()
    det = tmp_path / "details" / "snowrunner"; det.mkdir(parents=True)
    make_tiff(root / "michigan_black-river__satellite.tif")
    (det / "michigan_black-river__satellite.json").write_text(json.dumps(
        {"tile_directory": "https://cdn3.maprunner.info/snowrunner/levels/level_us_01_01/incomplete"}))
    (det / "nowhere__satellite.json").write_text(json.dumps({"tile_directory": "https://x/levels/level_us_09_09/a"}))
    (det / "bad__satellite.json").write_text("{not json")
    assert sat.discover(str(root)) == {"level_us_01_01": str(root / "michigan_black-river__satellite.tif")}


def test_model_square_image_centred_on_terrain(tmp_path, monkeypatch):
    p = tmp_path / "m.tif"; make_tiff(p, nx=4, ny=4)
    monkeypatch.setattr(extract, "pct_dims", lambda pak, name: (4033, 2017))      # 2016 x 1008 m terrain
    m = sat.model(None, "level_x", sat.TiffTiles(str(p)))
    assert m["terrainM"] == [2016.0, 1008.0]
    assert m["metersPerPx"] == pytest.approx(2016 / 1024) and m["x0"] == -1008 and m["z1"] == 1008


def test_native_tile_served_from_the_tiff(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path / "home"))
    p = tmp_path / "m.tif"; tiles = make_tiff(p)
    t = sat.TiffTiles(str(p))
    d = tmp_path / "built"; (d / "tiles" / "0").mkdir(parents=True)
    Image.new("RGB", (256, 256)).save(d / "tiles" / "0" / "0_0.webp", "WEBP")
    man = {"levelId": "level_us_01_01", "mapRevision": "r1", "tileFormat": "webp", "minZoom": 0, "maxZoom": 1,
           "native": {"path": str(p), "stamp": t.stamp, "zoom": 1}}
    app = create_app(MockProvider(level="mock_level"), {}, 8765, lan=False)
    app.state.maps.status["level_us_01_01"] = {"state": "ready", "dir": str(d), "manifest": man}
    h = {"host": "127.0.0.1:8765"}
    with TestClient(app) as c:
        c.post("/api/v1/pair", json={"code": app.state.pairing.issue()}, headers={"origin": "http://127.0.0.1:8765", **h})
        r = c.get("/api/v1/maps/level_us_01_01/tiles/1/1/1?rev=r1", headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content == tiles[3]
        assert "immutable" in r.headers["cache-control"]
        r = c.get("/api/v1/maps/level_us_01_01/tiles/0/0/0", headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
        assert c.get("/api/v1/maps/level_us_01_01/tiles/1/2/0", headers=h).status_code == 404       # outside grid
        man["native"]["stamp"] = "changed"                                                         # file replaced
        assert c.get("/api/v1/maps/level_us_01_01/tiles/1/0/0", headers=h).status_code == 404


def test_failed_build_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path / "home"))
    p = tmp_path / "m.tif"; make_tiff(p, nx=2, ny=1)                    # not square -> refused
    pak = tmp_path / "level_x.pak"; pak.write_bytes(b"not a zip but stat-able")
    monkeypatch.setattr(extract, "Pak", lambda path: None)
    monkeypatch.setattr(extract, "pct_dims", lambda pak, name: (4033, 4033))
    with pytest.raises(sat.SatelliteError):
        sat.build("level_x", str(pak), str(p), log=lambda *a: None)
    assert sat.failed_marker("level_x", str(pak), str(p))
