import json
import pytest
from fastapi.testclient import TestClient

from trailnav.api.server import create_app
from trailnav.telemetry.base import TelemetryProvider, TelemetryState
from trailnav.telemetry.mock import MockProvider

PORT = 8765
LOCAL = {"host": f"127.0.0.1:{PORT}"}


class DownProvider(TelemetryProvider):
    source = "live"

    def sample(self):
        return TelemetryState("live", "game_not_running", reasons=["no_process"])


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    monkeypatch.setattr("trailnav.api.server.lan_ip", lambda: "192.168.1.5")
    a = create_app(MockProvider(level="mock_level"), {}, PORT, lan=True)        # phone access on (pairing tests)
    return a


def test_phone_access_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    monkeypatch.setattr("trailnav.api.server.lan_ip", lambda: "192.168.1.5")
    path = str(tmp_path / "settings.json")
    app = create_app(MockProvider(level="mock_level"), {}, PORT, lan=False, settings_path=path)
    desk = {"host": f"127.0.0.1:{PORT}", "origin": f"http://127.0.0.1:{PORT}"}
    phone = {"host": f"192.168.1.5:{PORT}"}
    with TestClient(app, client=("127.0.0.1", 5000)) as me, TestClient(app, client=("192.168.1.9", 5000)) as ph:
        assert me.get("/api/v1/pairing", headers=desk).json() == {"lan": False, "available": True}   # off by default
        assert ph.get("/api/v1/health", headers=phone).status_code == 403               # another machine is refused
        assert me.get("/api/v1/health", headers=desk).status_code == 200                # this computer is not
        assert ph.post("/api/v1/phone-access", json={"enabled": True}, headers={**phone, "origin": f"http://{phone['host']}"}).status_code == 403
        assert me.post("/api/v1/phone-access", json={"enabled": True}, headers=desk).json() == {"lan": True}
        info = me.get("/api/v1/pairing", headers=desk).json()
        assert info["lan"] and info["url"].startswith(f"http://192.168.1.5:{PORT}/#pair=")
        assert me.get("/api/v1/pairing/qr.svg", params={"url": info["url"]}, headers=desk).status_code == 200
        assert ph.get("/api/v1/health", headers=phone).status_code == 200
        assert json.load(open(path))["phoneAccess"] is True
        me.post("/api/v1/phone-access", json={"enabled": False}, headers=desk)
        assert ph.get("/api/v1/health", headers=phone).status_code == 403
        assert me.get("/api/v1/pairing/qr.svg", params={"url": info["url"]}, headers=desk).status_code == 400
    again = create_app(MockProvider(level="mock_level"), {}, PORT, lan=False, settings_path=path)    # remembered
    assert again.state.phone["on"] is False


def test_phone_access_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    monkeypatch.setattr("trailnav.api.server.lan_ip", lambda: None)
    app = create_app(MockProvider(level="mock_level"), {}, PORT, lan=True)
    desk = {"host": f"127.0.0.1:{PORT}", "origin": f"http://127.0.0.1:{PORT}"}
    with TestClient(app, client=("127.0.0.1", 5000)) as me:
        assert me.get("/api/v1/pairing", headers=desk).json() == {"lan": False, "available": False}
        assert me.post("/api/v1/phone-access", json={"enabled": True}, headers=desk).status_code == 409


def test_bad_host_rejected(app):
    with TestClient(app) as c:
        assert c.get("/api/v1/health", headers={"host": "evil.example:8765"}).status_code == 421


def test_non_loopback_needs_pairing(app):
    # TestClient's peer address is "testclient": not loopback, so it is treated as a LAN device
    with TestClient(app) as c:
        h = c.get("/api/v1/health", headers=LOCAL).json()
        assert h["paired"] is False
        assert c.get("/api/v1/session", headers=LOCAL).status_code == 401
        assert c.get("/api/v1/display", headers=LOCAL).status_code == 401
        assert c.get("/api/v1/pairing", headers=LOCAL).status_code == 403    # codes only for the desktop


