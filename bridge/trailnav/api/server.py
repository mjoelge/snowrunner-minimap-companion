"""Local bridge: HTTP API + WebSocket on one origin, serving the shared web client.

Security model (see docs/architecture.md):
  * the port is open to the network, but phone access is a switch (off until turned on, remembered): while it is off
    every request from another machine is refused; when on, phones pair with a code (plain HTTP, trusted network)
  * Host header allow-list (DNS-rebinding defence); same-origin check for mutations and WebSocket
  * loopback desktop clients are trusted; LAN clients pair with a short-lived single-use code and
    then hold an HttpOnly SameSite=Strict session cookie
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import re
import socket
import threading
import time
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from ..config import data_dir
from ..ui_assets import UIAssets
from ..vehicle_models import VehicleModels
from ..objectives import Catalog, SaveProgress, full_strings, objective_status
from ..maps.exploration import COVERED, MarkerProgress
from ..telemetry.session import local_steam_id
from ..maps import extract
from ..maps import satellite as sat_mod
from ..maps.download import MapDownloader, SatelliteSync
from .. import update_info
from ..maps.inventory import find_install, level_names, level_paks, save_dir, strings_text
from ..maps.pois import CATEGORY_ORDER, name_for, string_table
from ..navigation.display import DisplayState
from ..navigation.geometry import distance_bearing
from ..telemetry import game as game_mod
from ..telemetry.base import TelemetryProvider, TelemetryState
from .pairing import Pairing

CLIENT_DIR = (os.path.join(getattr(sys, "_MEIPASS", ""), "client") if getattr(sys, "frozen", False)   # packaged app
              else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "client")))
LEVEL_ID_RE = re.compile(r"^level_[a-z0-9_]{2,40}$")
SCHEMA = 1


def lan_ip() -> str | None:
    """Primary private IPv4 (no packets are sent; UDP connect only selects a route)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
    except OSError:
        return None
    a = [int(x) for x in ip.split(".")]
    private = a[0] == 10 or (a[0] == 172 and 16 <= a[1] <= 31) or (a[0] == 192 and a[1] == 168)
    return ip if private else None


class MapService:
    """Lazily builds level rasters off the sample loop; tracks readiness per level."""

    def __init__(self, paks: dict[str, str], log=print, satellite: dict[str, str] | None = None, downloader=None):
        self.paks = paks
        self.log = log
        self.downloader = downloader             # fetches missing satellite maps (see maps/download.py)
        self.satellite = satellite or {}         # level -> local satellite TIFF (preferred when it checks out)
        self.status: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.sat_lock = threading.Semaphore(1)   # one satellite build at a time (CPU / memory)
        self.sat_started: set[str] = set()

    def _sat_built(self, level: str) -> dict | None:
        tif = self.satellite.get(level)
        b = sat_mod.find_built(level, self.paks[level], tif) if tif else None
        return {"state": "ready", "dir": b[0], "manifest": b[1]} if b else None

    def _sat_wanted(self, level: str) -> bool:
        tif = self.satellite.get(level)
        return bool(tif) and level not in self.sat_started and not sat_mod.failed_marker(level, self.paks[level], tif)

    def get(self, level: str) -> dict:
        with self.lock:
            st = self.status.get(level)
        if st:
            return st
        if level not in self.paks:
            st = {"state": "unavailable", "reason": "no_local_archive"}
        else:
            st = self._sat_built(level)
            if not st:
                built = extract.find_built(level, self.paks[level])
                if built:
                    st = {"state": "ready", "dir": built[0], "manifest": built[1]}
                    if self._sat_wanted(level):          # show the relief map until the satellite map is ready
                        self.sat_started.add(level)
                        threading.Thread(target=self._build_sat, args=(level,), daemon=True).start()
                else:
                    st = {"state": "building", "progress": 0.0}
                    threading.Thread(target=self._build, args=(level,), daemon=True).start()
        with self.lock:
            self.status.setdefault(level, st)
            out = self.status[level]
        if self.downloader and level in self.paks and self.downloader.wanted(level, self.satellite.get(level)):
            threading.Thread(target=self._download, args=(level,), daemon=True).start()
        return out

    def _download(self, level):
        path = self.downloader.fetch(level, self.satellite.get(level))
        if path:
            self.adopt(level, path)

    def adopt(self, level, path):
        """A newly downloaded satellite map: used at once if the level is open, else when it is first opened."""
        self.satellite[level] = path
        if level not in self.paks or level not in self.status:
            return
        while self.status.get(level, {}).get("state") == "building":         # let the current build finish first
            time.sleep(1)
        self.sat_started.discard(level)                                      # a new file: build it (again)
        if self._sat_wanted(level):
            self.sat_started.add(level)
            self._build_sat(level)

    def _set(self, level, st):
        with self.lock:
            self.status[level] = st

    def _build_sat(self, level, prog=None) -> bool:
        with self.sat_lock:
            try:
                sat_mod.build(level, self.paks[level], self.satellite[level], progress=prog, log=self.log)
                st = self._sat_built(level)
            except Exception as e:
                self.log(f"satellite map not used for {level}: {e!r}")
                return False
        if st:
            self._set(level, st)
            self.log(f"satellite map ready for {level}: {st['manifest']['calibrationStatus']}")
        return bool(st)

    def _build(self, level):
        def prog(p):
            self._set(level, {"state": "building", "progress": p})
        if self._sat_wanted(level):
            self.sat_started.add(level)
            if self._build_sat(level, prog):
                return
        try:
            extract.build_level(level, self.paks[level], progress=prog)
            d, m = extract.find_built(level, self.paks[level])
            st = {"state": "ready", "dir": d, "manifest": m}
        except Exception as e:
            self.log(f"map build failed for {level}: {e!r}")
            st = {"state": "error", "reason": type(e).__name__ + ":" + str(e)[:80]}
        self._set(level, st)

    def public(self, level: str) -> dict:
        st = self.get(level)
        out = {k: v for k, v in st.items() if k not in ("dir", "manifest")}
        out["levelId"] = level
        if st["state"] == "ready":
            out["mapRevision"] = st["manifest"]["mapRevision"]
        return out


