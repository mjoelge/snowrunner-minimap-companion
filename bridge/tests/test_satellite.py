"""Satellite map packs: discovery, image access, georeference model, builds and tile serving (no game files)."""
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
    """Minimal tiled TIFF whose tiles are standalone WebP images."""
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


def test_pack_discovery_and_meta(tmp_path):
    root = tmp_path / "satellite"; root.mkdir()
    Image.new("RGB", (256, 256)).save(root / "a.png")
    Image.new("RGB", (256, 256)).save(root / "level_us_02_01.jpg")            # by file name
    Image.new("RGB", (256, 256)).save(root / "notes.png")                     # not a level: ignored
    (tmp_path / "outside.png").write_bytes(b"x")
    (root / "maps.json").write_text(json.dumps({
        "name": "Test pack", "license": "CC BY 4.0", "attribution": "Imagery: Someone",
        "maps": {"level_us_01_01": {"file": "a.png", "bounds": {"xMin": -10, "xMax": 10, "zMin": -10, "zMax": 10}},
                 "level_us_03_01": {"file": "../outside.png"},                 # outside the pack: refused
                 "level_us_04_01": {"file": "missing.png"},
                 "../evil": {"file": "a.png"}}}))
    found = sat.discover(str(root))
    assert found == {"level_us_01_01": str(root / "a.png"), "level_us_02_01": str(root / "level_us_02_01.jpg")}
    m = sat.pack_meta(found["level_us_01_01"])
    assert m["name"] == "Test pack" and m["attribution"] == "Imagery: Someone" and m["license"] == "CC BY 4.0"
    assert m["bounds"] == {"xMin": -10.0, "xMax": 10.0, "zMin": -10.0, "zMax": 10.0}
    assert "bounds" not in sat.pack_meta(found["level_us_02_01"])
    assert sat.discover(str(tmp_path / "nope")) == {}


def test_plain_image_source(tmp_path):
    p = tmp_path / "level_x.png"
    Image.new("RGB", (300, 300), (10, 200, 30)).save(p)
    t = sat.open_source(str(p))
    assert isinstance(t, sat.PlainImage) and (t.width, t.nx, t.square) == (512, 2, True)   # next power-of-two grid
    assert t.mosaic(4).shape == (8, 8, 3) and t.image().size == (512, 512)
    q = tmp_path / "wide.png"; Image.new("RGB", (512, 256)).save(q)
    assert not sat.open_source(str(q)).square
    (tmp_path / "junk.png").write_bytes(b"not an image")
    with pytest.raises(sat.SatelliteError):
        sat.open_source(str(tmp_path / "junk.png"))


def test_build_plain_image_with_pack_bounds(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path / "home"))
    root = tmp_path / "satellite"; root.mkdir()
    Image.new("RGB", (512, 512), (90, 120, 60)).save(root / "level_tx.webp")
    (root / "maps.json").write_text(json.dumps({"attribution": "Imagery: Someone", "license": "CC0",
        "maps": {"level_tx": {"file": "level_tx.webp", "bounds": {"xMin": -256, "xMax": 256, "zMin": -256, "zMax": 256}}}}))
    pak = tmp_path / "level_tx.pak"; pak.write_bytes(b"stat-able")

    class NoPak:
        def read(self, name):
            raise extract.PakError("missing")
    monkeypatch.setattr(extract, "Pak", lambda path: NoPak())
    monkeypatch.setattr(extract, "read_heightmap", lambda p, level: __import__("numpy").zeros((65, 65), "float32"))
    man = sat.build("level_tx", str(pak), str(root / "level_tx.webp"), log=lambda *a: None)
    assert man["calibrationStatus"] == "pack-georeferenced" and "native" not in man
    assert man["attribution"] == "Imagery: Someone · CC0" and man["metersPerPx"] == 1.0
    assert man["rawBounds"] == {"xMin": -256.0, "xMax": 256.0, "zMin": -256.0, "zMax": 256.0}
    d, again = sat.find_built("level_tx", str(pak), str(root / "level_tx.webp"))
    assert again["mapRevision"] == man["mapRevision"]
    assert os.path.isfile(os.path.join(d, "tiles", str(man["maxZoom"]), "1_1.webp"))       # full zoom cut too
    assert os.path.isfile(os.path.join(d, "tiles", "0", "0_0.webp"))
    from trailnav.api.server import public_manifest
    assert public_manifest(man)["attribution"] == "Imagery: Someone · CC0"                  # credit reaches the map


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
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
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


