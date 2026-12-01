"""Game-art asset serving (allow-list, size check) and the exploration (fog of war) projection."""
import io
import json
import struct

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from trailnav import ui_assets
from trailnav.api.server import create_app
from trailnav.maps.exploration import COVERED, Exploration, MarkerProgress
from trailnav.telemetry.mock import MockProvider


def test_unknown_or_unavailable_assets_are_204(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    app = create_app(MockProvider(level="mock_level"), {}, 8765, lan=False,
                     ui=ui_assets.UIAssets(str(tmp_path)))            # no gfx.pak there
    h = {"host": "127.0.0.1:8765"}
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        assert c.get("/ui/icon-garage.png", headers=h).status_code == 204
        assert c.get("/ui/not-an-asset.png", headers=h).status_code == 204
        assert c.get("/ui/..%2Fsecret.png", headers=h).status_code in (204, 404)
        assert c.get("/static/fonts/barlow-condensed-700-latin.woff2", headers=h).status_code == 200
        assert c.get("/static/fonts/app.js", headers=h).status_code == 404            # fonts route is allow-listed


def test_asset_size_mismatch_is_refused(monkeypatch):
    a = ui_assets.UIAssets("/nonexistent")
    a.path = "x"

    class FakePak:
        z = type("Z", (), {"__enter__": lambda s: s, "__exit__": lambda s, *e: None})()

        def info(self, n):
            return type("I", (), {"file_size": 10})()

        def read(self, n):
            return b""
    monkeypatch.setattr(ui_assets.extract, "Pak", lambda p: FakePak())
    monkeypatch.setattr(ui_assets.extract, "pct_dims", lambda pak, n: (1, 1))    # a game update changed the atlas
    assert a.get("icon-garage") is None and a.get("brush-mask") is None


def grid():
    # 4 x 4 cells over raw x in [0, 40), z in [0, 40); rows increase with z. Explored: x < 20 (255), fringe 128.
    cells = bytes([255, 255, 128, 0] * 4)
    return Exploration.from_grid((4, 4), (0.0, 0.0, 40.0, 40.0), cells)


def test_exploration_lookup():
    e = grid()
    assert e.value(5, 35) == 255 and e.value(25, 5) == 128 and e.value(35, 20) == 0
    assert e.value(-1, 5) == 0 and e.value(5, 40) == 0                  # outside: unexplored
    assert COVERED.value(5, 5) == 0
    assert grid().revision == e.revision and Exploration.from_grid((4, 4), (0, 0, 40, 40), bytes(16)).revision != e.revision
    with pytest.raises(ValueError):
        Exploration.from_grid((4, 4), (0, 0, 0, 40), bytes(16))


def test_fog_display_and_placement():
    """Clear where explored, dim near explored ground, black beyond (also where the game's middle value covers a whole
    unexplored region); soft edges; north-up, placed in map pixel coordinates."""
    import numpy as np
    cells = np.full((200, 200), 128, np.uint8)
    cells[0:20, 0:20] = 255               # explored, near raw z = 0 (south)
    cells[100:, 100:] = 0                 # unexplored
    e = Exploration.from_grid((200, 200), (-50, -50, 100, 100), cells.tobytes())
    out = np.asarray(Image.open(io.BytesIO(e.display())))
    assert out[190, 8] == 255                                   # flipped: raw south is the bottom row
    assert out[190, 35] == 128 and out[199 - 35, 8] == 128      # dim ring around explored ground
    assert out[190, 90] == 0 and out[8, 8] == 0                 # the far middle value is black
    assert out[40, 160] == 0
    assert 128 < out[190, 19] < 255                             # softened edge
    assert COVERED.display() is None and COVERED.geometry({}) is None
    g = e.geometry({"metersPerPx": 0.5, "rawBounds": {"xMin": -60.0, "zMax": 60.0}})
    assert g == {"originPx": [20.0, 20.0], "cellPx": [1.0, 1.0], "size": [200, 200]}


def test_marker_progress_from_saves(tmp_path):
    def cfg(name, obj):
        (tmp_path / name).write_bytes(json.dumps(obj).encode() + b"\0")
    cfg("user_profile.cfg", {"UserProfile": {"lastSaves": "save_a"}})
    cfg("CompleteSave.cfg", {"CompleteSave": {"SslValue": {"saveId": "save_a",
        "discoveredObjectives": ["ru_05_01_bridge_task"], "upgradesGiverData": {"level_x": {"ug_1": 1, "ug_2": 0}}}}})
    p = MarkerProgress(tmp_path)
    p.refresh()
    assert p.allows("level_x", {"category": "upgrade", "id": "UG_1"}, True)
    assert not p.allows("level_x", {"category": "upgrade", "id": "UG_2"}, True)
    assert p.allows("level_x", {"category": "task", "id": "RU_05_01_BRIDGE_TASK"}, True)
    assert not p.allows("level_x", {"category": "task", "id": "RU_05_01_BRIDGE_TASK"}, False)   # someone else's session
    assert p.allows("level_x", {"category": "fuel", "id": "F"}, False)


def test_watchtowers_always_shown_and_route_not_fogged(monkeypatch, tmp_path):
    """As in the game: watchtowers show in unexplored land; the player's own in-game route is never fog-filtered."""
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    from trailnav.api import server
    from trailnav.telemetry.base import Pose, TelemetryState

    class Live(MockProvider):
        source = "live"

        def sample(self):
            return TelemetryState("live", "driving", levelId="level_tx", pose=Pose(0, 0, 0, 0, 0),
                                  gameRoute=[{"eastM": 9e3, "northM": 9e3}], gameRouteStatus="ok")
    fog = COVERED                                                          # nothing explored
    allow = MarkerProgress(None)
    assert server.poi_shown("level_tx", {"category": "watchtower", "x": 0, "z": 0}, fog, allow, False)
    assert not server.poi_shown("level_tx", {"category": "fuel", "x": 0, "z": 0}, fog, allow, False)
    app = server.create_app(Live(level="level_tx"), {}, 8765, lan=False)
    hub = app.state.hub
    msg = hub.build_msg()
    assert msg["gameRoute"] == [{"eastM": 9e3, "northM": 9e3}]            # in unexplored land, still sent


def test_state_carries_the_page_version(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    from trailnav.api import server
    v = server.client_version()
    assert len(v) == 16 and server.client_version(str(tmp_path)) != v
    assert server.create_app(MockProvider(level="level_tx"), {}, 8765, lan=False).state.hub.build_msg()["clientVersion"] == v
