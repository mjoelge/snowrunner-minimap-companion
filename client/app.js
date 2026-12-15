// TrailNav client: one renderer for phone GPS and PC minimap. No dependencies.
// World convention from the bridge: east/north metres, heading clockwise from north.
"use strict";

const API = "/api/v1";
const TRAIL_MAX_M = 1000;
const STALE_MS = 1000, LOST_MS = 5000, INTERP_DELAY_MS = 120, MAX_INTERP_JUMP_M = 30;
const params = new URLSearchParams(location.search);
const OVERLAY = params.get("overlay") === "1";
const isLoopback = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);

const $ = (id) => document.getElementById(id);
const canvas = $("map"), ctx = canvas.getContext("2d");
if (OVERLAY) document.body.classList.add("overlay");
// Desktop browsers (mouse, wide window) get a 1.5x UI: the map keeps its scale, controls and markers grow.
const DESKTOP_MQ = typeof matchMedia === "function" ? matchMedia("(hover: hover) and (pointer: fine) and (min-width: 900px)") : null;
let UI = 1;
function applyUiScale() { UI = DESKTOP_MQ && DESKTOP_MQ.matches && !OVERLAY ? 1.5 : 1; document.body.classList.toggle("desktop", UI > 1); }
applyUiScale();
if (DESKTOP_MQ && DESKTOP_MQ.addEventListener) DESKTOP_MQ.addEventListener("change", applyUiScale);

// ------------------------------------------------------------------ state
const S = {
  ws: null, wsOpen: false, lastMsgAt: 0, lastValidAt: 0,
  samples: [],            // {t, e, n, h, key}
  latest: null,           // last state message
  display: null,          // shared PC-minimap settings from the bridge
  pois: {},               // levelId -> {mapRevision, pois} | "loading" | "error"
  layers: null,           // set after LAYERS is defined
  manifests: {},          // levelId -> manifest | "loading" | "error"
  tiles: new Map(),       // url -> {img, ok, used}
  // camera: centre in world metres (ce, cn) and zoom in metres per CSS px (independent of the map's resolution)
  view: { mode: localStorage.getItem("tn.mode") || "heading", blend: (localStorage.getItem("tn.mode") || "heading") === "heading" ? 1 : 0, zoomAnim: null, turnAnim: null, mpp: 0.2, ce: null, cn: null,
          manual: false, lastTouch: 0, movingSince: 0, resume: null, speed: 0, zooming: false, lastT: 0,
          autoZoom: stored("tn.autozoom", "1") === "1" },
  trail: [], trailM: 0, trailKey: null,
  showTrail: stored("tn.trail", "1") === "1",
  dpr: 1, w: 0, h: 0,
};

function safeStore(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }
function stored(k, dflt) { try { const v = localStorage.getItem(k); return v === null ? dflt : v; } catch (_) { return dflt; } }

// ------------------------------------------------------------------ layers / marker styles
const LAYERS = [
  ["gameroute", "In-game route", false],
  ["players", "Other players", true], ["vehicles", "Parked trucks & trailers", true],
  ["garage", "Garages", true], ["fuel", "Fuel", true], ["service", "Service & resupply", true],
  ["gateway", "Gateways", true], ["watchtower", "Watchtowers", true], ["trailer_store", "Trailer stores", true],
  ["delivery", "Delivery points", true], ["upgrade", "Upgrades", false], ["task", "Tasks", false],
  ["contest", "Contests", false], ["other", "Other", false], ["labels", "Marker names", true],
];
// Paths use a 16 × 16 coordinate system centred on the marker.
const MARK = {
  garage: ["#285d8d", "M-6 5V-2L0-6 6-2V5H3V0H-3V5Z"],
  fuel: ["#23764c", "M-5 5V-5H1V5M-6 5H2M-5-1H1M1-2H3V3Q5 6 6 3V-2L3-5"],
  service: ["#23764c", "M-5 5L0 0Q-3-5 2-6L1-3 3-1 6-3Q6 2 2 2L-3 6Z"],
  gateway: ["#52616c", "M-6-3H5L2-6M6 3H-5L-2 6"],
  watchtower: ["#424c46", "M-6-3L0-6 6-3ZM-4-2V0H4V-2M-2 0L-5 6M2 0L5 6M-3 4H3"],
  trailer_store: ["#285d8d", "M-6-4H4V2H-6ZM4 2H6M-4 4H-2M1 4H3"],
  delivery: ["#806334", "M-6-3L0-6 6-3V3L0 6-6 3ZM-6-3L0 0 6-3M0 0V6"],
  upgrade: ["#86671a", "M-5 0L0-5 5 0M-5 5L0 0 5 5"],
  task: ["#86671a", "M-4-5H4V6H-4ZM-2-1H2M-2 2H1"],
  contest: ["#a65924", "M-3-5H3V-2Q3 2 0 2Q-3 2-3-2ZM-3-4H-6Q-6 0-3 0M3-4H6Q6 0 3 0M0 2V5M-3 5H3"],
  other: ["#52616c", "M0-4L4 0 0 4-4 0Z"],
};
const markerPaths = new Map();
// Marker pictograms from the player's own game files (bridge /ui/icon-<category>.png); the vector drawings above
// are the fallback when the install doesn't provide them.
const ICONS = {};
for (const k of Object.keys(MARK)) {
  if (k === "other") continue;
  const im = new Image(); im.onload = () => { if (im.naturalWidth > 1) ICONS[k] = im; }; im.src = `/ui/icon-${k}.png`;
}
function paintMarker(ctx, category) {
  const [color, path] = MARK[category] || MARK.other;
  const icon = ICONS[category];
  ctx.beginPath();
  ctx.arc(0, 0, 12, 0, Math.PI * 2);
  ctx.fillStyle = icon ? "#151a16" : color;
  ctx.fill();
  ctx.strokeStyle = icon ? color : "#242721";
  ctx.lineWidth = icon ? 2.5 : 2;
  ctx.stroke();
  if (icon) {                                     // fit the pictogram into a 15 px box
    const k = 15 / Math.max(icon.naturalWidth, icon.naturalHeight), w = icon.naturalWidth * k, h = icon.naturalHeight * k;
    ctx.drawImage(icon, -w / 2, -h / 2, w, h);
    return;
  }
  if (!markerPaths.has(path)) markerPaths.set(path, new Path2D(path));
  ctx.strokeStyle = "#fffdf2";
  ctx.lineJoin = ctx.lineCap = "round";
  ctx.lineWidth = 1.6;
  ctx.stroke(markerPaths.get(path));
}
// Game art (panels, brushes) is used when the bridge can decode it from the player's install.
try { const t = params.get("text") || localStorage.getItem("tn.text"); if (t === "1" || t === "2") { localStorage.setItem("tn.text", t); document.documentElement.classList.toggle("t2", t === "2"); } } catch (_) {}
{
  const ready = () => document.body.classList.add("ui-ready"), cap = setTimeout(ready, 2000);
  const img = (u) => new Promise((ok) => { const i = new Image(); i.onload = i.onerror = () => ok(); i.src = u; });
  fetch("/ui/panel-wide.png").then((r) => {
    if (r.status !== 200) return;
    document.body.classList.add("game-art");
    return Promise.all(["/ui/panel-wide.png", "/ui/panel-tall.png", "/ui/brush-yellow.png"].map(img));
  }).catch(() => {}).finally(() => { clearTimeout(cap); ready(); });
}
function loadLayers() {
  let saved = {}; try { saved = JSON.parse(localStorage.getItem("tn.layers") || "{}"); } catch (_) {}
  const o = {}; for (const [k, , def] of LAYERS) o[k] = k in saved ? !!saved[k] : def; return o;
}
S.layers = loadLayers();

// ------------------------------------------------------------------ math
const wrap360 = (a) => ((a % 360) + 360) % 360;
const angDiff = (a, b) => { let d = (b - a) % 360; if (d > 180) d -= 360; if (d <= -180) d += 360; return d; };
const rad = (d) => d * Math.PI / 180;

function toPx(m, e, n) { const A = m.publicToPixel; return [A[0] * e + A[1] * n + A[2], A[3] * e + A[4] * n + A[5]]; }
function fromPx(m, x, y) {
  const A = m.publicToPixel, det = A[0] * A[4] - A[1] * A[3];
  const dx = x - A[2], dy = y - A[5];
  return [(A[4] * dx - A[1] * dy) / det, (-A[3] * dx + A[0] * dy) / det];
}
function dirPx(m, hdgDeg) { // unit heading -> pixel-space direction
  const A = m.publicToPixel, se = Math.sin(rad(hdgDeg)), cn = Math.cos(rad(hdgDeg));
  return [A[0] * se + A[1] * cn, A[3] * se + A[4] * cn];
}

// ------------------------------------------------------------------ pairing / bootstrap
async function api(path, opts = {}) {
  const r = await fetch(API + path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) {
    let detail = null;
    try { detail = (await r.json()).detail; } catch (_) { /* not JSON */ }
    throw Object.assign(new Error(path + " " + r.status), { status: r.status, detail });
  }
  return r.json();
}

async function boot() {
  const m = location.hash.match(/pair=([A-Za-z0-9_\-]+)/);
  if (m) {
    history.replaceState(null, "", location.pathname + location.search);   // drop code from URL
    try { await api("/pair", { method: "POST", body: JSON.stringify({ code: m[1] }) }); }
    catch (e) { showMsg("Pairing failed", "The code is expired or already used. Generate a new one on the PC."); return; }
  }
  const h = await api("/health").catch(() => null);
  if (!h) { showMsg("Cannot reach TrailNav", "Is the bridge running on the PC?"); setTimeout(boot, 3000); return; }
  if (!h.paired) { showMsg("Not paired", "On the PC, open TrailNav and select Pair phone to show a pairing QR code, then scan it with this phone."); return; }
  hideMsg();
  if (h.version && /^(v?[\d.]+|dev)$/.test(h.version)) {
    $("app-version").textContent = /^\d/.test(h.version) ? "v" + h.version : h.version;
    $("app-version").classList.remove("hidden");
  }
  if (isLoopback && !OVERLAY) $("btn-phone").classList.remove("hidden");
  connect();
  requestAnimationFrame(frame);
  if (isLoopback && !OVERLAY) showUpdate();
  if (!OVERLAY) checkSatellite();
}