def test_pair_flow_and_origin_checks(app):
    with TestClient(app) as c:
        code = app.state.pairing.issue()
        origin = {"origin": f"http://127.0.0.1:{PORT}", **LOCAL}
        assert c.post("/api/v1/pair", json={"code": code}, headers=LOCAL).status_code == 403          # no Origin
        assert c.post("/api/v1/pair", json={"code": code},
                      headers={**LOCAL, "origin": "http://evil.example"}).status_code == 403
        r = c.post("/api/v1/pair", json={"code": code}, headers=origin)
        assert r.status_code == 200 and "tn_session" in r.cookies
        assert c.post("/api/v1/pair", json={"code": code}, headers=origin).status_code == 403    # reused
        assert c.get("/api/v1/session", headers=LOCAL).status_code == 200
        assert c.get("/api/v1/navigation", headers=LOCAL).status_code == 404       # phone waypoints removed


def test_websocket_auth_and_stream(app):
    with TestClient(app) as c:
        with pytest.raises(Exception):
            with c.websocket_connect("/api/v1/live", headers={**LOCAL, "origin": f"http://127.0.0.1:{PORT}"}) as ws:
                ws.receive_text()                         # unpaired -> closed
        code = app.state.pairing.issue()
        c.post("/api/v1/pair", json={"code": code}, headers={**LOCAL, "origin": f"http://127.0.0.1:{PORT}"})
        with pytest.raises(Exception):
            with c.websocket_connect("/api/v1/live", headers={**LOCAL, "origin": "http://evil.example"}) as ws:
                ws.receive_text()                         # wrong origin
        with c.websocket_connect("/api/v1/live", headers={**LOCAL, "origin": f"http://127.0.0.1:{PORT}"}) as ws:
            first = ws.receive_json()
            assert first["type"] == "display"
            msg = ws.receive_json()
            while msg["type"] != "state":
                msg = ws.receive_json()
            assert msg["source"] == "mock" and msg["valid"]     # never labelled live


def test_static_and_tile_paths_are_strict(app):
    with TestClient(app) as c:
        code = app.state.pairing.issue()
        c.post("/api/v1/pair", json={"code": code}, headers={**LOCAL, "origin": f"http://127.0.0.1:{PORT}"})
        assert c.get("/static/..%2fbridge%2fpyproject.toml", headers=LOCAL).status_code == 404
        assert c.get("/static/app.js", headers=LOCAL).status_code == 200
        assert c.get("/api/v1/maps/..%2f..%2fetc/manifest", headers=LOCAL).status_code == 404
        assert c.get("/api/v1/maps/level_nope/manifest", headers=LOCAL).status_code == 409    # no archive


def test_game_down_status_is_not_valid(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    app = create_app(DownProvider(), {}, PORT, lan=False)
    msg = app.state.hub.build_msg()
    assert msg["status"] == "game_not_running" and not msg["valid"] and msg["pose"] is None


def test_display_remote_control(app):
    with TestClient(app) as c:
        origin = {"origin": f"http://127.0.0.1:{PORT}", **LOCAL}
        assert c.get("/api/v1/display", headers=LOCAL).status_code == 401
        c.post("/api/v1/pair", json={"code": app.state.pairing.issue()}, headers=origin)
        d = c.get("/api/v1/display", headers=LOCAL).json()
        assert d["pcMinimap"]["visible"] is True and d["pcMinimapHost"]["connected"] is False
        r = c.patch("/api/v1/display", json={"pcMinimap": {"visible": False, "mode": "north", "size": 400}},
                    headers=origin)
        assert r.status_code == 200 and r.json()["pcMinimap"]["visible"] is False
        assert c.patch("/api/v1/display", json={"pcMinimap": {"visible": False}}, headers=LOCAL).status_code == 403
        for bad in ({"size": 999}, {"mode": "sideways"}, {"scale": 100}, {"visible": "yes"}, {"evil": 1}):
            assert c.patch("/api/v1/display", json={"pcMinimap": bad}, headers=origin).status_code == 422
        # heartbeat only counts from a loopback host (TestClient is not loopback)
        c.get("/api/v1/display?host=1", headers=LOCAL)
        assert c.get("/api/v1/display", headers=LOCAL).json()["pcMinimapHost"]["connected"] is False
        msg = app.state.hub.build_msg()
        assert msg["pcMinimapConnected"] is False and "displayRevision" in msg


def test_no_game_writes(app):
    """Read-only: there is no endpoint that changes the game."""
    with TestClient(app) as c:
        origin = {"origin": f"http://127.0.0.1:{PORT}", **LOCAL}
        c.post("/api/v1/pair", json={"code": app.state.pairing.issue()}, headers=origin)
        r = c.put("/api/v1/game/route", json={"levelId": "level_us_01_01", "points": [{"eastM": 1, "northM": 2}]},
                  headers=origin)
        assert r.status_code in (404, 405)
