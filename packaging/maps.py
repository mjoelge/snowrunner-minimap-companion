#!/usr/bin/env python3
"""Satellite map workflow: re-render, build map files, and publish the changed ones.

    python packaging/maps.py status                    what changed, what needs building or publishing
    python packaging/maps.py render LEVEL...           re-render maps in Blender (keeps your edited .blend scenes)
    python packaging/maps.py build [LEVEL...]          build .tmap files for new or changed renders
    python packaging/maps.py preview LEVEL...          a small JPEG of each built map to look at
    python packaging/maps.py publish [LEVEL...]        upload built maps that differ from the published ones
    python packaging/maps.py update LEVEL... [--render]  render (optional), build and publish in one go

LEVEL is a level id (level_ru_05_01) or part of a map name ("factory").

Where a map's picture comes from, first match wins:
  1. <renders>/edits/<anything> (<level id>).png|tif|jpg   your edited image
  2. <renders>/<name> (<level id>)/                        the render's tiles (finished: has a DONE file)
  3. <renders>/<name> (<level id>).jpg                     a stitched image
Apps download a published map again when it changes.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tile_maps  # noqa: E402  (also puts the bridge on the path)
from PIL import Image  # noqa: E402

from trailnav.maps.download import REPOSITORY, TAG, published_maps, sha256_file  # noqa: E402
from trailnav.maps.inventory import find_install, level_names, level_paks, strings_text  # noqa: E402
from trailnav.maps.satellite import TMAP_EXT, SatelliteError, TiledPack  # noqa: E402

SETTINGS = os.path.expanduser("~/.config/trailnav/maps.json")


@dataclass
class Source:
    path: str
    kind: str            # edit | tiles | image
    mtime: float
    note: str = ""


def newest(path: str) -> float:
    files = tile_maps.render_tiles(path) if os.path.isdir(path) else [path]
    return max((os.path.getmtime(f) for f in files), default=0.0)


def sources(renders: str) -> dict[str, Source]:
    """{level: where its picture comes from} (see the module notes)."""
    edits = os.path.join(renders, "edits")
    found: dict[str, dict[str, str]] = {}
    for folder, kind in ((edits, "edit"), (renders, "image")):
        if os.path.isdir(folder):
            for level, (path, _) in tile_maps.find_renders(folder).items():
                found.setdefault(level, {})[kind] = path
    if os.path.isdir(renders):
        for name in os.listdir(renders):
            m = tile_maps.NAMED.match(name + ".png")
            folder = os.path.join(renders, name)
            if m and os.path.isdir(folder):
                done = os.path.isfile(os.path.join(folder, "DONE")) and tile_maps.render_tiles(folder)
                found.setdefault(m["level"].lower(), {})["tiles" if done else "unfinished"] = folder
    out = {}
    for level, kinds in found.items():
        kind = next((k for k in ("edit", "tiles", "image") if k in kinds), None)
        if not kind:
            continue
        note = []
        if kind == "edit" and "tiles" in kinds and newest(kinds["tiles"]) > newest(kinds["edit"]):
            note.append("your edit is older than the latest render")
        if "unfinished" in kinds:
            note.append("render unfinished")
        out[level] = Source(kinds[kind], kind, newest(kinds[kind]), "; ".join(note))
    return out


def built_path(out: str, level: str) -> str:
    return os.path.join(out, level + TMAP_EXT)


def needs_build(source: Source, tmap: str) -> bool:
    if not os.path.isfile(tmap):
        return True
    try:
        recorded = TiledPack(tmap).meta.get("source")
    except (OSError, SatelliteError):
        return True
    if recorded:
        return recorded != tile_maps.fingerprint(source.path)
    return source.mtime > os.path.getmtime(tmap)       # built before fingerprints were recorded


def publish_state(tmap: str, level: str, remote: dict | None) -> str:
    if not os.path.isfile(tmap):
        return "-"
    if remote is None:
        return "unknown"
    if level not in remote:
        return "new"
    return "current" if remote[level] == sha256_file(tmap) else "changed"


def pick(wanted: list[str], known, names: dict[str, str]) -> list[str]:
    """Level ids from ids or parts of map names; everything when nothing is given."""
    if not wanted:
        return sorted(known)
    out = []
    for w in wanted:
        low = w.lower()
        hits = [lv for lv in known if lv == low] or \
               [lv for lv in known if low in lv or low in names.get(lv, "").lower()]
        if len(hits) != 1:
            raise SystemExit(f"'{w}' matches {len(hits)} maps" + (f": {', '.join(sorted(hits)[:8])}" if hits else ""))
        out.append(hits[0])
    return list(dict.fromkeys(out))


def gh_or_exit() -> str:
    gh = shutil.which("gh")
    if not gh:
        raise SystemExit("GitHub CLI is needed to publish (https://cli.github.com, then `gh auth login`)")
    return gh


class Env:
    def __init__(self, a):
        saved = {}
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            pass

        def setting(name, given, default):
            return os.path.abspath(os.path.expanduser(given or os.environ.get("TRAILNAV_" + name.upper())
                                                      or saved.get(name) or default))
        self.renders = setting("renders", a.renders, "~/SnowRunner-Renders")
        self.out = setting("map_tiles", a.out, "~/SnowRunner-MapTiles")
        project = a.blender_project or os.environ.get("TRAILNAV_BLENDER_PROJECT") or saved.get("blender_project")
        self.blender_project = os.path.abspath(os.path.expanduser(project)) if project else None
        if a.renders or a.out or a.blender_project:                       # remember the folders you passed
            os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump({"renders": self.renders, "map_tiles": self.out,
                           "blender_project": self.blender_project}, f, indent=1)
        inst = find_install(a.game_dir)
        if not inst:
            raise SystemExit("SnowRunner install not found (use --game-dir)")
        self.paks = level_paks(inst)
        self.names = level_names(inst, strings_text(inst))


def cmd_status(env: Env, a) -> int:
    src = sources(env.renders)
    gh = shutil.which("gh")
    remote = published_maps(gh) if gh else None
    levels = pick(a.levels, [lv for lv in src if lv in env.paks], env.names)
    counts = {"build": 0, "publish": 0}
    for lv in levels:
        tmap = built_path(env.out, lv)
        build = needs_build(src[lv], tmap)
        state = publish_state(tmap, lv, remote)
        counts["build"] += build
        counts["publish"] += state in ("new", "changed")
        if build or state in ("new", "changed", "unknown") or src[lv].note or a.levels or a.all:
            print(f"{lv:22s} {env.names.get(lv, ''):28.28s} from {src[lv].kind:5s}  "
                  f"{'NEEDS BUILD' if build else 'built':11s}  published: {state}"
                  + (f"  ({src[lv].note})" if src[lv].note else ""))
    print(f"{len(levels)} maps; {counts['build']} to build, {counts['publish']} to publish"
          + ("" if remote is not None else " (could not read the published maps)"))
    return 0


def cmd_build(env: Env, a) -> int:
    src = sources(env.renders)
    levels = pick(a.levels, [lv for lv in src if lv in env.paks], env.names)
    todo = [lv for lv in levels if a.force or needs_build(src[lv], built_path(env.out, lv))]
    if not todo:
        print("all built maps are up to date")
        return 0
    os.makedirs(env.out, exist_ok=True)
    for lv in todo:
        if src[lv].note:
            print(f"note: {lv}: {src[lv].note}")
    print(f"building {len(todo)} map(s) into {env.out}", flush=True)
    failed = []
    with ProcessPoolExecutor(max_workers=max(1, min(a.jobs, len(todo)))) as pool:
        jobs = {pool.submit(tile_maps.tile_one, lv, src[lv].path, env.names.get(lv, ""), env.paks[lv], env.out): lv
                for lv in todo}
        for i, job in enumerate(as_completed(jobs), 1):
            try:
                lv, secs, size = job.result()
                print(f"[{i}/{len(todo)}] {lv} ({src[lv].kind}): {size / 1e6:.0f} MB in {secs:.0f}s", flush=True)
            except Exception as e:  # one bad render doesn't stop the rest
                failed.append(jobs[job])
                print(f"[{i}/{len(todo)}] {jobs[job]} FAILED: {e}", flush=True)
    return 1 if failed else 0


def cmd_preview(env: Env, a) -> int:
    levels = pick(a.levels or [], [lv for lv in env.paks if os.path.isfile(built_path(env.out, lv))], env.names)
    if not a.levels:
        raise SystemExit("name the map(s) to preview")
    folder = os.path.join(env.out, "preview")
    os.makedirs(folder, exist_ok=True)
    for lv in levels:
        t = TiledPack(built_path(env.out, lv))
        zoom = min(3, t.max_zoom)                              # 8 x 8 tiles = 2048 px
        n = 1 << zoom
        im = Image.new("RGB", (256 * n, 256 * n))
        import io
        for y in range(n):
            for x in range(n):
                im.paste(Image.open(io.BytesIO(t.tile(zoom, x, y))), (x * 256, y * 256))
        path = os.path.join(folder, lv + ".jpg")
        im.save(path, quality=90)
        print(path)
    return 0


def cmd_publish(env: Env, a) -> int:
    gh = gh_or_exit()
    remote = published_maps(gh)
    if remote is None:
        raise SystemExit(f"could not read the '{TAG}' release of {REPOSITORY} (gh auth login?)")
    built = [f[:-len(TMAP_EXT)] for f in os.listdir(env.out) if f.startswith("level_") and f.endswith(TMAP_EXT)] \
        if os.path.isdir(env.out) else []
    levels = pick(a.levels, [lv for lv in built if lv in env.paks], env.names)
    todo = [(lv, publish_state(built_path(env.out, lv), lv, remote)) for lv in levels]
    todo = [(lv, s) for lv, s in todo if s in ("new", "changed")]
    if not todo:
        print("the published maps are already up to date")
        return 0
    src = sources(env.renders)
    for lv, state in todo:
        stale = lv in src and needs_build(src[lv], built_path(env.out, lv))
        print(f"  {lv:22s} {env.names.get(lv, ''):28.28s} {state:8s} "
              f"{os.path.getsize(built_path(env.out, lv)) / 1e6:5.0f} MB" + ("  (render changed since: build first)" if stale else ""))
    print(f"Upload {len(todo)} map(s) to {REPOSITORY}, release '{TAG}' (replaces the published versions).")
    if not a.yes:
        if not sys.stdin.isatty() or input("Publish? [y/N] ").strip().lower() != "y":
            print("nothing published")
            return 1
    failed = []
    for i, (lv, _) in enumerate(todo, 1):
        path = built_path(env.out, lv)
        for attempt in range(3):
            r = subprocess.run([gh, "release", "upload", TAG, "--repo", REPOSITORY, "--clobber", path])
            if r.returncode == 0:
                break
            time.sleep(10)
        else:
            failed.append(lv)
        print(f"[{i}/{len(todo)}] {lv}{' FAILED' if lv in failed else ''}", flush=True)
    after = published_maps(gh) or {}
    wrong = [lv for lv, _ in todo if after.get(lv) not in (None, sha256_file(built_path(env.out, lv)))
             or lv not in after]
    if failed or wrong:
        print(f"not verified: {sorted(set(failed + wrong))}")
        return 1
    print("published and verified; apps fetch the new versions on their next start")
    return 0


def cmd_render(env: Env, a) -> int:
    """Re-render in Blender with your map project. The previous render is kept under <renders>/previous/."""
    project = env.blender_project
    if not project or not os.path.isfile(os.path.join(project, "tools", "rebuild_render_all.py")):
        raise SystemExit("give your Blender map project once: --blender-project DIR (with tools/rebuild_render_all.py)")
    if not a.levels:
        raise SystemExit("name the map(s) to render")
    sys.path.insert(0, os.path.join(project, "tools"))
    import rebuild_render_all as farm  # the project's own renderer (GPU memory fallbacks, waits for the game)
    from pathlib import Path
    renders = Path(env.renders)
    levels = pick(a.levels, [lv for lv in env.paks if (Path(project) / "levels" / lv).exists()], env.names)
    failed = []
    for lv in levels:
        name = farm.map_name(lv)
        scene = Path(project) / "scenes" / f"{name}.blend"
        folder = renders / name
        log = Path(project) / "batch_logs" / f"{lv}.render.log"
        log.parent.mkdir(exist_ok=True)
        if a.rebuild_scene or not scene.exists():
            farm.wait_for_game()
            print(f"{lv}: building the scene{' (replaces edits made in the .blend)' if scene.exists() else ''}", flush=True)
            if scene.exists():
                shutil.copy2(scene, scene.with_suffix(".blend.before-rebuild"))
            rc = farm.run(["nice", "-n", "10", farm.BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "-t", "8",
                           "--python", farm.ROOT / "tools/build_level_scene.py", "--", farm.ROOT, lv, name], log)
            if rc or not scene.exists():
                print(f"{lv}: scene build FAILED (see {log})")
                failed.append(lv)
                continue
        resume = (folder / "RUN").exists() and not (folder / "DONE").exists() and not a.fresh
        if folder.exists() and not resume:                     # keep the previous render
            keep = renders / "previous" / f"{name} {time.strftime('%Y-%m-%d %H%M%S')}"
            keep.parent.mkdir(exist_ok=True)
            folder.rename(keep)
            old_jpg = renders / f"{name}.jpg"
            if old_jpg.exists():
                old_jpg.rename(keep.parent / f"{keep.name}.jpg")
        folder.mkdir(parents=True, exist_ok=True)
        tiles = 8 if lv in farm.HIGH_TILE_COUNT else 4
        print(f"{lv}: rendering {name} in {tiles}x{tiles} tiles from {scene.name}", flush=True)
        if not farm.render(scene, folder, tiles, log):
            print(f"{lv}: render FAILED (see {log}); run again to resume")
            failed.append(lv)
            continue
        (folder / "DONE").write_text(time.strftime("%F %T"))
        print(f"{lv}: done", flush=True)
    return 1 if failed else 0


def cmd_update(env: Env, a) -> int:
    if not a.levels:
        raise SystemExit("name the map(s) to update")
    if a.render and cmd_render(env, a):
        return 1
    return cmd_build(env, a) or cmd_publish(env, a)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("levels", nargs="*")
    common.add_argument("--renders", help="render folder (default ~/SnowRunner-Renders; remembered)")
    common.add_argument("--out", help="built map files (default ~/SnowRunner-MapTiles; remembered)")
    common.add_argument("--blender-project", help="your Blender map project (remembered)")
    common.add_argument("--game-dir")
    common.add_argument("--jobs", type=int, default=2, help="maps built at once (about 2.5 GB of memory each)")
    common.add_argument("--force", action="store_true", help="build even if unchanged")
    common.add_argument("--yes", action="store_true", help="publish without asking")
    common.add_argument("--rebuild-scene", action="store_true",
                        help="regenerate the .blend from the game before rendering (replaces manual scene edits)")
    common.add_argument("--fresh", action="store_true", help="render: don't resume an unfinished render")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("status", cmd_status), ("render", cmd_render), ("build", cmd_build), ("preview", cmd_preview),
                     ("publish", cmd_publish), ("update", cmd_update)):
        p = sub.add_parser(name, parents=[common])
        p.set_defaults(fn=fn)
        if name == "status":
            p.add_argument("--all", action="store_true", help="list every map, not only those needing work")
        if name == "update":
            p.add_argument("--render", action="store_true", help="re-render in Blender first")
    a = ap.parse_args(argv)
    return a.fn(Env(a), a)


if __name__ == "__main__":
    raise SystemExit(main())