def test_tiled_map_round_trip(tmp_path, monkeypatch):
    """packaging/tile_maps.py -> discovery (a .tmap wins over an image) -> manifest without processing -> tiles."""
    import importlib.util
    import numpy as np
    spec = importlib.util.spec_from_file_location("tile_maps", os.path.join(os.path.dirname(__file__), "..", "..",
                                                                             "packaging", "tile_maps.py"))
    tm = importlib.util.module_from_spec(spec); spec.loader.exec_module(tm)
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path / "home"))
    renders = tmp_path / "renders"; renders.mkdir()
    img = Image.new("RGB", (512, 512), (200, 30, 30)); img.paste((30, 200, 30), (256, 0, 512, 256))
    img.save(renders / "Test Place (level_tx).jpg", quality=95)
    Image.new("RGB", (256, 256)).save(renders / "level_tx.png")                   # the named render wins
    assert tm.find_renders(str(renders))["level_tx"][1] == "Test Place"
    monkeypatch.setattr(tm, "bounds_for", lambda pak, level: {"xMin": -100.0, "xMax": 100.0, "zMin": -100.0, "zMax": 100.0})
    out = tmp_path / "pack"; out.mkdir()
    level, _, size = tm.tile_one("level_tx", str(renders / "Test Place (level_tx).jpg"), "Test Place", "x.pak", str(out))
    assert level == "level_tx" and size > 0
    Image.new("RGB", (256, 256)).save(out / "level_tx.png")
    found = sat.discover(str(out))
    assert found["level_tx"].endswith("level_tx.tmap")
    t = sat.open_source(found["level_tx"])
    assert isinstance(t, sat.TiledPack) and (t.width, t.max_zoom) == (512, 1)
    assert sat.pack_meta(found["level_tx"])["attribution"]                        # credit travels inside the file

    class NoPak:
        def read(self, name):
            raise extract.PakError("missing")
    monkeypatch.setattr(extract, "Pak", lambda path: NoPak())
    monkeypatch.setattr(extract, "read_heightmap", lambda p, level: np.zeros((65, 65), "float32"))
    pak = tmp_path / "level_tx.pak"; pak.write_bytes(b"stat-able")
    man = sat.build("level_tx", str(pak), found["level_tx"], log=lambda *a: None)
    assert man["metersPerPx"] == pytest.approx(200 / 512) and man["maxZoom"] == 1 and man["pack"]["path"]
    app = create_app(MockProvider(level="mock_level"), {}, 8765, lan=False)
    d, _ = sat.find_built("level_tx", str(pak), found["level_tx"])
    app.state.maps.status["level_us_01_01"] = {"state": "ready", "dir": d, "manifest": {**man, "levelId": "level_us_01_01"}}
    h = {"host": "127.0.0.1:8765"}
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        c.post("/api/v1/pair", json={"code": app.state.pairing.issue()}, headers={"origin": "http://127.0.0.1:8765", **h})
        r = c.get(f"/api/v1/maps/level_us_01_01/tiles/1/1/0?rev={man['mapRevision']}", headers=h)
        assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
        px = Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((100, 100))
        assert px[1] > 150 and px[0] < 90                                            # the green top-right tile
        assert c.get("/api/v1/maps/level_us_01_01/tiles/0/0/0", headers=h).status_code == 200
        assert c.get("/api/v1/maps/level_us_01_01/tiles/1/2/0", headers=h).status_code == 404