// Satellite maps: the bridge checks the installed levels against the published maps on start. Missing or outdated
// ones are listed in a pop-up whose button downloads them all, then reloads the app.
const fmtSize = (b) => b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(b / 1e6)) + " MB";
async function checkSatellite(polling) {
  const st = await api("/satellite").catch(() => null);
  if (!st) return;
  const dlg = $("satsheet");
  if (st.state === "checking") { setTimeout(() => checkSatellite(polling), 1500); return; }
  if (st.state === "done") { if (polling) location.reload(); else if (dlg.open) dlg.close(); return; }
  if (!["needed", "downloading", "failed"].includes(st.state) || (!polling && S.satLater)) return;
  const levels = st.missing.concat(st.outdated), name = (lv) => (st.names && st.names[lv]) || lv;
  const busy = st.state === "downloading";
  const n = levels.length, maps = n === 1 ? "1 map" : n + " maps";
  $("sat-text").textContent = busy
    ? `Downloading satellite maps… ${fmtSize(st.doneBytes)} of ${fmtSize(st.bytes)}` + (st.current ? ` (${name(st.current)})` : "") + ". The app reloads when it is done."
    : st.state === "failed"
      ? `${maps} could not be downloaded (${fmtSize(st.bytes)}). Check the internet connection and try again.`
      : `${st.missing.length ? st.missing.length + " missing" : ""}${st.missing.length && st.outdated.length ? " and " : ""}${st.outdated.length ? st.outdated.length + " outdated" : ""} satellite ${n === 1 ? "map" : "maps"} for your installed levels (${fmtSize(st.bytes)}). Those levels show the plain relief map until their maps are downloaded.`;
  const bar = $("sat-progress"), pct = st.bytes ? Math.round(100 * st.doneBytes / st.bytes) : 0;
  bar.classList.toggle("hidden", !busy); bar.firstElementChild.style.width = pct + "%"; bar.setAttribute("aria-valuenow", String(pct));
  const list = $("sat-list"); list.innerHTML = "";
  for (const lv of levels) {
    const li = document.createElement("li");
    li.textContent = name(lv) + (st.outdated.includes(lv) ? " (update)" : "");
    list.appendChild(li);
  }
  $("sat-go").disabled = busy; $("sat-go").textContent = busy ? "Downloading…" : st.state === "failed" ? "Try again" : "Download assets and reload app";
  $("sat-later").textContent = busy ? "Hide" : "Later";
  if (!dlg.open && !S.satLater) dlg.showModal();
  if (busy) setTimeout(() => checkSatellite(true), 1000);       // hidden or not: reload once it is done
}
$("sat-go").onclick = async () => {
  $("sat-go").disabled = true; S.satLater = false;
  try { await api("/satellite/download", { method: "POST" }); } catch (_) { $("sat-go").disabled = false; return; }
  checkSatellite(true);
};
$("sat-later").onclick = () => { S.satLater = true; $("satsheet").close(); };
$("satsheet").addEventListener("cancel", () => { S.satLater = true; });

// A newer release than this build (the launcher checks GitHub on start); shown on the PC only.
async function showUpdate() {
  const u = await api("/update").catch(() => null);
  const a = u && u.available;
  if (!a || !/^v[\d.]+$/.test(a.tag) || !String(a.url).startsWith("https://github.com/")) return;
  const el = $("update-note");
  el.textContent = `Update ${a.tag}`; el.href = a.url; el.classList.remove("hidden");
}

function showMsg(title, sub) {
  const el = $("overlay-msg");
  el.innerHTML = "";
  const box = document.createElement("div"); box.className = "box";
  const b = document.createElement("b"); b.textContent = title; box.appendChild(b);
  const s = document.createElement("small"); s.textContent = sub; box.appendChild(s);
  el.appendChild(box); el.classList.remove("hidden");
}
function hideMsg() { $("overlay-msg").classList.add("hidden"); }

// ------------------------------------------------------------------ transport
let backoff = 500;
function connect() {
  const ws = new WebSocket(`ws://${location.host}${API}/live`);
  S.ws = ws;
  ws.onopen = () => { S.wsOpen = true; backoff = 500; };
  ws.onmessage = (ev) => {
    let d; try { d = JSON.parse(ev.data); } catch (_) { return; }
    S.lastMsgAt = performance.now();
    if (d.type === "state") onState(d);
    else if (d.type === "display") onDisplay(d);
  };
  ws.onclose = (ev) => {
    S.wsOpen = false;
    if (ev.code === 4401) { showMsg("Not paired", "This device's pairing expired. Pair again from the PC."); return; }
    setTimeout(connect, backoff); backoff = Math.min(5000, backoff * 2);
  };
  ws.onerror = () => {};
}

function onDisplay(d) {
  S.display = d;
  if (OVERLAY) { setMode(d.pcMinimap.mode, false); S.view.mpp = RELIEF_MPP / d.pcMinimap.scale; }
}

function onState(d) {
  if (d.clientVersion) {                              // the bridge was updated while this page was open: reload it
    if (!S.clientVersion) S.clientVersion = d.clientVersion;
    else if (S.clientVersion !== d.clientVersion) { location.reload(); return; }
  }
  const previousLevel = S.latest && S.latest.levelId;
  S.latest = d;
  if (S.display && d.displayRevision !== S.display.revision) api("/display").then(onDisplay).catch(() => {});
  if (d.levelId && d.map && d.map.state === "ready") { ensureManifest(d.levelId, d.map.mapRevision); ensurePois(d.levelId, d.poiRevision || d.map.mapRevision); }
  ensureFog(d);
  if (S.editGame && d.levelId !== previousLevel) updateEditBar();
  if (!d.valid || !d.pose) return;
  const now = performance.now();
  S.lastValidAt = now;
  const key = `${d.sessionId}|${d.levelId}|${d.truckKey}|${d.source}`;
  const p = d.pose;
  const prev = S.samples[S.samples.length - 1];
  if (prev && (prev.key !== key || Math.hypot(prev.e - p.eastM, prev.n - p.northM) > MAX_INTERP_JUMP_M)) S.samples = [];
  S.samples.push({ t: now, e: p.eastM, n: p.northM, h: p.headingDeg, key });
  checkArrival(d.levelId, p.eastM, p.northM);
  revealAround(d, p.eastM, p.northM);
  trackFleet(d, now, key);
  if (S.samples.length > 20) S.samples.shift();
  // trail (reset on level / truck / session change)
  if (S.trailKey !== key) { S.trail = []; S.trailM = 0; S.trailKey = key; }
  const last = S.trail[S.trail.length - 1];
  if (!last || Math.hypot(last[0] - p.eastM, last[1] - p.northM) > 2) {
    S.trailM += last ? Math.hypot(last[0] - p.eastM, last[1] - p.northM) : 0;
    S.trail.push([p.eastM, p.northM]);
    while (S.trail.length > 2 && S.trailM > TRAIL_MAX_M) {                // keep the last 1 km driven
      const [a, b] = S.trail; S.trailM -= Math.hypot(a[0] - b[0], a[1] - b[1]); S.trail.shift();
    }
  }
}

// Fog changes give the markers a new revision. The current manifest / markers stay in use until the new ones
// have arrived (no blank frame); the fog itself is a separate layer (see the fog section).
const reloading = new Set();
function refresh(store, kind, level, rev, retryMs) {
  const cur = store[level], key = kind + "|" + level;
  if (reloading.has(key) || (cur && typeof cur === "object" && cur.mapRevision === rev)) return;
  reloading.add(key);
  api(`/maps/${level}/${kind}`).then((x) => { store[level] = x; })
    .catch(() => {
      if (!store[level] || typeof store[level] !== "object") store[level] = "error";
      return new Promise((ok) => setTimeout(ok, retryMs));      // don't hammer the bridge after a failure
    })
    .finally(() => { reloading.delete(key); });
}
function ensurePois(level, rev) { refresh(S.pois, "pois", level, rev, 10000); }
function ensureManifest(level, rev) { refresh(S.manifests, "manifest", level, rev, 5000); }

// Interpolated pose at render time; never extrapolates.
function currentPose() { return interpPose(S.samples); }
function interpPose(ss) {
  if (!ss || !ss.length) return null;
  const t = performance.now() - INTERP_DELAY_MS;
  if (t >= ss[ss.length - 1].t || ss.length === 1) return ss[ss.length - 1];
  for (let i = ss.length - 1; i > 0; i--) {
    const a = ss[i - 1], b = ss[i];
    if (t >= a.t) {
      const u = (t - a.t) / Math.max(1, b.t - a.t);
      return { e: a.e + (b.e - a.e) * u, n: a.n + (b.n - a.n) * u, h: wrap360(a.h + angDiff(a.h, b.h) * u), key: b.key };
    }
  }
  return ss[0];
}

