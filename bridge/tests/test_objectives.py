"""Objective catalog (cache-block index, text config, zones, normalisation) and progress from the save."""
import json
import struct

from fastapi.testclient import TestClient

from trailnav import objectives as ob
from trailnav.api.server import create_app
from trailnav.telemetry.mock import MockProvider

IDENT = ((1.0, 0.0), (0.0, 1.0))


def cache_block(resources):
    """Build a cache block in the observed layout: header, names, offsets, sizes, data."""
    names = b"".join(struct.pack("<I", len(n)) + n.encode() for n, _ in resources)
    offs, data = [], b""
    for _, body in resources:
        offs.append(len(data)); data += body.encode()
    head = b"1SER" + b"\0" * 0x41 + struct.pack("<II", len(resources), 4) + b"\x01"
    sizes = [len(b.encode()) for _, b in resources]
    return (head + names + b"\x01" + struct.pack(f"<{len(offs)}Q", *offs) + b"\x01"
            + struct.pack(f"<{len(sizes)}I", *sizes) + b"\0" * (4 * len(sizes)) + data)


TASK = '''uiDesc   =   "T_DESC"
stages   =   [
   {
      actions   =   {
         zoneToFill   =   [
            {
               uiDesc   =   "T_S"
               globalZoneId   =   {
                  globalZoneId   =   "level_tx || ZONE_B"
                  __type   =   "ZoneGlobalIdentificator"
               }
               cargo   =   {
                  name   =   "CargoMetalPlanks"
                  count   =   2
                  __type   =   "CargoPack"
               }
            }
         ]
         __type   =   "ActionPackSettings"
      }
   },
   {
      visitAllZones   =   {
         zones   =   [
            {
               uiDesc   =   "T_V"
               globalZoneId   =   {
                  globalZoneId   =   "level_tx || ZONE_C"
               }
            }
         ]
      }
   }
]
rewards   =   {
   ObjectiveRewardMoney   =   {
      amount   =   1500
   }
   ObjectiveRewardExperience   =   {
      amount   =   200
   }
}
taskGiverZone   =   {
   globalZoneId   =   "level_tx || ZONE_A"
}
blockerObjectives   =   [
   "OLD_CNT"
]
__type   =   "TaskSettings"
'''
LEVEL = '''tasksSettings   =   {
   NEW_TSK   =   {
      __type   =   "NewTsk"
   }
   JUNK   =   {
      __type   =   "SomethingElse"
   }
}
contractsSettings   =   {
   OLD_CNT   =   {
      uiDesc   =   "C_DESC"
      stages   =   [
      ]
      employer   =   "Acme"
      __type   =   "ContractSettings"
   }
}
'''


def test_config_parser():
    t = ob.parse_config('a   =   1\nb   =   "x \\"y\\""\nc   =   [\n   {\n      d   =   True\n   },\n   2.5\n]\ne   =   {\n}\n')
    assert t == {"a": 1, "b": 'x \\"y\\"', "c": [{"d": True}, 2.5], "e": {}}


def test_cache_index_and_definitions(tmp_path, monkeypatch):
    blob = cache_block([("<ps>:level_x_objects.sso", LEVEL), ("<ps>:new_tsk.sso", TASK), ("<ps>:other.sso", "a   =   1\n")])
    idx = ob.cache_resources(blob)
    a, b = idx["<ps>:new_tsk.sso"]
    assert blob[a:b].decode() == TASK
    assert ob.cache_resources(blob[:-1]) != idx                       # truncated: offsets don't line up
    assert ob.cache_resources(b"XXXX" + blob[4:]) == {}

    class FakePak:
        z = type("Z", (), {"__enter__": lambda s: s, "__exit__": lambda s, *e: None})()

        def __init__(self, p):
            pass

        def read(self, n):
            return blob
    monkeypatch.setattr(ob, "Pak", FakePak)
    defs = ob.load_definitions(str(tmp_path))
    assert set(defs) == {"NEW_TSK", "OLD_CNT"}                          # class reference resolved, junk dropped
    assert defs["NEW_TSK"]["kind"] == "task" and defs["OLD_CNT"]["kind"] == "contract"


def test_zone_records():
    def rec(name, x, z):
        return struct.pack("<5f", x, z, 0.0, 1.0, -1.0) + struct.pack("<H", len(name) + 1) + name.encode() + b"\0\x01\x00\x00"
    zones = ob.parse_zones(b"junk" + rec("ZONE_A", 10.0, -20.0) + rec("ZONE_B", 1e9, 0.0) + rec("ZONE_C", 3.5, 4.5))
    assert zones == {"ZONE_A": (10.0, -20.0), "ZONE_C": (3.5, 4.5)}     # absurd coordinates dropped


def strings():
    return ob.full_strings('NEW_TSK\t\t"First name"\r\nNEW_TSK\t\t"Bridge Job"\r\nT_DESC\t"Fix it.\\nNow."\r\n'
                           'T_S\t"Deliver to <y>Bridge</>:"\r\nT_V\t"Visit the <y>Hill</>"\r\n'
                           'ZONE_A\t"Village"\r\nZONE_A\t"Village task"\r\nUI_CARGO_METAL_PLANKS_NAME\t"Metal Beams"\r\n'
                           'UI_CONTRACT_GIVER_COMPANY_Acme\t"ACME"\r\nOLD_CNT\t"Old Contract"\r\n')