def test_missing_and_updated_maps_are_downloaded(tmp_path, monkeypatch):
    """A map is fetched when missing, again when a newer one is published, never over the user's own files."""
    import hashlib
    import zipfile
    from trailnav.maps import download as dl

    def tmap(level, tag):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("meta.json", json.dumps({"format": 1, "levelId": level, "widthPx": 256, "tilePx": 256,
                                                "maxZoom": 0, "tag": tag}))
        return b.getvalue()
    release = {"level_tx": tmap("level_tx", 1), "level_other": tmap("level_wrong", 1), "level_bad": tmap("level_bad", 1)}
    online = [True]

    def fake_open(url, timeout):
        """The release API and the asset downloads, without a network."""
        if not online[0]:
            raise OSError("offline")
        if "/releases/tags/" in url:
            assets = [{"name": k + ".tmap", "digest": "sha256:" + ("0" * 64 if k == "level_bad"
                       else hashlib.sha256(v).hexdigest())} for k, v in release.items()]
            return io.BytesIO(json.dumps({"assets": assets}).encode())
        assert url.startswith("https://github.com/") and "/releases/download/" in url
        return io.BytesIO(release[url.rsplit("/", 1)[1][:-5]])
    monkeypatch.setattr(dl, "_open", fake_open)
    dest = str(tmp_path / "sat")
    d = dl.MapDownloader(dest, log=lambda *a: None)
    assert d.wanted("level_tx") and not d.wanted("level_tx") and not d.wanted("../evil")
    first = d.fetch("level_tx")
    assert first.endswith(".tmap") and sat.discover(dest) == {"level_tx": first}
    assert d.fetch("level_tx", first) is None                              # up to date: nothing downloaded again
    assert d.fetch("level_other") is None and d.fetch("level_bad") is None  # wrong contents / checksum mismatch
    assert d.fetch("level_unpublished") is None
    # a newer version is published: the next start fetches it and drops the old file
    release["level_tx"] = tmap("level_tx", 2)
    d2 = dl.MapDownloader(dest, log=lambda *a: None)
    assert d2.wanted("level_tx", first)
    second = d2.fetch("level_tx", first)
    assert second and second != first and not os.path.exists(first)
    assert sat.discover(dest) == {"level_tx": second}
    assert not d2.wanted("level_mine", str(tmp_path / "mine" / "level_mine.tmap"))   # not ours: never replaced
    # no connection: keep what is there
    online[0] = False
    assert dl.MapDownloader(dest, log=lambda *a: None).fetch("level_tx", second) is None and os.path.exists(second)


def test_start_up_check_and_one_click_download(tmp_path, monkeypatch):
    """The start-up check lists the installed levels whose map is missing or outdated; one download fetches them all."""
    import hashlib
    import time
    import zipfile
    from trailnav.maps import download as dl

    def tmap(level, tag):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("meta.json", json.dumps({"format": 1, "levelId": level, "widthPx": 256, "tilePx": 256,
                                                "maxZoom": 0, "tag": tag}))
        return b.getvalue()
    release = {"level_aa": tmap("level_aa", 1), "level_bb": tmap("level_bb", 1), "level_cc": tmap("level_cc", 1),
               "level_notinstalled": tmap("level_notinstalled", 1)}
    online = [True]

    def fake_open(url, timeout):
        if not online[0]:
            raise OSError("offline")
        if "/releases/tags/" in url:
            assets = [{"name": k + ".tmap", "size": len(v), "digest": "sha256:" + hashlib.sha256(v).hexdigest()}
                      for k, v in release.items()]
            return io.BytesIO(json.dumps({"assets": assets}).encode())
        return io.BytesIO(release[url.rsplit("/", 1)[1][:-5]])
    monkeypatch.setattr(dl, "_open", fake_open)

    def wait(sync, *states):
        for _ in range(200):
            if sync.snapshot()["state"] in states and not sync.busy:
                return sync.snapshot()
            time.sleep(0.02)
        raise AssertionError(sync.snapshot())

    dest = str(tmp_path / "sat")
    d = dl.MapDownloader(dest, log=lambda *a: None)
    old_a = d.fetch("level_aa")                                  # level_a downloaded earlier...
    release["level_aa"] = tmap("level_aa", 2)                     # ...and since republished
    mine = tmp_path / "mine" / "level_cc.tmap"                   # the user's own level_c map: left alone
    mine.parent.mkdir()
    mine.write_bytes(b"own")
    have = {"level_aa": old_a, "level_cc": str(mine)}
    adopted = []
    installed = ["level_aa", "level_bb", "level_cc", "level_unpublished"]
    sync = dl.SatelliteSync(dl.MapDownloader(dest, log=lambda *a: None), installed, have,
                            on_new=lambda lv, p: adopted.append(lv), log=lambda *a: None)
    assert sync.start_check()
    st = wait(sync, "needed")
    assert st["missing"] == ["level_bb"] and st["outdated"] == ["level_aa"]
    assert st["bytes"] == len(release["level_aa"]) + len(release["level_bb"])
    assert sync.start_download()
    st = wait(sync, "done")
    assert st["doneBytes"] == st["bytes"] and sorted(adopted) == ["level_aa", "level_bb"]
    assert sat.discover(dest) == {"level_aa": have["level_aa"], "level_bb": have["level_bb"]}
    assert have["level_aa"] != old_a and not os.path.exists(old_a) and have["level_cc"] == str(mine)
    sync.start_check()
    assert wait(sync, "ok")["missing"] == []
    online[0] = False
    sync.start_check()
    assert wait(sync, "offline")
    assert dl.SatelliteSync(None, installed, {}).snapshot()["state"] == "disabled"