// ------------------------------------------------------------------ camera (Google-Maps-like follow + speed zoom)
// Auto: centred on the truck, zoom eased from close-in at standstill to wider at speed. Any manual pan/zoom
// freezes the view until the truck has been moving for a bit and the map hasn't been touched for a bit; then the
// camera glides back to the truck. All zoom changes are smoothed and rate-limited.
const RELIEF_MPP = 0.375;                       // PC-overlay zoom setting is relative to the relief map's scale
const ZOOM_BY_SPEED = [[0, 0.20], [10, 0.26], [20, 0.34], [35, 0.46], [50, 0.58], [65, 0.65]];   // km/h -> m/px
const MPP_MIN = 0.05, MPP_MAX = 15;
const MOVING_MPS = 0.8, RESUME_MOVING_MS = 2500, RESUME_IDLE_MS = 4000, RESUME_MS = 1100;
function autoMpp(kmh) {
  const T = ZOOM_BY_SPEED;
  if (kmh <= T[0][0]) return T[0][1];
  for (let i = 1; i < T.length; i++) if (kmh <= T[i][0]) {
    const u = (kmh - T[i - 1][0]) / (T[i][0] - T[i - 1][0]); return T[i - 1][1] + (T[i][1] - T[i - 1][1]) * u;
  }
  return T[T.length - 1][1];
}
const easeInOut = (u) => (u < 0.5 ? 2 * u * u : 1 - Math.pow(-2 * u + 2, 2) / 2);
const ZOOM_ANIM_MS = 320, TURN_ANIM_MS = 600;
function setMpp(mpp, animating) {
  const V = S.view;
  if (!animating) V.zoomAnim = null;                                // a wheel / pinch / direct set takes over
  V.mpp = Math.max(MPP_MIN, Math.min(MPP_MAX, mpp));
  if (!animating && !V.autoZoom && !OVERLAY) safeStore("tn.mpp", String(V.mpp));   // the player's own zoom is remembered
}
// button zoom and the heading-up / north-up switch glide instead of jumping
function zoomTo(mpp, now) {
  const V = S.view, to = Math.max(MPP_MIN, Math.min(MPP_MAX, mpp));
  V.zoomAnim = { t0: now == null ? performance.now() : now, from: V.mpp, to };
}
function setMode(mode, animate) {
  const V = S.view; V.mode = mode; if (!OVERLAY) safeStore("tn.mode", mode);
  const to = mode === "heading" ? 1 : 0;
  if (animate) V.turnAnim = { t0: performance.now(), from: V.blend, to }; else { V.turnAnim = null; V.blend = to; }
}
function stepAnimations(now) {
  const V = S.view, z = V.zoomAnim, t = V.turnAnim;
  if (z) {
    const u = Math.min(1, (now - z.t0) / ZOOM_ANIM_MS);
    setMpp(u >= 1 ? z.to : z.from * Math.pow(z.to / z.from, easeInOut(u)), true);
    if (u >= 1) { V.zoomAnim = null; if (!V.autoZoom && !OVERLAY) safeStore("tn.mpp", String(V.mpp)); }
  }
  if (t) {
    const u = Math.min(1, (now - t.t0) / TURN_ANIM_MS);
    V.blend = u >= 1 ? t.to : t.from + (t.to - t.from) * easeInOut(u);
    if (u >= 1) V.turnAnim = null;
  }
}
function markManual() {
  const V = S.view; V.manual = true; V.resume = null; V.lastTouch = performance.now();
}
function resumeFollow(now) {
  const V = S.view; V.manual = false; V.resume = { t0: now, e: V.ce, n: V.cn }; V.resumeZoom = true;
}
function updateCamera(pose, now) {
  const V = S.view, dt = V.lastT ? Math.min(0.1, (now - V.lastT) / 1000) : 0; V.lastT = now;
  stepAnimations(now);
  const d = S.latest, live = d && d.valid && d.pose && Number.isFinite(d.pose.speedMps) ? Math.abs(d.pose.speedMps) : 0;
  V.speed += (live - V.speed) * (1 - Math.exp(-dt / 3.0));               // slow: drives the zoom
  V.moveSpeed = (V.moveSpeed || 0) + (live - (V.moveSpeed || 0)) * (1 - Math.exp(-dt / 1.0));   // quick: "moving?"
  if (V.moveSpeed > MOVING_MPS) { if (!V.movingSince) V.movingSince = now; } else V.movingSince = 0;
  if (V.manual && pose && !OVERLAY && V.movingSince && now - V.movingSince > RESUME_MOVING_MS &&
      now - V.lastTouch > RESUME_IDLE_MS) resumeFollow(now);
  if (V.ce == null && pose) { V.ce = pose.e; V.cn = pose.n; }
  if (V.manual || !pose) return;
  if (V.resume && V.resume.e != null) {                           // glide back to the truck
    const u = Math.min(1, (now - V.resume.t0) / RESUME_MS), k = easeInOut(u);
    V.ce = V.resume.e + (pose.e - V.resume.e) * k; V.cn = V.resume.n + (pose.n - V.resume.n) * k;
    if (u >= 1) V.resume = null;
  } else { V.resume = null; V.ce = pose.e; V.cn = pose.n; }
  if (OVERLAY) return;                                            // the PC overlay keeps its own zoom setting
  if (!V.autoZoom) { V.zooming = V.resumeZoom = false; return; }      // the player's zoom stays; only the truck is followed
  // speed zoom in log space with hysteresis (no "breathing") and a rate limit (never drastic)
  const diff = Math.log(autoMpp(V.speed * 3.6) / V.mpp);
  if (V.resumeZoom && Math.abs(diff) < 0.02) V.resumeZoom = false;     // back from a manual zoom: normal pace
  if (Math.abs(diff) > 0.08 || V.resumeZoom) V.zooming = true; else if (Math.abs(diff) < 0.01) V.zooming = false;
  if (V.zooming && dt > 0) {
    const tau = V.resumeZoom ? 0.6 : 4.0, maxRate = V.resumeZoom ? 1.2 : 0.08;   // log units per second
    const step = Math.max(-maxRate * dt, Math.min(maxRate * dt, diff * (1 - Math.exp(-dt / tau))));
    setMpp(V.mpp * Math.exp(step));
  }
}

// ------------------------------------------------------------------ view math
// pixel -> screen:  screen = C + L (p - pc),  L = s * R(theta) * F,  F = diag(1, mirror ? -1 : 1)
// A mirrored affine (det > 0 with y-down pixels) would otherwise show east/west swapped.
function viewParams(m, pose) {
  const W = S.w, H = S.h, b = pose ? S.view.blend : 0;           // 1 = heading up, 0 = north up, between while turning
  const C = [W / 2, H / 2 + H * 0.14 * b];
  const A = m.publicToPixel, mirror = (A[0] * A[4] - A[1] * A[3]) > 0, fy = mirror ? -1 : 1;
  const thetaFor = (hdg) => { const v = dirPx(m, hdg); return -Math.PI / 2 - Math.atan2(fy * v[1], v[0]); };
  const thN = thetaFor(0);
  let theta = thN;
  if (b > 0) { let d = thetaFor(pose.h) - thN; d = Math.atan2(Math.sin(d), Math.cos(d)); theta = thN + d * b; }
  const pc = S.view.ce != null ? toPx(m, S.view.ce, S.view.cn) : [m.widthPx / 2, m.heightPx / 2];
  const s = m.metersPerPx / S.view.mpp, c = Math.cos(theta), sn = Math.sin(theta);
  const L = [s * c, -s * sn * fy, s * sn, s * c * fy];       // row-major 2x2
  const det = L[0] * L[3] - L[1] * L[2];
  const Li = [L[3] / det, -L[1] / det, -L[2] / det, L[0] / det];
  return { C, theta, s, pc, L, Li };
}
function pxToScreen(vp, x, y) {
  const dx = x - vp.pc[0], dy = y - vp.pc[1], L = vp.L;
  return [vp.C[0] + L[0] * dx + L[1] * dy, vp.C[1] + L[2] * dx + L[3] * dy];
}
function screenToPx(vp, X, Y) {
  const dx = X - vp.C[0], dy = Y - vp.C[1], L = vp.Li;
  return [vp.pc[0] + L[0] * dx + L[1] * dy, vp.pc[1] + L[2] * dx + L[3] * dy];
}
function screenAngle(vp, v) { // pixel-space direction -> screen angle
  const L = vp.L; return Math.atan2(L[2] * v[0] + L[3] * v[1], L[0] * v[0] + L[1] * v[1]);
}

// ------------------------------------------------------------------ tiles
const TILE_FADE_MS = 350;
S.tileShown = new Map();       // "level/z/x/y" -> the last fully shown tile (any revision)
function tileImg(level, m, z, x, y) {
  const url = `${API}/maps/${level}/tiles/${z}/${x}/${y}?rev=${m.mapRevision}`;
  let t = S.tiles.get(url);
  if (!t) {
    t = { img: new Image(), ok: false, used: 0, at: 0 };
    t.img.onload = () => { t.ok = true; t.at = performance.now(); };
    t.img.src = url;
    S.tiles.set(url, t);
    if (S.tiles.size > 300) {              // LRU-ish eviction
      const old = [...S.tiles.entries()].sort((a, b) => a[1].used - b[1].used).slice(0, 80);
      for (const [k] of old) S.tiles.delete(k);
    }
  }
  t.used = performance.now();
  return t;
}

function drawTiles(level, m, vp) {
  const T = m.tileSizePx, now = performance.now();
  const corners = [[0, 0], [S.w, 0], [0, S.h], [S.w, S.h]].map(([X, Y]) => screenToPx(vp, X, Y));
  const xs = corners.map((c) => c[0]), ys = corners.map((c) => c[1]);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  const zTarget = Math.max(m.minZoom, Math.min(m.maxZoom, m.maxZoom + Math.round(Math.log2(vp.s * S.dpr))));
  const levels = zTarget > 1 ? [Math.max(0, zTarget - 2), zTarget] : [zTarget];
  if (S.tileShown.size > 600) S.tileShown.clear();
  ctx.save();
  ctx.translate(vp.C[0], vp.C[1]); ctx.transform(vp.L[0], vp.L[2], vp.L[1], vp.L[3], 0, 0); ctx.translate(-vp.pc[0], -vp.pc[1]);
  ctx.imageSmoothingEnabled = true;
  for (const z of levels) {
    const k = 2 ** (m.maxZoom - z), span = T * k;
    const nx = Math.ceil(m.widthPx / span), ny = Math.ceil(m.heightPx / span);
    const x0 = Math.max(0, Math.floor(minX / span)), x1 = Math.min(nx - 1, Math.floor(maxX / span));
    const y0 = Math.max(0, Math.floor(minY / span)), y1 = Math.min(ny - 1, Math.floor(maxY / span));
    for (let ty = y0; ty <= y1; ty++) for (let tx = x0; tx <= x1; tx++) {
      const t = tileImg(level, m, z, tx, ty), key = `${level}/${z}/${tx}/${ty}`, prev = S.tileShown.get(key);
      // +0.5 px overlap hides seams between tiles when rotated
      const draw = (u) => ctx.drawImage(u.img, tx * span, ty * span, u.img.naturalWidth * k + 0.5 / vp.s, u.img.naturalHeight * k + 0.5 / vp.s);
      if (prev && prev !== t) draw(prev);                       // the previous revision until the new one is in
      if (!t.ok) continue;
      const a = prev && prev !== t ? Math.min(1, (now - Math.max(t.at, t.shownAt || now)) / TILE_FADE_MS) : 1;
      if (t.shownAt === undefined) t.shownAt = now;
      if (a < 1) { ctx.globalAlpha = a; draw(t); ctx.globalAlpha = 1; } else { draw(t); S.tileShown.set(key, t); }
    }
  }
  ctx.restore();
}

