"""TrailNav CLI: `python -m trailnav diagnose|serve|build-map`."""
from __future__ import annotations

import argparse
import json
import sys
import time


def cmd_diagnose(a):
    from .maps.inventory import find_install, level_paks
    from .telemetry.game import GameProvider, to_public
    inst = find_install(a.game_dir)
    levels = set(level_paks(inst)) if inst else set()
    print(json.dumps({"install": inst.root if inst else None, "store": inst.store if inst else None,
                      "levelArchives": len(levels)}))
    gp = GameProvider(levels, rate_hz=a.rate, log=lambda m: print("#", m, file=sys.stderr))
    if inst:
        from .vehicle_models import VehicleModels
        vmods = VehicleModels(inst.paks_dir)
        gp.reader.class_meshes, gp.reader.class_bodies = vmods.mesh_classes, vmods.body_bones
        gp.reader.class_wheels = vmods.wheel_points
    gp.start()
    t_end = time.monotonic() + a.seconds
    try:
        while time.monotonic() < t_end:
            time.sleep(1.0 / a.rate)
            st = gp.sample()
            raw = gp.last_raw or {}
            line = {"t": round(time.monotonic(), 2), "status": st.status, "level": st.levelId,
                    "reasons": st.reasons, "truck": st.truckKey}
            if st.pose:
                p = st.pose
                line.update(e=round(p.eastM, 2), n=round(p.northM, 2), up=round(p.elevationM, 2),
                            hdg=round(p.headingDeg, 1),
                            spd=None if p.speedMps is None else round(p.speedMps, 2))
            if st.truckModel or st.vehicles or st.cargo:
                line["model"] = st.truckModel
                line["vehicles"] = [[v.get("model"), v["kind"], round(v["eastM"]), round(v["northM"])]
                                    for v in st.vehicles or ()]
                line["cargo"] = [[c["model"], c["on"], c["eastM"], c["northM"], c["headingDeg"]] for c in st.cargo or ()]
            if a.raw and raw.get("ok"):
                line["rawpos"] = [round(v, 3) for v in raw["pos"]]
                line["rawfwd"] = [round(v, 3) for v in raw["fwd"]]
                line["rawside"] = [round(v, 3) for v in raw.get("side", ())]     # model z axis (expected: left)
                line["read_ms"] = round(gp.read_ms or 0, 3)
            print(json.dumps(line), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        gp.stop()


def cmd_coop_check(a):
    from .coop import run
    from .maps.inventory import find_install, level_paks
    inst = find_install(a.game_dir)
    run(inst, level_paks(inst) if inst else {})


def cmd_coop_compare(a):
    from .coop import compare
    texts = [open(p, encoding="utf-8", errors="replace").read() for p in (a.report_a, a.report_b)]
    print("\n".join(compare(*texts)))


def cmd_serve(a):
    from .api.server import run
    run(a)


def cmd_build_map(a):
    from .maps.extract import build_level
    from .maps.inventory import find_install, level_paks
    inst = find_install(a.game_dir)
    paks = level_paks(inst)
    for lv in a.levels:
        print(json.dumps(build_level(lv, paks[lv], force=a.force)))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="trailnav")
    ap.add_argument("--game-dir")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("diagnose", help="read-only live telemetry probe")
    d.add_argument("--seconds", type=float, default=15)
    d.add_argument("--rate", type=float, default=4)
    d.add_argument("--raw", action="store_true")
    d.set_defaults(fn=cmd_diagnose)
    s = sub.add_parser("serve")
    s.add_argument("--provider", choices=["game", "mock", "replay"], default="game")
    s.add_argument("--replay-file")
    s.add_argument("--host", default=None, help="address to listen on (default: all, so phones can connect once phone access is on)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--lan", action="store_true", help="start with phone access already on (otherwise switch it on under Pair phone)")
    s.add_argument("--rate", type=float, default=10)
    s.add_argument("--record", help="append live samples to this JSONL trace")
    s.add_argument("--map-downloads", action="store_true", default=None,
                   help="fetch satellite maps from the release (on by default in the packaged app)")
    s.add_argument("--satellite", metavar="DIR",
                   help="satellite map pack folder (see satellite/README.md; default: the bundled pack); "
                        "used instead of the generated relief maps where they check out (env: TRAILNAV_SATELLITE)")
    s.set_defaults(fn=cmd_serve)
    c = sub.add_parser("coop-check", help="read-only report to compare between two players in one co-op session")
    c.set_defaults(fn=cmd_coop_check)
    cc = sub.add_parser("coop-compare", help="compare two players' co-op check reports")
    cc.add_argument("report_a")
    cc.add_argument("report_b")
    cc.set_defaults(fn=cmd_coop_compare)
    b = sub.add_parser("build-map")
    b.add_argument("levels", nargs="+")
    b.add_argument("--force", action="store_true")
    b.set_defaults(fn=cmd_build_map)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