def catalog():
    c = ob.Catalog(None, {}, strings(), {"level_tx": "Test Map"})
    c.zones["level_tx"] = {"ZONE_A": (1.0, 2.0), "ZONE_B": (30.0, 40.0), "ZONE_C": (-5.0, 0.0)}
    c.defs = {"NEW_TSK": dict(ob.parse_config(TASK), kind="task"),
              "OLD_CNT": dict(ob.parse_config(LEVEL)["contractsSettings"]["OLD_CNT"], kind="contract",
                              stages=[{"visitAllZones": {"zones": [{"globalZoneId": "level_tx || ZONE_C"}]}}])}
    return c


def test_normalised_objective():
    items = {o["id"]: o for o in catalog().for_level("level_tx", IDENT)}
    t = items["NEW_TSK"]
    assert t["title"] == "Bridge Job" and t["text"] == "Fix it.\nNow." and t["kind"] == "task"
    assert t["giver"] == {"level": "level_tx", "zone": "ZONE_A", "name": "Village", "levelName": "Test Map",
                          "eastM": 1.0, "northM": 2.0}                   # zone: first string, title: last
    step = t["stages"][0]["steps"][0]
    assert step["type"] == "deliver" and step["cargo"] == "Metal Beams" and step["count"] == 2
    assert step["target"]["zone"] == "ZONE_B" and step["target"]["eastM"] == 30.0
    assert t["stages"][1]["steps"][0]["type"] == "visit"
    assert t["rewards"]["money"] == 1500 and t["rewards"]["xp"] == 200
    assert t["blockers"] == [{"id": "OLD_CNT", "title": "Old Contract"}]
    assert items["OLD_CNT"]["employer"] == "ACME"


def test_status_from_save(tmp_path):
    items = {o["id"]: o for o in catalog().for_level("level_tx", IDENT)}
    t = items["NEW_TSK"]
    p = ob.SaveProgress(None)
    assert ob.objective_status(t, None, True) == {"status": "unknown"}                # someone else's session
    assert ob.objective_status(t, None, False) == {"status": "undiscovered"}           # ... start not explored
    assert ob.objective_status(items["OLD_CNT"], None, False) == {"status": "unknown"}  # contracts always listed
    assert ob.objective_status(t, p, True)["status"] == "locked"          # blocker not finished
    p.finished = {"OLD_CNT"}
    assert ob.objective_status(t, p, False)["status"] == "undiscovered"
    p.discovered = {"NEW_TSK"}
    assert ob.objective_status(t, p)["status"] == "available"             # discovered in the save
    p.states = {"NEW_TSK": {"isFinished": False, "stagesState": [
        {"cargoDeliveryActions": [{"cargoState": {"type": "CargoMetalPlanks", "curValue": 2, "aimValue": 2}}]},
        {"visitAllZonesState": {"zoneStates": [{"zone": "ZONE_C", "isVisited": False}]}}]}}
    p.tracked = "NEW_TSK"
    s = ob.objective_status(t, p, False)
    assert s["status"] == "active" and s["stage"] == 1 and s["trackedInGame"]
    assert s["progress"][0] == [{"cur": 2, "aim": 2, "done": True}] and s["progress"][1] == [{"done": False}]
    p.states, p.finished = {}, {"OLD_CNT", "NEW_TSK"}
    assert ob.objective_status(t, p, False)["status"] == "done"
    assert ob.objective_status(items["OLD_CNT"], ob.SaveProgress(None), False)["status"] == "available"  # contracts are listed


def test_save_reader(tmp_path):
    def cfg(name, obj):
        (tmp_path / name).write_bytes(json.dumps(obj).encode() + b"\0")
    cfg("user_profile.cfg", {"UserProfile": {"lastSaves": 2}})
    cfg("CompleteSave.cfg", {"CompleteSave": {"SslValue": {"saveId": 1, "finishedObjs": ["X"]}}})
    cfg("CompleteSave1.cfg", {"CompleteSave1": {"SslValue": {"saveId": 2, "finishedObjs": ["A"],
        "discoveredObjectives": ["B"], "viewedUnactivatedObjectives": ["C"], "trackedObjective": "D",
        "objectiveStates": {"D": {"isFinished": False, "stagesState": []}}}}})
    p = ob.SaveProgress(tmp_path)
    p.refresh()
    assert p.finished == {"A"} and p.discovered == {"B", "C"} and p.tracked == "D" and set(p.states) == {"D"}
    assert p.revision != "none"


def test_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr("trailnav.api.server.lan_ip", lambda: "192.168.1.5")
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    app = create_app(MockProvider(level="level_tx"), {"level_tx": "x.pak"}, 8765, lan=True, objectives=catalog())
    h = {"host": "127.0.0.1:8765"}
    with TestClient(app) as c:
        assert c.get("/api/v1/objectives/level_tx", headers=h).status_code == 401          # paired devices only
        origin = {"origin": "http://127.0.0.1:8765", **h}
        assert c.post("/api/v1/pair", json={"code": app.state.pairing.issue()}, headers=origin).status_code == 200
        r = c.get("/api/v1/objectives/level_tx", headers=h).json()
        assert r["session"] == "demo" and {o["id"] for o in r["objectives"]} == {"NEW_TSK", "OLD_CNT"}
        assert all(o["state"]["status"] == "available" for o in r["objectives"])
        assert c.get("/api/v1/objectives/level_nope", headers=h).status_code == 404
        assert c.get("/api/v1/objectives/..%2Fetc", headers=h).status_code == 404