// ------------------------------------------------------------------ fog of war
// The bridge sends the game's fog as a small image (255 clear, 128 dim, 0 black); the phone draws it over the map,
// smoothed. Ground within REVEAL_M of the truck is cleared at once, so the truck never drives into fog while the
// game's own update is on its way; the new fog then fades in.
const REVEAL_M = 35, FOG_FADE_MS = 500, DIM_BLACK = 0.52;
S.fog = { level: null, want: null, cur: null, prev: null, blend: null, at: 0, reveals: [], loading: false };
function fogLayers(img, geo) {                        // -> {black, gray, geo} canvases at grid resolution
  const [w, h] = geo.size, mk = () => { const c = document.createElement("canvas"); c.width = w; c.height = h; return c; };
  const src = mk(), sg = src.getContext("2d"); sg.drawImage(img, 0, 0, w, h);
  const px = sg.getImageData(0, 0, w, h).data, black = mk(), gray = mk();
  const bg = black.getContext("2d"), gg = gray.getContext("2d"), bd = bg.createImageData(w, h), gd = gg.createImageData(w, h);
  for (let i = 0; i < w * h; i++) {
    const v = px[4 * i], j = 4 * i, t = Math.min(1, v / 128);          // 0 black .. 128 dim .. 255 clear
    bd.data[j + 3] = v >= 128 ? Math.round(255 * DIM_BLACK * (255 - v) / 127) : Math.round(255 * (1 - t * (1 - DIM_BLACK)));
    gd.data[j] = gd.data[j + 1] = gd.data[j + 2] = 128;
    gd.data[j + 3] = v >= 128 ? Math.round(255 * (255 - v) / 127) : 255;
  }
  bg.putImageData(bd, 0, 0); gg.putImageData(gd, 0, 0);
  return { black, gray, geo };
}
function ensureFog(d) {
  const F = S.fog, f = d && d.source === "live" && d.levelId ? d.fog : null;
  if (!f) { if (d && d.levelId !== F.level) Object.assign(F, { level: d.levelId || null, want: null, cur: null, prev: null, reveals: [] }); return; }
  if (d.levelId !== F.level) Object.assign(F, { level: d.levelId, want: null, cur: null, prev: null, reveals: [] });
  F.want = f.revision;
  if (!f.size || F.loading || (F.cur && F.cur.rev === f.revision)) return;
  F.loading = true;
  const img = new Image(), level = d.levelId;
  img.onload = () => {
    F.loading = false;
    if (F.level !== level) return;
    const layers = fogLayers(img, f); layers.rev = f.revision;
    for (const r of F.reveals) punchHole(layers, r[0], r[1]);      // keep what the truck already revealed
    // fade from what is on screen now (mid-fade: the blend so far), so a quick update never jumps or flickers
    const now = performance.now(), shown = fogShown(now);
    F.prev = shown && sameGrid(shown, layers) ? copyLayers(shown) : null; F.cur = layers; F.at = now;
  };
  img.onerror = () => { F.loading = false; };
  img.src = `${API}/maps/${level}/fog?rev=${encodeURIComponent(f.revision)}`;
}
function punchHole(layers, e, n) {
  const m = S.manifests[S.fog.level];
  if (!m || typeof m !== "object") return;
  const [px, py] = toPx(m, e, n), g = layers.geo;
  const x = (px - g.originPx[0]) / g.cellPx[0], y = (py - g.originPx[1]) / g.cellPx[1];
  const r = REVEAL_M / m.metersPerPx / g.cellPx[0];
  for (const c of [layers.black, layers.gray]) {
    const ctx2 = c.getContext("2d");
    ctx2.save(); ctx2.globalCompositeOperation = "destination-out";
    const grad = ctx2.createRadialGradient(x, y, r * 0.65, x, y, r);
    grad.addColorStop(0, "rgba(0,0,0,1)"); grad.addColorStop(1, "rgba(0,0,0,0)");
    ctx2.fillStyle = grad; ctx2.beginPath(); ctx2.arc(x, y, r, 0, Math.PI * 2); ctx2.fill(); ctx2.restore();
  }
}
function revealAround(d, e, n) {
  const F = S.fog;
  if (!d || d.source !== "live" || !F.cur || F.level !== d.levelId || !d.map || d.map.exploration !== "ready") return;
  const last = F.reveals[F.reveals.length - 1];
  if (last && Math.hypot(last[0] - e, last[1] - n) < 4) return;
  F.reveals.push([e, n]); if (F.reveals.length > 600) F.reveals.shift();
  punchHole(F.cur, e, n);
  if (F.prev) punchHole(F.prev, e, n);
}
// A cross-fade adds the two fogs weighted (1-t) and t ("lighter" sums premultiplied pixels), so a pixel that is the
// same in both never changes. Drawing the old fog over the new one instead stacks their transparency: everything
// semi-transparent darkens at each update and then lightens again, which pulses while driving.
const sameGrid = (a, b) => a.black.width === b.black.width && a.black.height === b.black.height &&
  a.geo.originPx[0] === b.geo.originPx[0] && a.geo.originPx[1] === b.geo.originPx[1] &&
  a.geo.cellPx[0] === b.geo.cellPx[0] && a.geo.cellPx[1] === b.geo.cellPx[1];
function copyLayers(l, into) {
  const out = into || { geo: l.geo };
  for (const k of ["black", "gray"]) {
    let c = out[k];
    if (!c || c.width !== l[k].width || c.height !== l[k].height) {
      c = out[k] = document.createElement("canvas"); c.width = l[k].width; c.height = l[k].height;
    }
    const g = c.getContext("2d"); g.globalCompositeOperation = "copy"; g.globalAlpha = 1; g.drawImage(l[k], 0, 0);
  }
  out.geo = l.geo;
  return out;
}
function fogShown(now) {                               // the fog as it is drawn now: current, or the blend mid-fade
  const F = S.fog;
  if (!F.cur) return null;
  const t = F.prev ? Math.min(1, (now - F.at) / FOG_FADE_MS) : 1;
  if (t >= 1) { F.prev = null; return F.cur; }
  const B = F.blend = F.blend || {};
  for (const k of ["black", "gray"]) {
    let c = B[k];
    if (!c || c.width !== F.cur[k].width || c.height !== F.cur[k].height) {
      c = B[k] = document.createElement("canvas"); c.width = F.cur[k].width; c.height = F.cur[k].height;
    }
    const g = c.getContext("2d");
    g.globalCompositeOperation = "source-over"; g.globalAlpha = 1; g.clearRect(0, 0, c.width, c.height);
    g.globalCompositeOperation = "lighter";
    g.globalAlpha = 1 - t; g.drawImage(F.prev[k], 0, 0);
    g.globalAlpha = t; g.drawImage(F.cur[k], 0, 0);
  }
  B.geo = F.cur.geo;
  return B;
}
function drawFog(level, m, vp) {
  const d = S.latest;
  if (!d || d.source !== "live" || d.levelId !== level || !d.fog) return;
  const F = S.fog, layers = F.level === level ? F.cur : null;
  ctx.save();
  ctx.translate(vp.C[0], vp.C[1]); ctx.transform(vp.L[0], vp.L[2], vp.L[1], vp.L[3], 0, 0); ctx.translate(-vp.pc[0], -vp.pc[1]);
  ctx.imageSmoothingEnabled = true;
  if (!layers || d.fog.revision === "covered") {                    // nothing known to be explored yet
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, m.widthPx, m.heightPx); ctx.restore(); return;
  }
  const l = fogShown(performance.now()) || layers;                 // mid-fade: old and new fog cross-faded
  const g = l.geo, w = g.size[0] * g.cellPx[0], h = g.size[1] * g.cellPx[1], [x, y] = g.originPx;
  ctx.globalCompositeOperation = "saturation"; ctx.drawImage(l.gray, x, y, w, h);
  ctx.globalCompositeOperation = "source-over"; ctx.drawImage(l.black, x, y, w, h);
  ctx.globalAlpha = 1; ctx.globalCompositeOperation = "source-over"; ctx.fillStyle = "#000";
  const o = 3 / vp.s;                                              // overlap both edges: no hairline seams
  ctx.beginPath(); ctx.rect(-o, -o, m.widthPx + 2 * o, m.heightPx + 2 * o); ctx.rect(x + o, y + o, w - 2 * o, h - 2 * o); ctx.fill("evenodd");   // outside the grid
  ctx.restore();
}

// ------------------------------------------------------------------ frame
function frame() {
  requestAnimationFrame(frame);
  const dpr = window.devicePixelRatio || 1, w = window.innerWidth, h = window.innerHeight;
  if (w !== S.w || h !== S.h || dpr !== S.dpr) {
    S.w = w; S.h = h; S.dpr = dpr; canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = "#262a24"; ctx.fillRect(0, 0, w, h);
  const d = S.latest, now = performance.now();
  const level = d && d.levelId;
  const m = level && S.manifests[level];
  const fresh = now - S.lastValidAt < STALE_MS;
  const pose = S.samples.length && S.samples[0].key.includes("|" + level + "|") ? currentPose() : null;
  updateHud(d, fresh, pose);
  if (!m || typeof m !== "object") {
    S.vp = S.m = null;
    $("scalebar-txt").textContent = "";
    return;
  }
  updateCamera(pose, now);
  const vp = viewParams(m, pose);
  drawTiles(level, m, vp);
  drawFog(level, m, vp);
  // trail
  if (S.showTrail && S.trail.length > 1) {
    ctx.beginPath();
    S.trail.forEach(([e, n], i) => { const [X, Y] = pxToScreen(vp, ...toPx(m, e, n)); i ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y); });
    ctx.strokeStyle = "rgba(47,155,255,0.55)"; ctx.lineWidth = 3; ctx.lineJoin = "round"; ctx.stroke();
  }
  // map markers
  const P = S.pois[level];
  if (P && typeof P === "object") {
    const labels = S.layers.labels && vp.s * (1 / m.metersPerPx) > 0.9;   // >= ~0.9 css px per metre
    for (const p of P.pois) {
      if (!S.layers[p.category]) continue;
      const [X, Y] = pxToScreen(vp, ...toPx(m, p.eastM, p.northM));
      if (X < -30 || Y < -30 || X > S.w + 30 || Y > S.h + 30) continue;
      drawMarker(X, Y, p.category, labels ? p.name : null);
    }
  }
  // other vehicles, trailers and cargo (live only, only while fresh), drawn with the game's own map models
  const fleet = buildFleet(d, m, vp, pose, fresh);
  drawFleet(fleet, "other");
  // route placed on the in-game map (read live from the game; pool points parked on the end are hidden)
  const gr = gameRouteNow(d);
  if (S.layers.gameroute && d.valid && gr.length) {
    const pts = gr.map((g) => pxToScreen(vp, ...toPx(m, g.eastM, g.northM)));
    ctx.save(); ctx.setLineDash([8, 6]); ctx.beginPath();
    if (pose) ctx.moveTo(...pxToScreen(vp, ...toPx(m, pose.e, pose.n))); else ctx.moveTo(...pts[0]);
    for (const p of pts) ctx.lineTo(...p);
    ctx.strokeStyle = "rgba(200,206,214,0.75)"; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.stroke(); ctx.restore();
    pts.forEach(([X, Y], i) => drawPin(X, Y, i + 1, "#6b7785", "#d6dbe1", 9));
  }
  // the phone's own route (private: stored on this device); always blue
  const pr = phoneRoute(level);
  if (pr.length) {
    const pts = pr.map((g) => pxToScreen(vp, ...toPx(m, g.eastM, g.northM)));
    ctx.beginPath();
    if (pose) ctx.moveTo(...pxToScreen(vp, ...toPx(m, pose.e, pose.n))); else ctx.moveTo(...pts[0]);
    for (const p of pts) ctx.lineTo(...p);
    ctx.lineJoin = "round"; ctx.lineCap = "round";
    ctx.strokeStyle = "#194364"; ctx.lineWidth = 6; ctx.stroke();
    ctx.strokeStyle = "#65cfff"; ctx.lineWidth = 3; ctx.stroke();
    for (let i = pts.length - 1; i >= 0; i--) drawPin(...pts[i], i + 1, "#1aa6d9", "#bff0ff", 12);
  }
  drawPinsAndPings(level, m, vp);
  // the player's truck with its trailer and cargo, on top
  drawFleet(fleet, "self");
  // compass needle: angle of north on screen
  const na = screenAngle(vp, dirPx(m, 0)) + Math.PI / 2;
  $("compass-n").style.transform = `rotate(${na}rad)`;
  S.vp = vp; S.m = m;
  updateScaleBar(m, vp);
}

