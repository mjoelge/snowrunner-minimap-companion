"""packaging/maps.py: where each map's picture comes from, what needs building and publishing."""
import importlib.util
import os
import sys

import pytest
from PIL import Image

PACKAGING = os.path.join(os.path.dirname(__file__), "..", "..", "packaging")


def load(name):
    sys.path.insert(0, PACKAGING)
    spec = importlib.util.spec_from_file_location(name, os.path.join(PACKAGING, name + ".py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def tools(monkeypatch):
    return load("tile_maps"), load("maps")


def render_folder(root, name, colours, done=True):
    d = root / name
    d.mkdir()
    for (j, i), c in colours.items():
        Image.new("RGB", (256, 256), c).save(d / f"tile_{j}_{i}.png")
    if done:
        (d / "DONE").write_text("x")
    return d


GRID = {(0, 0): (255, 0, 0), (0, 1): (0, 255, 0), (1, 0): (0, 0, 255), (1, 1): (255, 255, 0)}


def test_tiles_stitch_row_by_row(tools, tmp_path):
    tm, _ = tools
    d = render_folder(tmp_path, "Place (level_tx)", GRID)
    full = tm.load_render(str(d))
    assert full.size == (512, 512)
    assert full.getpixel((300, 10)) == (0, 255, 0) and full.getpixel((10, 300)) == (0, 0, 255)   # tile_<row>_<column>
    (d / "tile_1_1.png").unlink()
    assert tm.render_tiles(str(d)) == []
    with pytest.raises(ValueError):
        tm.load_render(str(d))


def test_source_priority_and_change_detection(tools, tmp_path, monkeypatch):
    tm, maps = tools
    renders = tmp_path / "renders"; renders.mkdir()
    d = render_folder(renders, "Place (level_tx)", GRID)
    Image.new("RGB", (512, 512)).save(renders / "Place (level_tx).jpg")
    render_folder(renders, "Half (level_half)", {(0, 0): (1, 1, 1)}, done=False)
    s = maps.sources(str(renders))
    assert list(s) == ["level_tx"] and s["level_tx"].kind == "tiles"           # tiles beat the stitched jpg
    # build, then nothing to do until the render changes
    monkeypatch.setattr(tm, "bounds_for", lambda pak, lv: {"xMin": -1.0, "xMax": 1.0, "zMin": -1.0, "zMax": 1.0})
    out = tmp_path / "out"; out.mkdir()
    tmap = maps.built_path(str(out), "level_tx")
    assert maps.needs_build(s["level_tx"], tmap)
    tm.tile_one("level_tx", s["level_tx"].path, "Place", "x.pak", str(out))
    assert not maps.needs_build(maps.sources(str(renders))["level_tx"], tmap)
    Image.new("RGB", (256, 256), (9, 9, 9)).save(d / "tile_0_0.png")
    os.utime(d / "tile_0_0.png", (1, 1))                                        # even with an old timestamp
    assert maps.needs_build(maps.sources(str(renders))["level_tx"], tmap)
    # an edited image wins; it warns when the render is newer
    edits = renders / "edits"; edits.mkdir()
    Image.new("RGB", (512, 512), (5, 5, 5)).save(edits / "Place (level_tx).png")
    os.utime(edits / "Place (level_tx).png", (0, 0))
    e = maps.sources(str(renders))["level_tx"]
    assert e.kind == "edit" and "older than the latest render" in e.note and maps.needs_build(e, tmap)


def test_publish_state_and_names(tools, tmp_path):
    _, maps = tools
    f = tmp_path / "level_tx.tmap"; f.write_bytes(b"abc")
    sha = maps.sha256_file(str(f))
    assert maps.publish_state(str(f), "level_tx", {"level_tx": sha}) == "current"
    assert maps.publish_state(str(f), "level_tx", {"level_tx": "0" * 64}) == "changed"
    assert maps.publish_state(str(f), "level_tx", {}) == "new"
    assert maps.publish_state(str(f), "level_tx", None) == "unknown"
    names = {"level_ru_05_01": "Factory Grounds", "level_us_01_01": "Black River"}
    assert maps.pick(["factory"], names, names) == ["level_ru_05_01"]
    assert maps.pick(["level_us_01_01"], names, names) == ["level_us_01_01"]
    with pytest.raises(SystemExit):
        maps.pick(["level"], names, names)                                      # ambiguous: never guess