def poi_shown(level: str, p: dict, fog, progress, local_progress: bool) -> bool:
    """Live map markers: watchtowers always (as on the in-game map); the rest once explored and discovered."""
    if p["category"] == "watchtower":
        return True
    return fog.value(p["x"], p["z"]) == 255 and progress.allows(level, p, local_progress)


def client_version(client_dir: str = CLIENT_DIR) -> str:
    """Fingerprint of the phone page's files, so an open page reloads itself after an update (an old page talking to a
    newer bridge could draw things wrongly, e.g. without the fog layer)."""
    h = hashlib.blake2s(digest_size=8)
    for name in ("index.html", "app.js", "style.css"):
        try:
            with open(os.path.join(client_dir, name), "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(name.encode())
    return h.hexdigest()


def public_manifest(m: dict) -> dict:
    """Manifest with an affine public(east,north) -> pixel (at maxZoom) transform."""
    (m00, m01), (m10, m11) = game_mod.RAW_TO_PUBLIC
    mpp = m["metersPerPx"]
    rb = m["rawBounds"]
    # raw x = m00*e + m10*n ; raw z = m01*e + m11*n (orthonormal inverse = transpose)
    # px = (x - xMin)/mpp ; py = (zMax - z)/mpp  (north-up raster, see maps/extract.py)
    if m.get("imageYAxis") != "-z":
        raise ValueError("stale map cache layout")
    affine = [m00 / mpp, m10 / mpp, -rb["xMin"] / mpp,
              -m01 / mpp, -m11 / mpp, rb["zMax"] / mpp]
    keep = ("schemaVersion", "levelId", "mapRevision", "widthPx", "heightPx", "tileSizePx", "tileFormat",
            "minZoom", "maxZoom", "metersPerPx", "assetSource", "calibrationStatus")
    out = {k: m[k] for k in keep}
    out["attribution"] = m.get("attribution") or ""          # map pack credit, shown on the map
    out["publicToPixel"] = affine
    out["calibrationStatus"] = CALIBRATION.get(m["levelId"], m["calibrationStatus"])
    return out


CALIBRATION: dict[str, str] = {}


class Hub:
    def __init__(self, provider: TelemetryProvider, maps: MapService, rate: float, record: str | None = None):
        self.provider, self.maps, self.rate = provider, maps, rate
        self.clients: set[WebSocket] = set()
        self.seq = 0
        self.latest: dict | None = None
        self.record = open(record, "a") if record else None
        self.last_valid_mono: float | None = None
        self._last_sig = None
        self.names: dict[str, str] = {}
        self.display: DisplayState | None = None

        self.client_version = client_version()
        self.fog = COVERED
        self.fog_level = None
        self._fog_png: tuple[str, bytes | None] | None = None
        self.local_progress = False
        steam_id = local_steam_id() if provider.source == "live" else None
        found = save_dir(steam_id) if provider.source == "live" else None
        folder = Path(found) if found else None
        self.progress = MarkerProgress(folder)
        self.saves = SaveProgress(folder)

    def exploration(self, level):
        return self.fog if level == self.fog_level else COVERED

    def poi_revision(self, level, base):
        """Markers change with the fog and the save; map tiles only with the map itself (so they stay cached)."""
        if self.provider.source != "live":
            return base
        progress = self.progress.revision if self.local_progress else "session"
        return f"{base}-fog-{self.exploration(level).revision}-{progress}"

    def fog_png(self, level) -> tuple[str, bytes | None]:
        fog = self.exploration(level)
        if self._fog_png is None or self._fog_png[0] != fog.revision:
            self._fog_png = (fog.revision, fog.display())
        return self._fog_png

    def display_name(self, level: str) -> str | None:
        return self.names.get(level) or self.names.get(re.sub(r"_(new|crop)$", "", level))

    def build_msg(self) -> dict:
        st: TelemetryState = self.provider.sample()
        now = time.monotonic()
        self.seq += 1
        d = st.to_wire()
        d.update(type="state", schemaVersion=SCHEMA, seq=self.seq, clientVersion=self.client_version,
                 ageMs=int((now - st.capturedMono) * 1000))
        if self.display:
            snap = self.display.snapshot()
            d["displayRevision"] = snap["revision"]
            d["pcMinimapConnected"] = snap["pcMinimapHost"]["connected"]
        if self.provider.source == "live":
            reader = getattr(self.provider, "reader", None)
            fog_reader = getattr(reader, "fog", None)
            self.fog_level = st.levelId
            self.fog = fog_reader.get(st.levelId) if fog_reader else COVERED
            self.local_progress = not st.sessionPlayers and not any(v["kind"] == "player" for v in st.vehicles or ())
            self.progress.refresh()
            self.saves.refresh()
            def visible(point):
                (a, b), (c, e) = game_mod.RAW_TO_PUBLIC
                x, z = point["eastM"], point["northM"]
                return self.fog.value(a*x + c*z, b*x + e*z) == 255
            if d.get("vehicles"):
                d["vehicles"] = [v for v in d["vehicles"] if visible(v)]
            if d.get("cargo"):
                shown = {"self"} | {v["id"] for v in d.get("vehicles") or ()}
                d["cargo"] = [c for c in d["cargo"] if c["on"] in shown and visible(c)]
        sig = (st.status, st.levelId, st.truckKey, st.sessionId, tuple(st.reasons[:1]))
        if sig != self._last_sig:
            self._last_sig = sig
            print(time.strftime("%H:%M:%S"), "state:", st.status, st.levelId, "truck", st.truckKey,
                  "session", st.sessionId, st.reasons, flush=True)
        if st.valid:
            self.last_valid_mono = st.capturedMono
            if self.record:
                self.record.write(json.dumps(d) + "\n")
                self.record.flush()
        if st.levelId and LEVEL_ID_RE.match(st.levelId) or st.source != "live" and st.levelId:
            d["levelName"] = self.display_name(st.levelId)
            d["map"] = self.maps.public(st.levelId)
            if d["map"]["state"] == "ready":
                d["mapRevision"] = d["map"]["mapRevision"]
                d["poiRevision"] = self.poi_revision(st.levelId, d["mapRevision"])
                if st.source == "live":
                    d["map"]["exploration"] = "ready" if self.fog.grid else "waiting"
                    fog = self.exploration(st.levelId)
                    m = self.maps.get(st.levelId).get("manifest")
                    d["fog"] = {"revision": fog.revision, **(fog.geometry(m) or {})} if m else {"revision": "covered"}
            # clients refetch the objective list when the save (or whose session it is) changes
            d["objectivesRevision"] = (f"{st.levelId}-{self.saves.revision if self.local_progress else 'session'}"
                                       if st.source == "live" else f"{st.levelId}-demo")
        # straight-line guidance to the next point of the in-game route
        if st.valid and d.get("gameRoute"):
            nxt = d["gameRoute"][0]
            dist, brg = distance_bearing(st.pose.eastM, st.pose.northM, nxt["eastM"], nxt["northM"])
            d["guidance"] = {"type": "straight-line", "target": "game-route", "index": 1,
                             "distanceM": round(dist, 1), "bearingDeg": round(brg, 1)}
        return d

    async def loop(self):
        period = 1.0 / self.rate
        while True:
            try:
                msg = self.build_msg()
                self.latest = msg
                txt = json.dumps(msg)
                dead = []
                for ws in list(self.clients):
                    try:
                        await asyncio.wait_for(ws.send_text(txt), timeout=1.0)
                    except Exception:
                        dead.append(ws)
                for ws in dead:
                    self.clients.discard(ws)
            except Exception as e:  # keep serving
                print("hub error:", repr(e))
            await asyncio.sleep(period)

    async def broadcast(self, msg: dict):
        txt = json.dumps(msg)
        for ws in list(self.clients):
            try:
                await ws.send_text(txt)
            except Exception:
                self.clients.discard(ws)


class DisplayPatch(BaseModel):
    pcMinimap: dict = Field(default_factory=dict)


class PhoneAccess(BaseModel):
    enabled: bool


class PairIn(BaseModel):
    code: str = Field(min_length=8, max_length=64)


def make_provider(a, levels: set[str]) -> TelemetryProvider:
    if a.provider == "game":
        return game_mod.GameProvider(levels, rate_hz=a.rate)
    if a.provider == "mock":
        from ..telemetry.mock import MockProvider
        lv = "level_us_01_01" if "level_us_01_01" in levels else "mock_level"
        return MockProvider(level=lv)
    from ..telemetry.mock import ReplayProvider
    if not a.replay_file:
        raise SystemExit("--replay-file is required for --provider replay")
    return ReplayProvider(a.replay_file)


def create_app(provider: TelemetryProvider, paks: dict[str, str], port: int, lan: bool,
               rate: float = 10.0, record: str | None = None,
               display_path: str | None = None, names: dict[str, str] | None = None,
               strings: dict[str, str] | None = None,
               satellite: dict[str, str] | None = None, ui: UIAssets | None = None,
               objectives: Catalog | None = None, models: VehicleModels | None = None,
               downloader: MapDownloader | None = None, settings_path: str | None = None) -> FastAPI:
    maps = MapService(paks, satellite=satellite, downloader=downloader)
    display = DisplayState(display_path)
    hub = Hub(provider, maps, rate, record)
    sync = SatelliteSync(downloader, paks, maps.satellite,
                         on_new=lambda lv, p: threading.Thread(target=maps.adopt, args=(lv, p), daemon=True).start())
    hub.names = names or {}
    hub.display = display
    loop_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    phone = {"on": bool(lan), "ip": lan_ip()}                 # phone access: the switch and the address phones use
    if settings_path and not lan:
        try:
            with open(settings_path, encoding="utf-8") as f:
                phone["on"] = bool(json.load(f).get("phoneAccess"))
        except (OSError, ValueError, AttributeError):
            pass
    if not phone["ip"]:
        phone["on"] = False

    def host_ok(host: str) -> bool:
        return host in loop_hosts or bool(phone["on"] and phone["ip"] and host == f"{phone['ip']}:{port}")
    pairing = Pairing(path=os.path.join(data_dir(), "sessions.json"))

    @asynccontextmanager
    async def lifespan(app):
        provider.start()
        sync.start_check()                       # are all installed levels' satellite maps here and current?
        task = asyncio.create_task(hub.loop())
        yield
        task.cancel()
        provider.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub, app.state.pairing, app.state.phone = hub, pairing, phone
    app.state.display = display
    app.state.maps = maps
    app.state.satellite_sync = sync

    def is_loopback(req_client, host: str) -> bool:
        return req_client is not None and req_client.host in ("127.0.0.1", "::1") and \
            host.split(":")[0] in ("127.0.0.1", "localhost", "[::1]")

    def local_client(conn) -> bool:
        return conn.client is not None and conn.client.host in ("127.0.0.1", "::1")

    def authorized(conn) -> bool:
        host = conn.headers.get("host", "")
        if is_loopback(conn.client, host):
            return True
        return pairing.valid_session(conn.cookies.get("tn_session"))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "")
        if not phone["on"] and not local_client(request):
            return JSONResponse({"error": "phone_access_off"}, status_code=403)
        if not host_ok(host):
            return JSONResponse({"error": "bad_host"}, status_code=421)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin != f"http://{host}":
                return JSONResponse({"error": "bad_origin"}, status_code=403)
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self' ws://" + host + "; frame-ancestors 'none'")
        return resp

    def require(request: Request):
        if not authorized(request):
            raise HTTPException(401, "pairing_required")

    # ---------------------------------------------------------------- static client
    @app.get("/")
    async def index():
        return FileResponse(os.path.join(CLIENT_DIR, "index.html"), headers={"Cache-Control": "no-cache"})

    ui = ui or UIAssets(None)

    @app.get("/ui/{name}.png")
    def ui_asset(name: str):
        """Art decoded from the player's own game files (see ui_assets.py); 204 when unavailable."""
        data = ui.get(name) if re.fullmatch(r"[a-z_\-]{1,40}", name) else None
        if data is None:
            return Response(status_code=204)
        return Response(data, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})

    models = models or VehicleModels(None)

    @app.get("/api/v1/models/{name}")
    def vehicle_model(name: str, request: Request):
        """Top-down drawing of a truck, trailer or cargo (see vehicle_models.py), from the player's own install."""
        require(request)
        data = models.get(name) if re.fullmatch(r"[a-z0-9_]{1,80}", name) else None
        if data is None:
            raise HTTPException(404, "unknown model")
        return JSONResponse(data, headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/hud-brush.png")
    def brush_image():
        return ui_asset("brush-mask")

    @app.get("/static/fonts/{name}")
    async def font(name: str):
        """Bundled Barlow Condensed (SIL OFL 1.1, see client/fonts/OFL.txt)."""
        if not re.fullmatch(r"barlow-condensed-[0-9]{3}-latin(-ext)?\.woff2|OFL\.txt", name):
            raise HTTPException(404)
        p = os.path.join(CLIENT_DIR, "fonts", name)
        if not os.path.isfile(p):
            raise HTTPException(404)
        return FileResponse(p, headers={"Cache-Control": "public, max-age=2592000, immutable"})

    @app.get("/static/{name}")
    async def static(name: str):
        if not re.fullmatch(r"[a-z0-9_\-]+\.(js|css|svg|webmanifest)", name):
            raise HTTPException(404)
        p = os.path.join(CLIENT_DIR, name)
        if not os.path.isfile(p):
            raise HTTPException(404)
        return FileResponse(p, headers={"Cache-Control": "no-cache"})

    # ---------------------------------------------------------------- health / pairing
    @app.get("/api/v1/health")
    async def health(request: Request):
        ok = authorized(request)
        out = {"ok": True, "paired": ok, "schemaVersion": SCHEMA}
        if ok:
            out["version"] = update_info.app_version()
        return out

    @app.post("/api/v1/pair")
    async def pair(body: PairIn, request: Request):
        ipaddr = request.client.host if request.client else "?"
        sid = pairing.redeem(body.code, ipaddr)
        if not sid:
            raise HTTPException(403, "invalid_or_expired_code")
        resp = JSONResponse({"paired": True})
        resp.set_cookie("tn_session", sid, max_age=pairing.SESSION_TTL, httponly=True, samesite="strict")
        return resp

    @app.delete("/api/v1/pair")
    async def unpair(request: Request):
        pairing.revoke(request.cookies.get("tn_session"))
        resp = JSONResponse({"paired": False})
        resp.delete_cookie("tn_session")
        return resp

    @app.get("/api/v1/pairing")
    async def pairing_info(request: Request):
        """Loopback only: whether phone access is on, and (if so) a fresh pairing code + URL for the phone."""
        if not is_loopback(request.client, request.headers.get("host", "")):
            raise HTTPException(403)
        if not phone["on"]:
            return {"lan": False, "available": bool(lan_ip())}
        code = pairing.issue()
        url = f"http://{phone['ip']}:{port}/#pair={code}"
        return {"lan": True, "available": True, "url": url, "expiresInS": pairing.CODE_TTL, "devices": pairing.devices(),
                "warning": "Plain HTTP on the local network: use only on a trusted home Wi-Fi."}

    @app.post("/api/v1/phone-access")
    async def phone_access(request: Request, body: PhoneAccess):
        """Loopback only: switch phone access on or off. Off also drops phones that are connected."""
        if not is_loopback(request.client, request.headers.get("host", "")):
            raise HTTPException(403)
        if body.enabled:
            phone["ip"] = lan_ip() or phone["ip"]             # the network may have changed since start
            if not phone["ip"]:
                raise HTTPException(409, "no_private_network")
        phone["on"] = body.enabled
        if settings_path:
            try:
                with open(settings_path, "w", encoding="utf-8") as f:
                    json.dump({"phoneAccess": body.enabled}, f)
            except OSError:
                pass
        if not body.enabled:
            for ws in list(hub.clients):
                if not local_client(ws):
                    hub.clients.discard(ws)
                    try:
                        await ws.close(code=4403)
                    except Exception:
                        pass
        return {"lan": phone["on"]}

    @app.get("/api/v1/pairing/qr.svg")
    async def pairing_qr(request: Request, url: str):
        if not is_loopback(request.client, request.headers.get("host", "")):
            raise HTTPException(403)
        if not phone["on"] or not url.startswith(f"http://{phone['ip']}:{port}/#pair="):
            raise HTTPException(400)
        import io
        import segno
        buf = io.BytesIO()
        segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff")
        return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})

    # ---------------------------------------------------------------- data
    @app.get("/api/v1/session")
    async def session(request: Request):
        require(request)
        diag = {}
        if isinstance(provider, game_mod.GameProvider):
            diag = {"readMs": provider.read_ms}
        return {"latest": hub.latest, "provider": provider.source,
                "diagnostics": diag}

    def map_dir(level: str) -> tuple[str, dict]:
        if not LEVEL_ID_RE.match(level):
            raise HTTPException(404)
        st = maps.get(level)
        if st["state"] != "ready":
            raise HTTPException(409, st["state"])
        return st["dir"], st["manifest"]

    @app.get("/api/v1/maps/{level}/manifest")
    async def manifest(level: str, request: Request):
        require(request)
        meta = public_manifest(map_dir(level)[1])
        return JSONResponse(meta, headers={"Cache-Control": "no-store"})

    native_tiles: dict[str, sat_mod.TiffTiles] = {}
    tile_packs: dict[str, sat_mod.TiledPack] = {}

    @app.get("/api/v1/maps/{level}/tiles/{z}/{x}/{y}")
    async def tile(level: str, z: int, x: int, y: int, request: Request, rev: str = ""):
        require(request)
        d, m = map_dir(level)
        if not (m["minZoom"] <= z <= m["maxZoom"]) or x < 0 or y < 0 or x > 4096 or y > 4096:
            raise HTTPException(404)
        cc = "private, max-age=604800, immutable" if rev == m["mapRevision"] else "no-cache"
        media = "image/webp" if m["tileFormat"] == "webp" else "image/jpeg"
        pk = m.get("pack")
        if pk:                                       # pre-tiled map: every zoom straight out of the .tmap file
            t = tile_packs.get(pk["path"])
            if t is None or t.stamp != pk["stamp"]:
                try:
                    t = tile_packs[pk["path"]] = sat_mod.TiledPack(pk["path"])
                except (OSError, sat_mod.SatelliteError):
                    raise HTTPException(404)
            if t.stamp != pk["stamp"]:
                raise HTTPException(404)
            try:
                data = await asyncio.to_thread(t.tile, z, x, y)
            except (IndexError, OSError, sat_mod.SatelliteError):
                raise HTTPException(404)
            return Response(data, media_type="image/webp", headers={"Cache-Control": cc})
        nat = m.get("native")
        if nat and z == nat["zoom"]:                 # full zoom: the original tile, straight out of the TIFF
            t = native_tiles.get(nat["path"])
            if t is None:
                try:
                    t = native_tiles[nat["path"]] = sat_mod.TiffTiles(nat["path"])
                except (OSError, sat_mod.SatelliteError):
                    raise HTTPException(404)
            if t.stamp != nat["stamp"]:
                raise HTTPException(404)
            try:
                data = await asyncio.to_thread(t.raw, x, y)
            except (IndexError, OSError, sat_mod.SatelliteError):
                raise HTTPException(404)
            return Response(data, media_type=media, headers={"Cache-Control": cc})
        p = os.path.join(d, "tiles", str(z), f"{x}_{y}.{m['tileFormat']}")
        if not os.path.isfile(p):
            raise HTTPException(404)
        return FileResponse(p, media_type=media, headers={"Cache-Control": cc})

    @app.get("/api/v1/maps/{level}/fog")
    def fog_image(level: str, request: Request):
        """The fog layer of the live map (see Exploration.display); 204 while it covers everything."""
        require(request)
        if not LEVEL_ID_RE.match(level):
            raise HTTPException(404)
        rev, png = hub.fog_png(level)
        if png is None:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        return Response(png, media_type="image/png", headers={"Cache-Control": "no-store", "X-Fog-Revision": rev})

    poi_cache: dict[str, list] = {}

    @app.get("/api/v1/maps/{level}/pois")
    async def pois(level: str, request: Request):
        require(request)
        d, m = map_dir(level)
        key = f"{level}|{m['mapRevision']}"
        if key not in poi_cache:
            try:
                raw = json.load(open(os.path.join(d, "pois.json")))
            except (OSError, ValueError):
                raw = []
            poi_cache[key] = raw
        (m00, m01), (m10, m11) = game_mod.RAW_TO_PUBLIC
        fog = hub.exploration(level)
        out = [{"id": p["id"], "category": p["category"], "icon": p["icon"],
                "name": name_for(p, strings or {}),
                "eastM": round(m00 * p["x"] + m01 * p["z"], 2),
                "northM": round(m10 * p["x"] + m11 * p["z"], 2)} for p in poi_cache[key]
               if provider.source != "live" or poi_shown(level, p, fog, hub.progress, hub.local_progress)]
        return JSONResponse({"levelId": level, "mapRevision": hub.poi_revision(level, m["mapRevision"]),
                             "categories": CATEGORY_ORDER, "pois": out}, headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/objectives/{level}")
    def objectives_list(level: str, request: Request):
        """Tasks, contracts and contests of one map with the player's progress (read-only).

        Progress comes from the local save, so it is only known in the player's own session; in someone else's
        session every status is "unknown", and only objectives starting in explored land (and contracts) are listed
        as discovered."""
        require(request)
        if not LEVEL_ID_RE.match(level) or level not in paks or objectives is None:
            raise HTTPException(404, "unknown level")
        items = objectives.for_level(level, game_mod.RAW_TO_PUBLIC)
        live = provider.source == "live"
        prog = hub.saves if live and hub.local_progress else None
        fog = hub.exploration(level)
        (a, b), (c, e) = game_mod.RAW_TO_PUBLIC
        det = a * e - b * c

        def seen(o):
            if not live:
                return True
            g = o.get("giver") or next((s.get("target") for st in o["stages"] for s in st["steps"]
                                        if s.get("target") and "eastM" in s["target"]), None)
            if not g or "eastM" not in g or not det:
                return False
            east, north = g["eastM"], g["northM"]
            return fog.value((e * east - b * north) / det, (a * north - c * east) / det) == 255
        if prog is not None:
            prog.refresh()
        out = [dict(o, state=objective_status(o, prog, prog is None and seen(o)) if live else {"status": "available"})
               for o in items]
        return JSONResponse({"levelId": level, "session": "own" if prog else ("other" if live else "demo"),
                             "revision": f"{level}-{prog.revision if prog else ('session' if live else 'demo')}",
                             "objectives": out}, headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/update")
    async def get_update(request: Request):
        """A newer release than this build, found by the launcher's update check (null otherwise)."""
        require(request)
        return {"available": update_info.available}

    @app.get("/api/v1/satellite")
    async def satellite_status(request: Request):
        """Installed levels whose satellite map is missing or outdated (checked on start), and download progress."""
        require(request)
        st = sync.snapshot()
        st["names"] = {lv: hub.display_name(lv) or lv for lv in st["missing"] + st["outdated"]}
        return JSONResponse(st, headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/satellite/download")
    async def satellite_download(request: Request):
        """Download every missing or outdated satellite map for the installed levels, in the background."""
        require(request)
        if sync.snapshot()["state"] == "disabled":
            raise HTTPException(409, "map downloads are off")
        sync.start_download()
        return sync.snapshot()

    @app.get("/api/v1/display")
    async def get_display(request: Request, host: int = 0):
        require(request)
        if host and is_loopback(request.client, request.headers.get("host", "")):
            was = display.snapshot()["pcMinimapHost"]["connected"]
            display.host_ping()                       # heartbeat from the PC minimap window
            if not was:
                await hub.broadcast({"type": "display", **display.snapshot()})
        return display.snapshot()

    @app.patch("/api/v1/display")
    async def patch_display(body: DisplayPatch, request: Request):
        require(request)
        try:
            snap = display.update(body.pcMinimap)
        except ValueError as e:
            raise HTTPException(422, str(e))
        await hub.broadcast({"type": "display", **snap})
        return snap

    @app.websocket("/api/v1/live")
    async def live(ws: WebSocket):
        host = ws.headers.get("host", "")
        if (not phone["on"] and not local_client(ws)) or not host_ok(host) or ws.headers.get("origin") != f"http://{host}" or not authorized(ws):
            await ws.close(code=4401)
            return
        await ws.accept()
        await ws.send_text(json.dumps({"type": "display", **display.snapshot()}))
        if hub.latest:
            await ws.send_text(json.dumps(hub.latest))
        hub.clients.add(ws)
        try:
            while True:
                await ws.receive_text()      # clients only send pings; ignored
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(ws)

    return app


def run(a):
    import uvicorn
    inst = find_install()
    paks = level_paks(inst) if inst else {}
    provider = make_provider(a, set(paks))
    txt = strings_text(inst) if inst else ""
    host = a.host or "0.0.0.0"          # reachable from the network; phone access is a switch inside the app
    sat_root = getattr(a, "satellite", None) or os.environ.get("TRAILNAV_SATELLITE") or sat_mod.default_pack_dir()
    downloaded = os.path.join(data_dir(), "satellite")
    satellite = {**sat_mod.discover(downloaded), **sat_mod.discover(sat_root)}
    want_downloads = getattr(a, "map_downloads", None)
    if want_downloads is None:                       # the packaged app fetches maps; a source checkout only if asked
        want_downloads = bool(getattr(sys, "frozen", False))
    downloader = MapDownloader(downloaded) if want_downloads else None
    names = level_names(inst, txt) if inst else {}
    names.update(sat_mod.display_names(sat_root))
    if satellite:
        print(f"Satellite maps: {len(satellite)} in {sat_root} "
              f"({len(set(satellite) & set(paks))} for installed levels; checked against the game on first use)")
    models = VehicleModels(inst.paks_dir if inst else None)
    if isinstance(provider, game_mod.GameProvider):
        provider.reader.class_meshes = models.mesh_classes   # in-memory mesh name -> class
        provider.reader.class_bodies = models.body_bones      # which body the game reports, per class
        provider.reader.class_wheels = models.wheel_points
    app = create_app(provider, paks, a.port, a.lan, rate=a.rate, record=a.record,
                     display_path=os.path.join(data_dir(), "display.json"),
                     settings_path=os.path.join(data_dir(), "settings.json"),
                     names=names,
                     strings=string_table(txt) if txt else {},
                     satellite=satellite, ui=UIAssets(inst.paks_dir if inst else None),
                     objectives=Catalog(inst.paks_dir if inst else None, paks, full_strings(txt),
                                        names),
                     models=models, downloader=downloader)
    print(f"TrailNav bridge: provider={provider.source} http://127.0.0.1:{a.port}/")
    ph = app.state.phone
    print("Phone access: " + (f"ON - http://{ph['ip']}:{a.port}/ (plain HTTP, trusted network only)" if ph["on"] else
                              "off (switch it on under Pair phone)"))
    uvicorn.run(app, host=host, port=a.port, log_level="warning", ws_ping_interval=10)