function updateScaleBar(m, vp) {
  const mPerCss = m.metersPerPx / vp.s, target = 110 * mPerCss;
  const steps = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000];
  const len = steps.reduce((a, b) => (b <= target ? b : a), steps[0]);
  $("scalebar-bar").style.width = Math.round(len / mPerCss) + "px";
  $("scalebar-txt").textContent = len >= 1000 ? len / 1000 + " km" : len + " m";
}

function drawTruck(X, Y, ang, fresh) {
  ctx.save(); ctx.translate(X, Y); ctx.scale(UI, UI); ctx.rotate(ang);
  ctx.beginPath(); ctx.moveTo(16, 0); ctx.lineTo(-11, 11); ctx.lineTo(-5, 0); ctx.lineTo(-11, -11); ctx.closePath();
  ctx.fillStyle = fresh ? "#2f9bff" : "#8a96a3"; ctx.strokeStyle = "#fff"; ctx.lineWidth = 2.5; ctx.fill(); ctx.stroke();
  ctx.restore();
}
function drawMarker(X, Y, cat, label) {
  ctx.save(); ctx.translate(X, Y); ctx.scale(UI, UI);
  paintMarker(ctx, cat);
  ctx.textBaseline = "middle";
  if (label) {
    ctx.font = "600 14px 'Barlow Condensed', system-ui"; ctx.textAlign = "left"; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(17,22,28,0.85)";
    ctx.strokeText(label, 15, 0.5); ctx.fillStyle = "#fff"; ctx.fillText(label, 15, 0.5);
  }
  ctx.restore();
}
function drawPin(X, Y, n, fill, stroke, r) {
  ctx.save(); ctx.translate(X, Y); ctx.scale(UI, UI);
  ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2);
  ctx.fillStyle = fill; ctx.fill(); ctx.lineWidth = 2.5; ctx.strokeStyle = stroke; ctx.stroke();
  ctx.fillStyle = "#fff"; ctx.font = `bold ${r >= 11 ? 12 : 10}px 'Barlow Condensed', system-ui`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillText(String(n), 0, 0.5);
  ctx.restore();
}

// ------------------------------------------------------------------ phone route (private, stored on this device)
// Works like the in-game route: a chain from the truck; only the NEXT point is "in the world", so only it is
// removed when the truck passes over it. It must first be armed (truck outside the radius at least once), so a
// point added right next to the truck doesn't vanish immediately.
const ARRIVE_M = 15;
S.route = { level: null, scope: null, pts: [] };
S.routeArmed = false;
function routeKey(level, scope) { return `tn.route.${scope}.${level}`; }
function loadRoute(level, scope) {      // stored as {pts}; a bare array is the older format
  try {
    const raw = JSON.parse(localStorage.getItem(routeKey(level, scope)) || "[]");
    const a = Array.isArray(raw) ? raw : (raw && Array.isArray(raw.pts) ? raw.pts : []);
    return a.filter((p) => p && Number.isFinite(p.eastM) && Number.isFinite(p.northM))
      .slice(0, 200).map((p) => ({ eastM: p.eastM, northM: p.northM }));
  } catch (_) { return []; }
}
function phoneRoute(level) {
  if (!level) return [];
  if (S.route.level !== level || S.route.scope !== S.wpScope) {
    S.route = { level, scope: S.wpScope, pts: loadRoute(level, S.wpScope) };
    S.routeArmed = false;
  }
  return S.route.pts;
}
function saveRoute() {
  if (S.route.level) safeStore(routeKey(S.route.level, S.route.scope), JSON.stringify({ pts: S.route.pts }));
}
function checkArrival(level, e, n) {
  const pts = phoneRoute(level); if (!pts.length) return;
  const dd = Math.hypot(pts[0].eastM - e, pts[0].northM - n);
  if (!S.routeArmed) { if (dd > ARRIVE_M) S.routeArmed = true; return; }
  if (dd <= ARRIVE_M) {
    pts.shift(); saveRoute(); S.routeArmed = false;
    if (navigator.vibrate) navigator.vibrate([40, 60, 40]);
    if (S.editGame) updateEditBar();
  }
}
function drawPlayer(X, Y, ang, label) {
  ctx.save(); ctx.translate(X, Y); ctx.scale(UI, UI);
  ctx.save(); ctx.rotate(ang);
  ctx.beginPath(); ctx.moveTo(14, 0); ctx.lineTo(-9, 9); ctx.lineTo(-4, 0); ctx.lineTo(-9, -9); ctx.closePath();
  ctx.fillStyle = "#ff8a1f"; ctx.strokeStyle = "#fff"; ctx.lineWidth = 2.5; ctx.fill(); ctx.stroke();
  ctx.restore();
  if (label) {
    ctx.font = "700 14px 'Barlow Condensed', system-ui"; ctx.textAlign = "center"; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(17,22,28,0.85)";
    ctx.strokeText(label, 0, -16); ctx.fillStyle = "#ffb36b"; ctx.fillText(label, 0, -16);
  }
  ctx.restore();
}
function drawParked(X, Y) {
  ctx.beginPath(); ctx.rect(X - 4 * UI, Y - 4 * UI, 8 * UI, 8 * UI);
  ctx.fillStyle = "rgba(230,236,242,0.85)"; ctx.strokeStyle = "rgba(17,22,28,0.9)"; ctx.lineWidth = 1.5; ctx.fill(); ctx.stroke();
}
// ------------------------------------------------------------------ vehicle drawings (the game's own map models)
// Trucks, trailers and cargo are drawn like on the in-game map: the game's low-poly "landmark" model of that exact
// vehicle, seen from above (bridge /api/v1/models/<class>, built from the player's own install). Until a drawing
// is known (or when the game doesn't say which vehicle it is) the old arrow / square is drawn instead.
const MODEL_REV = 3;            // bump when the bridge's drawings change (they are cached for an hour)
const JACKKNIFE_DEG = 160;       // live: a towed trailer reached 136 deg to its truck in a very tight turn
const MIN_TRUCK_PX = 30, VEH_REF_M = 7, PARKED_MAX_K = 3, PARKED_MIN_PX = 9, HITCH_M = 2.5;
function segDist(p, a, b) {            // metres from point p to segment a-b (east/north pairs)
  const dx = b[0] - a[0], dy = b[1] - a[1], L = dx * dx + dy * dy;
  const u = L ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L)) : 0;
  return Math.hypot(p[0] - a[0] - u * dx, p[1] - a[1] - u * dy);
}
const OUTLINE = { self: "#f4f8ff", player: "#ff8a1f", parked: "rgba(17,22,28,0.85)" };
S.models = new Map();          // class -> {state, m, sprites}
S.fleetSamples = new Map();    // "v:<id>" | "c:<id>" -> [{t, e, n, h}] (interpolated like the player's truck)
function vmodel(name) {
  if (!name || typeof name !== "string" || !/^[a-z0-9_]{1,80}$/.test(name)) return null;
  let e = S.models.get(name);
  if (!e) {
    e = { state: "loading", m: null, sprites: new Map() };
    S.models.set(name, e);
    api(`/models/${name}?v=${MODEL_REV}`).then((m) => {
      if (m && Array.isArray(m.tris) && Array.isArray(m.bounds) && m.tris.length) { e.m = m; e.state = "ok"; } else e.state = "none";
    }).catch((err) => { e.state = "none"; if (err.status !== 404) setTimeout(() => S.models.delete(name), 15000); });
  }
  return e.state === "ok" ? e : null;
}
const modelLen = (e) => (e ? e.m.bounds[1] - e.m.bounds[0] : 0);
const validOrigin = (o) => (Array.isArray(o) && o.length === 2 && o.every((v) => Number.isFinite(v) && Math.abs(v) < 30) ? o : [0, 0]);
function trackFleet(d, now, key) {
  const seen = new Set();
  const push = (k, e, n, h) => {
    seen.add(k);
    let ss = S.fleetSamples.get(k);
    const last = ss && ss[ss.length - 1];
    if (!ss || ss.key !== key || (last && Math.hypot(last.e - e, last.n - n) > MAX_INTERP_JUMP_M)) { ss = []; ss.key = key; S.fleetSamples.set(k, ss); }
    ss.push({ t: now, e, n, h }); if (ss.length > 8) ss.shift();
  };
  for (const v of Array.isArray(d.vehicles) ? d.vehicles : []) push("v:" + v.id, v.eastM, v.northM, v.headingDeg);
  for (const c of Array.isArray(d.cargo) ? d.cargo : []) push("c:" + c.id, c.eastM, c.northM, c.headingDeg);
  for (const k of [...S.fleetSamples.keys()]) if (!seen.has(k)) S.fleetSamples.delete(k);
}
function screenDir(vp, m, hdg) {
  const v = dirPx(m, hdg), L = vp.L, x = L[0] * v[0] + L[1] * v[1], y = L[2] * v[0] + L[3] * v[1], n = Math.hypot(x, y) || 1;
  return [x / n, y / n];
}
// Sprite: the model's forward axis along +X, its left side towards -Y; ppm device px per metre (power of two).
function modelSprite(e, ppm, style, part) {
  const key = ppm + style + (part || "");
  let sp = e.sprites.get(key);
  if (sp) return sp;
  const m = e.m, [x0, x1, y0, y1] = m.bounds, pad = 3;
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.ceil((x1 - x0) * ppm) + 2 * pad); c.height = Math.max(1, Math.ceil((y1 - y0) * ppm) + 2 * pad);
  const g = c.getContext("2d");
  const px = (x) => pad + (x / 100 - x0) * ppm, py = (y) => pad + (y1 - y / 100) * ppm;
  const path = (t) => { g.beginPath(); g.moveTo(px(t[1]), py(t[2])); g.lineTo(px(t[3]), py(t[4])); g.lineTo(px(t[5]), py(t[6])); g.closePath(); };
  g.lineJoin = "round";
  // part: "body" / "front" split a trailer at its swivel point (pivot) so its drawbar can turn towards the truck
  const cut = Array.isArray(m.pivot) ? m.pivot[0] * 100 : null;
  const tris = !part || cut === null ? m.tris
    : m.tris.filter((t) => ((t[1] + t[3] + t[5]) / 3 > cut) === (part === "front"));
  g.strokeStyle = OUTLINE[style] || OUTLINE.parked; g.lineWidth = style === "parked" ? 2 : 3.5;
  for (const t of tris) { path(t); g.stroke(); }                   // outline: the silhouette, stroked wide underneath
  g.lineWidth = 0.8;
  for (const t of tris) { path(t); g.fillStyle = g.strokeStyle = m.colors[t[0]] || "#888"; g.fill(); g.stroke(); }
  sp = { c, ox: pad - x0 * ppm, oy: pad + y1 * ppm };
  if (e.sprites.size > 12) e.sprites.clear();
  e.sprites.set(key, sp);
  return sp;
}
// Draw model e at screen (X, Y), heading hdg, enlarged k times. o = [forward, left] metres from the reported
// position to the drawing's origin (the game reports some trucks at their cab body, not the chassis).
function drawModel(e, X, Y, hdg, m, vp, k, style, alpha, o, bend) {
  const cssPerM = (vp.s / m.metersPerPx) * k;
  const ppm = Math.min(64, Math.max(2, 2 ** Math.ceil(Math.log2(cssPerM * S.dpr))));
  const bent = bend && Array.isArray(e.m.pivot);
  const sp = modelSprite(e, ppm, style, bent ? "body" : null);
  const f = screenDir(vp, m, hdg), r = screenDir(vp, m, hdg + 90), sc = (cssPerM * S.dpr) / ppm, D = S.dpr;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.setTransform(f[0] * sc, f[1] * sc, r[0] * sc, r[1] * sc, X * D, Y * D);
  ctx.imageSmoothingEnabled = true;
  const [of, ol] = validOrigin(o);
  ctx.drawImage(sp.c, -sp.ox + of * ppm, -sp.oy - ol * ppm);   // sprite: +X forward, -Y left
  if (bent) {                                 // drawbar / front axle swung (and stretched) to meet the truck's hitch
    const fp = modelSprite(e, ppm, style, "front"), [px, pl] = e.m.pivot;
    ctx.translate((of + px) * ppm, -(ol + pl) * ppm);
    ctx.rotate(-rad(bend.angle));
    ctx.scale(bend.scale, 1);
    ctx.drawImage(fp.c, -fp.ox - px * ppm, -fp.oy + pl * ppm);
  }
  ctx.restore();
}
// Everything to draw this frame. Trailers next to a truck and cargo on a vehicle join that vehicle's group, and a
// group is enlarged around its truck so it stays readable when zoomed out (as the in-game map enlarges its models).
function buildFleet(d, m, vp, pose, fresh) {
  const items = [], byId = new Map();
  const cssPerM = vp.s / m.metersPerPx;
  const k = Math.max(1, MIN_TRUCK_PX * UI / (VEH_REF_M * cssPerM));
  const live = d && d.valid && fresh;
  const at = (e, n) => pxToScreen(vp, ...toPx(m, e, n));
  if (pose) {
    const e = vmodel(d.truckModel), [X, Y] = at(pose.e, pose.n);
    const it = { id: "self", X, Y, h: pose.h, e, kind: "truck", style: "self", alpha: fresh ? 1 : 0.55, o: validOrigin(d.truckOrigin) };
    items.push(it); byId.set("self", it);
  }
  if (live && Array.isArray(d.vehicles)) {
    for (const v of d.vehicles) {
      const p = interpPose(S.fleetSamples.get("v:" + v.id)) || { e: v.eastM, n: v.northM, h: v.headingDeg };
      const e = vmodel(v.model), [X, Y] = at(p.e, p.n);
      const it = { id: v.id, X, Y, h: p.h, e, o: validOrigin(v.origin), kind: e ? e.m.kind : (v.kind === "player" ? "truck" : null),
                   style: v.kind === "player" ? "player" : "parked", name: v.name, alpha: 1 };
      items.push(it); byId.set(v.id, it);
    }
  }
  // a trailer whose front (drawbar / kingpin) is at the rear half of a truck, not jack-knifed, belongs to it
  const trucks = items.filter((i) => i.kind === "truck" && i.e);
  const along = (p, e, x) => [p.e + Math.sin(rad(p.h)) * x, p.n + Math.cos(rad(p.h)) * x];  // point x m ahead
  for (const t of items) {
    if (t.kind !== "trailer" || !t.e) continue;
    const b = interpPose(S.fleetSamples.get("v:" + t.id));
    if (!b) continue;
    const front = along(b, t.e, t.e.m.bounds[1] + t.o[0]);
    let best = null, bd = Infinity;
    for (const tr of trucks) {
      const a = tr.id === "self" ? pose : interpPose(S.fleetSamples.get("v:" + tr.id));
      if (!a || Math.abs(angDiff(a.h, b.h)) > JACKKNIFE_DEG) continue;
      const [x0, x1] = tr.e.m.bounds, rear = along(a, tr.e, x0 + tr.o[0]), mid = along(a, tr.e, (x0 + x1) / 2 + tr.o[0]);
      let dist = segDist(front, rear, mid);
      const bend = drawbarBend(t, b, tr, a);            // a swivelling drawbar reaches the truck even in tight turns
      if (bend && bend.scale > 0.6 && bend.scale < 1.6 && Math.abs(bend.angle) < 75) dist = Math.min(dist, HITCH_M);
      if (dist <= HITCH_M && dist < bd) { best = tr; bd = dist; }
    }
    if (best) {
      t.anchor = best; t.style = best.style; t.alpha = best.alpha;
      t.bend = drawbarBend(t, b, best, best.id === "self" ? pose : interpPose(S.fleetSamples.get("v:" + best.id)));
    }
  }
  if (live && Array.isArray(d.cargo)) {
    for (const c of d.cargo) {
      const on = byId.get(c.on), e = vmodel(c.model);
      if (!on || !e) continue;
      const p = interpPose(S.fleetSamples.get("c:" + c.id)) || { e: c.eastM, n: c.northM, h: c.headingDeg };
      const [X, Y] = at(p.e, p.n);
      items.push({ id: "cargo:" + c.id, X, Y, h: p.h, e, kind: "cargo", style: on.style, alpha: on.alpha, anchor: on.anchor || on });
    }
  }
  for (const it of items) {
    it.k = it.style === "parked" ? Math.min(k, PARKED_MAX_K) : k;
    const A = it.anchor;
    if (A) { it.X = A.X + (it.X - A.X) * it.k; it.Y = A.Y + (it.Y - A.Y) * it.k; }
    it.group = it.style === "self" ? "self" : "other";
    it.visible = it.style === "self" || S.layers[it.style === "player" ? "players" : "vehicles"];
  }
  const rank = { parked: 0, player: 1, self: 2 }, kr = { trailer: 0, truck: 1, cargo: 2 };
  items.sort((a, b) => rank[a.style] - rank[b.style] || (kr[a.kind] ?? 1) - (kr[b.kind] ?? 1));
  return { items, m, vp, cssPerM };
}
// Angle (deg, + = towards the trailer's left) and stretch that make a hitched trailer's drawbar end at the truck's
// hitch, or null when the trailer has no swivelling front (semitrailers) or the geometry is implausible.
function drawbarBend(t, b, tr, a) {
  if (!a || !Array.isArray(t.e.m.pivot)) return null;
  const at = (p, h, f, l) => [p.e + f * Math.sin(rad(h)) - l * Math.cos(rad(h)), p.n + f * Math.cos(rad(h)) + l * Math.sin(rad(h))];
  const hit = Array.isArray(tr.e.m.hitch) ? tr.e.m.hitch : [tr.e.m.bounds[0], 0];
  const H = at(a, a.h, hit[0] + tr.o[0], hit[1] + tr.o[1]);
  const P = at(b, b.h, t.e.m.pivot[0] + t.o[0], t.e.m.pivot[1] + t.o[1]);
  const L = Math.hypot(H[0] - P[0], H[1] - P[1]), drawn = t.e.m.bounds[1] - t.e.m.pivot[0];
  if (!(L > 0.2 && L < 12 && drawn > 0.2)) return null;
  const bearing = Math.atan2(H[0] - P[0], H[1] - P[1]) * 180 / Math.PI;
  const angle = Math.max(-75, Math.min(75, angDiff(bearing, b.h)));
  return { angle, scale: Math.max(0.6, Math.min(1.6, L / drawn)) };
}
function drawFleet(fleet, group) {
  const { items, m, vp, cssPerM } = fleet;
  for (const it of items) {
    if (it.group !== group || !it.visible) continue;
    const r = it.e ? (Math.max(...it.e.m.bounds.map(Math.abs)) + Math.hypot(...(it.o || [0, 0]))) * cssPerM * it.k + 20 : 30;
    if (it.X < -r || it.Y < -r || it.X > S.w + r || it.Y > S.h + r) continue;
    const ang = screenAngle(vp, dirPx(m, it.h));
    if (it.e && !(it.style === "parked" && modelLen(it.e) * cssPerM * it.k < PARKED_MIN_PX)) {
      drawModel(it.e, it.X, it.Y, it.h, m, vp, it.k, it.style, it.alpha, it.o, it.bend);
    } else if (it.kind !== "cargo") {
      if (it.style === "self") drawTruck(it.X, it.Y, ang, it.alpha === 1);
      else if (it.style === "player") drawPlayer(it.X, it.Y, ang, null);
      else drawParked(it.X, it.Y);
    }
    if (it.style === "player" && it.kind === "truck") drawLabel(it.X, it.Y - (it.e ? Math.min(60, (modelLen(it.e) / 2) * cssPerM * it.k) + 8 : 16), it.name || "Player");
  }
}
function drawLabel(X, Y, label) {
  ctx.save();
  ctx.font = `700 ${14 * UI}px 'Barlow Condensed', system-ui`; ctx.textAlign = "center"; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(17,22,28,0.85)";
  ctx.strokeText(label, X, Y); ctx.fillStyle = "#ffb36b"; ctx.fillText(label, X, Y);
  ctx.restore();
}
// ------------------------------------------------------------------ HUD
const STATUS_TEXT = { game_not_running: "Game not running", connecting: "Connecting to game", loading: "Loading",
  garage: "In garage / menu", paused: "Paused", unsupported_build: "Unsupported game build",
  telemetry_unavailable: "Telemetry unavailable", error: "Telemetry error" };
function levelName(id) { return id ? id.replace(/^level_/, "").toUpperCase() : ""; }

function updateHud(d, fresh, pose) {
  const st = $("status"), txt = $("status-text");
  let cls = "down", label;
  if (!S.wsOpen) label = "PC disconnected";
  else if (!d) label = "Waiting for bridge";
  else if (d.valid && fresh) {
    if (d.source === "live") { cls = "live"; label = "LIVE"; } else { cls = "demo"; label = d.source.toUpperCase() + " (not live)"; }
  } else if (performance.now() - S.lastValidAt < LOST_MS && S.lastValidAt) { cls = "stale"; label = "STALE"; }
  else label = STATUS_TEXT[d.status] || d.status;
  if (d && d.map && d.map.state === "building") label += ` · building map ${Math.round((d.map.progress || 0) * 100)}%`;
  if (d && d.map && d.map.state === "unavailable") label += " · no map for this level";
  if (d?.map?.exploration === "waiting") label += " · waiting for exploration";
  if (st.className !== cls) st.className = cls;
  if (txt.textContent !== label) txt.textContent = label;
  $("waiting").classList.toggle("hidden", !S.wsOpen || !d || d.status !== "game_not_running");
  $("mapname").textContent = (d && d.levelName) || levelName(d && d.levelId) || "TrailNav";
  const p = d && d.valid && d.pose;
  $("speed").textContent = p && p.speedMps != null && fresh ? Math.round(p.speedMps * 3.6) : "–";
  $("heading").textContent = pose ? `${Math.round(pose.h)}° ${cardinal(pose.h)}` : "–";
  const pr = d && d.valid ? phoneRoute(d.levelId) : [];
  let g = null, gLabel = "";
  if (pr.length && pose) {
    const dE = pr[0].eastM - pose.e, dN = pr[0].northM - pose.n;
    g = { distanceM: Math.hypot(dE, dN), bearingDeg: wrap360(Math.atan2(dE, dN) * 180 / Math.PI) };
    gLabel = `Waypoint 1 of ${pr.length}`;
  }
  if (!g && d && d.guidance && S.layers.gameroute) {
    g = d.guidance;
    const n = gameRouteNow(d).length;
    gLabel = n ? `In-game waypoint 1 of ${n}` : "In-game waypoint";
  }
  $("guidance").classList.toggle("hidden", !g || !fresh);
  if (g) {
    $("g-dist").textContent = g.distanceM >= 1000 ? (g.distanceM / 1000).toFixed(2) + " km" : Math.round(g.distanceM) + " m";
    $("g-brg").textContent = `${Math.round(g.bearingDeg)}° ${cardinal(g.bearingDeg)}`;
    $("g-label").textContent = gLabel;
    const rel = pose ? angDiff(pose.h, g.bearingDeg) : 0;
    $("g-arrow").style.transform = `rotate(${rel}deg)`;
  }
  $("btn-center").classList.toggle("following", !S.view.manual);   // always there; dimmed while the view already follows the truck
  $("modelabel").textContent = S.view.mode === "heading" ? "Heading up" : "North up";
}
const cardinal = (h) => ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(wrap360(h) / 45) % 8];

// ------------------------------------------------------------------ input
const pointers = new Map();
let gesture = null, longPress = null;
canvas.addEventListener("pointerdown", (ev) => {
  canvas.setPointerCapture(ev.pointerId);
  pointers.set(ev.pointerId, [ev.clientX, ev.clientY]);
  if (pointers.size === 1) {
    gesture = { start: [ev.clientX, ev.clientY], moved: false };
    clearTimeout(longPress);
    gesture.t = performance.now();
    if (!S.editGame && !OVERLAY) {
      const g = gesture, at = [ev.clientX, ev.clientY];
      longPress = setTimeout(() => { if (gesture === g && !g.moved && pointers.size === 1) { g.long = true; openPinMenu(...at); } }, LONG_PRESS_MS);
    }
  } else { clearTimeout(longPress); gesture = { pinch: dist2(), mpp0: S.view.mpp, moved: true }; }
});
canvas.addEventListener("pointermove", (ev) => {
  if (!pointers.has(ev.pointerId) || !S.vp) return;
  const prev = pointers.get(ev.pointerId); pointers.set(ev.pointerId, [ev.clientX, ev.clientY]);
  if (gesture && gesture.pinch) { markManual(); setMpp(gesture.mpp0 * gesture.pinch / dist2()); return; }
  if (!gesture) return;
  if (Math.hypot(ev.clientX - gesture.start[0], ev.clientY - gesture.start[1]) > 8) gesture.moved = true;
  if (gesture.moved) {
    clearTimeout(longPress);
    const a = fromPx(S.m, ...screenToPx(S.vp, prev[0], prev[1])), b = fromPx(S.m, ...screenToPx(S.vp, ev.clientX, ev.clientY));
    markManual();
    if (S.view.ce == null) [S.view.ce, S.view.cn] = fromPx(S.m, ...S.vp.pc);
    S.view.ce -= b[0] - a[0]; S.view.cn -= b[1] - a[1];
  }
});
const endPtr = (ev) => {
  if (ev.type === "pointerup" && S.editGame && gesture && !gesture.moved && !gesture.pinch && pointers.size === 1 &&
      performance.now() - gesture.t < 450) editTap(ev.clientX, ev.clientY);
  pointers.delete(ev.pointerId); clearTimeout(longPress); if (!pointers.size) gesture = null;
};
canvas.addEventListener("pointerup", endPtr); canvas.addEventListener("pointercancel", endPtr);
canvas.addEventListener("contextmenu", (ev) => { ev.preventDefault(); });
canvas.addEventListener("wheel", (ev) => { ev.preventDefault(); markManual(); setMpp(S.view.mpp * Math.pow(1.0015, ev.deltaY)); }, { passive: false });
function dist2() { const [a, b] = [...pointers.values()]; return Math.hypot(a[0] - b[0], a[1] - b[1]) || 1; }

// With auto zoom off the buttons just set the zoom (the map keeps following); the choice is remembered.
function zoomBy(f) {
  if (S.view.autoZoom) markManual();
  const V = S.view;
  zoomTo((V.zoomAnim ? V.zoomAnim.to : V.mpp) * f);                // repeated presses add up
}
$("btn-zoom-in").onclick = () => zoomBy(1 / 1.5);
$("btn-zoom-out").onclick = () => zoomBy(1.5);
function setAutoZoom(on) {
  S.view.autoZoom = on; safeStore("tn.autozoom", on ? "1" : "0"); if (!on) setMpp(S.view.mpp);
  $("btn-autozoom").setAttribute("aria-checked", String(on));
}
$("btn-autozoom").onclick = () => setAutoZoom(!S.view.autoZoom);
$("btn-autozoom").setAttribute("aria-checked", String(S.view.autoZoom));
if (!S.view.autoZoom) { const z = Number(stored("tn.mpp", "")); if (z > 0) setMpp(z); }
$("trail-toggle").onclick = () => {
  S.showTrail = !S.showTrail; safeStore("tn.trail", S.showTrail ? "1" : "0");
  $("trail-toggle").setAttribute("aria-checked", String(S.showTrail));
};
$("trail-toggle").setAttribute("aria-checked", String(S.showTrail));
$("btn-center").onclick = () => resumeFollow(performance.now());
$("btn-compass").onclick = () => setMode(S.view.mode === "heading" ? "north" : "heading", true);
$("btn-wp").onclick = () => setEdit(!S.editGame);
$("btn-phone").onclick = showPairing;


// ------------------------------------------------------------------ waypoint mode (edits the phone's own route)
// Tap = add a waypoint at the end of the chain; tap a waypoint = remove it (the chain closes the gap).
// Private: stored only on this device. Public (shared with other players) comes later.
// Fetch copies the in-game route onto the phone (one way; the phone never writes to the game).
function editTap(X, Y) {
  const d = S.latest; if (!S.vp || !S.m || !d || !d.levelId) return;
  const pts = phoneRoute(d.levelId);
  let hit = -1, best = 26;
  pts.forEach((p, i) => { const [px, py] = pxToScreen(S.vp, ...toPx(S.m, p.eastM, p.northM)); const dd = Math.hypot(px - X, py - Y); if (dd < best) { best = dd; hit = i; } });
  if (hit >= 0) {
    pts.splice(hit, 1);
    if (hit === 0) S.routeArmed = false;
  } else {
    if (pts.length >= 200) { editMsg("That's the maximum of 200 waypoints.", true); return; }
    const [e, n] = fromPx(S.m, ...screenToPx(S.vp, X, Y));
    pts.push({ eastM: e, northM: n });
    if (pts.length === 1) S.routeArmed = false;
  }
  saveRoute();
  if (navigator.vibrate) navigator.vibrate(20);
  updateEditBar();
}
// ------------------------------------------------------------------ pins and pings
// Press and hold the map: "Pin location" stays (per map, on this device) until unpinned the same way; "Ping
// location" flashes for 30 s.
const LONG_PRESS_MS = 550, PING_MS = 30000, PIN_HIT_PX = 30, MAX_PINS = 100;
S.pins = { level: null, list: [] };
S.pings = [];                                          // {level, eastM, northM, until}
function pinsFor(level) {
  if (S.pins.level !== level) {
    let list = [];
    try { list = JSON.parse(localStorage.getItem(`tn.pins.${level}`) || "[]"); } catch (_) {}
    S.pins = { level, list: Array.isArray(list) ? list.filter((p) => Number.isFinite(p.eastM) && Number.isFinite(p.northM)) : [] };
  }
  return S.pins.list;
}
const savePins = () => safeStore(`tn.pins.${S.pins.level}`, JSON.stringify(S.pins.list));
function pinAt(level, X, Y) {
  return pinsFor(level).findIndex((p) => {
    const [px, py] = pxToScreen(S.vp, ...toPx(S.m, p.eastM, p.northM));
    return Math.hypot(px - X, py - 14 * UI - Y) < PIN_HIT_PX * UI || Math.hypot(px - X, py - Y) < PIN_HIT_PX * UI;
  });
}
function openPinMenu(X, Y) {
  const d = S.latest; if (!S.vp || !S.m || !d || !d.levelId) return;
  const hit = pinAt(d.levelId, X, Y), [e, n] = fromPx(S.m, ...screenToPx(S.vp, X, Y));
  S.pinMenu = { level: d.levelId, hit, e, n };
  $("pin-title").textContent = hit >= 0 ? "Pinned location" : "Mark location";
  $("pin-add").classList.toggle("hidden", hit >= 0); $("pin-remove").classList.toggle("hidden", hit < 0);
  $("pinsheet").showModal ? $("pinsheet").showModal() : $("pinsheet").classList.remove("hidden");
  if (navigator.vibrate) navigator.vibrate(30);
}
function closePinMenu() { if ($("pinsheet").close) $("pinsheet").close(); S.pinMenu = null; }
function addPin() {
  const m = S.pinMenu; if (!m) return;
  const list = pinsFor(m.level);
  if (list.length >= MAX_PINS) list.shift();
  list.push({ eastM: m.e, northM: m.n }); savePins(); closePinMenu();
}
function removePin() {
  const m = S.pinMenu; if (!m || m.hit < 0) return;
  pinsFor(m.level).splice(m.hit, 1); savePins(); closePinMenu();
}
function addPing(level, e, n, now) {
  S.pings = S.pings.filter((p) => p.until > now);
  S.pings.push({ level, eastM: e, northM: n, until: now + PING_MS });
}
function pingHere() { const m = S.pinMenu; if (!m) return; addPing(m.level, m.e, m.n, performance.now()); closePinMenu(); }
$("pin-add").onclick = addPin; $("pin-remove").onclick = removePin; $("pin-ping").onclick = pingHere; $("pin-cancel").onclick = closePinMenu;
function drawPinsAndPings(level, m, vp) {
  for (const p of pinsFor(level)) {
    const [X, Y] = pxToScreen(vp, ...toPx(m, p.eastM, p.northM));
    ctx.save(); ctx.translate(X, Y); ctx.scale(UI, UI);
    ctx.beginPath(); ctx.moveTo(0, 0); ctx.bezierCurveTo(-4, -8, -11, -11, -11, -17); ctx.arc(0, -17, 11, Math.PI, 0); ctx.bezierCurveTo(11, -11, 4, -8, 0, 0); ctx.closePath();
    ctx.fillStyle = "#e0492f"; ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.fill(); ctx.stroke();
    ctx.beginPath(); ctx.arc(0, -17, 4, 0, Math.PI * 2); ctx.fillStyle = "#fff"; ctx.fill();
    ctx.restore();
  }
  const now = performance.now();
  S.pings = S.pings.filter((p) => p.until > now);
  for (const p of S.pings) {
    if (p.level !== level) continue;
    const [X, Y] = pxToScreen(vp, ...toPx(m, p.eastM, p.northM)), left = p.until - now, fade = Math.min(1, left / 4000);
    ctx.save(); ctx.translate(X, Y); ctx.scale(UI, UI); ctx.globalAlpha = fade;
    for (let i = 0; i < 3; i++) {
      const u = ((now / 1200) + i / 3) % 1;
      ctx.beginPath(); ctx.arc(0, 0, 8 + u * 30, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(255,214,64,${(1 - u).toFixed(3)})`; ctx.lineWidth = 3; ctx.stroke();
    }
    ctx.beginPath(); ctx.arc(0, 0, 7, 0, Math.PI * 2); ctx.fillStyle = "#ffd640"; ctx.strokeStyle = "#1b1f16"; ctx.lineWidth = 2; ctx.fill(); ctx.stroke();
    ctx.font = "700 14px 'Barlow Condensed', system-ui"; ctx.textAlign = "center"; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(17,22,28,0.85)";
    const secs = `${Math.ceil(left / 1000)} s`; ctx.strokeText(secs, 0, 24); ctx.fillStyle = "#ffe28a"; ctx.fillText(secs, 0, 24);
    ctx.restore();
  }
}
function gameRouteNow(d) {          // the in-game chain without pool points parked on its last point
  const r = (d && d.valid && Array.isArray(d.gameRoute)) ? d.gameRoute.slice() : [];
  while (r.length > 1 && Math.hypot(r[r.length - 1].eastM - r[r.length - 2].eastM, r[r.length - 1].northM - r[r.length - 2].northM) < 0.5) r.pop();
  return r;
}
// One way only: the in-game route replaces the phone's waypoints. Nothing is ever written to the game.
function fetchRoute() {
  const d = S.latest; if (!d || !d.levelId) return;
  if (!d.valid) { editMsg("The in-game route can only be read while you're driving.", true); return; }
  if (!Array.isArray(d.gameRoute)) {
    editMsg("No in-game route found yet. Add a point on the in-game map, wait a few seconds and try again.", true); return;
  }
  const gr = gameRouteNow(d);
  if (!gr.length) { editMsg("There's no route on the in-game map to fetch.", true); return; }
  if (!confirm("Overwrite route?")) return;
  S.route.pts = gr.map((p) => ({ eastM: p.eastM, northM: p.northM }));
  S.routeArmed = false; saveRoute(); updateEditBar();
  editMsg(`Fetched ${gr.length} waypoint${gr.length === 1 ? "" : "s"} from the game.`);
  if (navigator.vibrate) navigator.vibrate(20);
}
function clearRoute() {
  const d = S.latest; if (!d || !d.levelId) return;
  const pts = phoneRoute(d.levelId);
  if (!pts.length) return;
  if (!confirm("Remove all waypoints on this device for this map?")) return;
  S.route.pts = []; S.routeArmed = false; saveRoute(); updateEditBar();
}
let editMsgTimer = 0;
function editMsg(t, sticky) {
  $("edit-text").textContent = t; $("editbar").classList.toggle("warn", !!sticky);
  clearTimeout(editMsgTimer); editMsgTimer = setTimeout(updateEditBar, sticky ? 6000 : 2500);
}
function updateEditBar() {
  $("editbar").classList.remove("warn");
  const d = S.latest, n = d && d.levelId ? phoneRoute(d.levelId).length : 0;
  $("edit-clear").disabled = !n;
  $("edit-fetch").disabled = !d || !d.levelId;
  $("edit-text").textContent = d && d.levelId
    ? `${n} waypoint${n === 1 ? "" : "s"}. Tap the map to add one${n ? ", or a pin to remove it" : ""}.`
    : "Enter a map in SnowRunner to edit your route.";
}
function setEdit(on) {
  S.editGame = on;
  document.body.classList.toggle("editing", on);
  $("editbar").classList.toggle("hidden", !on);
  $("btn-wp").setAttribute("aria-pressed", String(on));
  if (on) { updateEditBar(); $("edit-done").focus(); }
  else $("btn-wp").focus();
}
S.wpScope = "personal";
$("edit-done").onclick = () => setEdit(false);
$("edit-fetch").onclick = fetchRoute;
$("edit-clear").onclick = clearRoute;

// ------------------------------------------------------------------ layers sheet
function renderLayers() {
  const box = $("layer-list"); box.innerHTML = "";
  const sp = S.latest && S.latest.sessionPlayers;
  if (sp && sp.length) {
    const who = document.createElement("p"); who.className = "hint";
    who.textContent = "In session: " + sp.join(", ");
    box.appendChild(who);
  }
  const groupStarts = { gameroute: "Navigation", garage: "Places", upgrade: "Activities", labels: "Labels" };
  for (const [k, label] of LAYERS) {
    if (groupStarts[k]) {
      const heading = document.createElement("h3");
      heading.className = "layer-group"; heading.textContent = groupStarts[k]; box.appendChild(heading);
    }
    const row = document.createElement("button");
    row.className = "layer-row row"; row.setAttribute("role", "switch");
    const name = document.createElement("span"); name.textContent = label;
    if (MARK[k]) {
      const icon = document.createElement("canvas");
      icon.className = "layer-icon";
      icon.width = icon.height = 48;
      icon.setAttribute("aria-hidden", "true");
      const pen = icon.getContext("2d");
      pen.scale(2, 2);
      pen.translate(12, 12);
      paintMarker(pen, k);
      name.prepend(icon);
    }
    const track = document.createElement("span"); track.className = "switch-track";
    row.setAttribute("aria-checked", String(S.layers[k]));
    row.onclick = () => {
      S.layers[k] = !S.layers[k];
      row.setAttribute("aria-checked", String(S.layers[k]));
      safeStore("tn.layers", JSON.stringify(S.layers));
    };
    row.append(name, track); box.appendChild(row);
  }
}
$("btn-layers").onclick = () => { renderLayers(); $("layersheet").showModal(); };
for (const [id, close] of [["layersheet", "layers-close"], ["pairsheet", "pair-close"]]) {
  const dialog = $(id);
  $(close).onclick = () => dialog.close();
  dialog.addEventListener("click", (event) => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
}


function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

async function showPairing() {
  const body = $("pair-body"); body.textContent = "Getting pairing code…"; $("pairsheet").showModal();
  let info; try { info = await api("/pairing"); } catch (_) { body.textContent = "Could not get a pairing code."; return; }
  const row = el("div", "row"), sw = el("button", "toggle"), track = el("span", "switch-track");
  sw.setAttribute("role", "switch"); sw.setAttribute("aria-label", "Phone access"); sw.setAttribute("aria-checked", String(info.lan));
  sw.appendChild(track); row.append(el("span", "", "Phone access"), sw);
  sw.onclick = async () => {
    sw.disabled = true;
    try { await api("/phone-access", { method: "POST", body: JSON.stringify({ enabled: !info.lan }) }); }
    catch (_) { sw.disabled = false; body.replaceChildren(row, el("p", "warn", "Could not turn phone access on: no private network (Wi-Fi or LAN) was found on this computer.")); return; }
    showPairing();
  };
  if (!info.lan) {
    body.replaceChildren(row, el("p", "hint", info.available === false
      ? "No private network (Wi-Fi or LAN) was found on this computer, so phones cannot connect."
      : "Turn this on to let a phone on the same Wi-Fi open the map. Phones connect with a one-time QR code, and you can turn it off at any time."));
    return;
  }
  const img = document.createElement("img"); img.alt = "Pairing QR code";
  img.src = `${API}/pairing/qr.svg?url=${encodeURIComponent(info.url)}`;
  const p = el("p", "", `Scan with your phone (same Wi-Fi). Code expires in ${Math.round(info.expiresInS / 60)} min and works once.`);
  const code = el("code", "", info.url);
  body.replaceChildren(row, img, p, code, el("p", "warn", info.warning));
}

// keep the phone screen on where supported (needs a secure context; plain-HTTP LAN usually can't)
document.addEventListener("pointerdown", async () => {
  if ("wakeLock" in navigator && !S.wake) { try { S.wake = await navigator.wakeLock.request("screen"); } catch (_) { S.wake = null; } }
}, { once: false, passive: true });

boot();
