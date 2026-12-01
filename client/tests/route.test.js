// Phone-route logic (waypoint chain, arrival, persistence, fetch-from-game) against app.js with stubbed browser APIs.
// Run: node client/tests/route.test.js
require("./env")(`
  const L = "level_test";
  const st = (e, n) => ({ valid: true, levelId: L, pose: { eastM: e, northM: n, headingDeg: 0 }, sessionId: "s", truckKey: "t", source: "live" });
  // 1) only the next point is removed; it must be armed first
  S.latest = st(0, 0);
  const pts = phoneRoute(L); pts.push({ eastM: 100, northM: 0 }, { eastM: 0, northM: 50 }); saveRoute();
  checkArrival(L, 0, 0);                       // arms (100 m away)
  checkArrival(L, 0, 50);                      // over point 2 (not next): nothing
  h.out.push(["later point ignored", phoneRoute(L).length === 2]);
  checkArrival(L, 95, 0);                      // over next point -> removed
  h.out.push(["next point removed", phoneRoute(L).length === 1 && phoneRoute(L)[0].northM === 50]);
  h.out.push(["new next point starts unarmed", S.routeArmed === false]);
  checkArrival(L, 95, 0); h.out.push(["re-armed when outside", S.routeArmed === true]);
  checkArrival(L, 3, 45); h.out.push(["last point removed", phoneRoute(L).length === 0]);
  // 2) point added next to the truck does not vanish until the truck left and came back
  phoneRoute(L).push({ eastM: 5, northM: 0 }); S.routeArmed = false;
  checkArrival(L, 0, 0); checkArrival(L, 1, 0);
  h.out.push(["close point kept while never left", phoneRoute(L).length === 1]);
  checkArrival(L, 30, 0); checkArrival(L, 6, 0);
  h.out.push(["close point removed after leaving and returning", phoneRoute(L).length === 0]);
  // 3) persistence per level/scope
  phoneRoute(L).push({ eastM: 1, northM: 2 }); saveRoute();
  const saved = JSON.parse(localStorage.getItem("tn.route.personal.level_test"));
  h.out.push(["saved to localStorage", JSON.stringify(saved.pts) === '[{"eastM":1,"northM":2}]']);
  S.route.level = null;                        // force reload
  h.out.push(["reloaded from storage", phoneRoute(L).length === 1 && phoneRoute(L)[0].northM === 2]);
  h.out.push(["other level separate", phoneRoute("level_other").length === 0]);
  phoneRoute(L);
  // 4) fetch: one way, always asks "Overwrite route?", parked pool points trimmed, never writes to the game
  S.route.pts = [{ eastM: 1, northM: 2 }]; saveRoute();
  const g = (route) => Object.assign(st(0, 0), { gameRoute: route });
  S.latest = g([{ eastM: 10, northM: 10 }, { eastM: 20, northM: 20 }, { eastM: 20, northM: 20 }]);
  h.fetches.length = 0; h.confirmAnswer = false; h.confirms.length = 0; fetchRoute();
  h.out.push(["asks 'Overwrite route?'", h.confirms.length === 1 && h.confirms[h.confirms.length - 1] === "Overwrite route?"]);
  h.out.push(["declined keeps phone route", phoneRoute(L).length === 1 && phoneRoute(L)[0].northM === 2]);
  h.confirmAnswer = true; fetchRoute();
  h.out.push(["accepted: game route copied (pool trimmed)", phoneRoute(L).length === 2 && phoneRoute(L)[1].eastM === 20]);
  S.route.pts = []; saveRoute(); h.confirms.length = 0; fetchRoute();
  h.out.push(["asks even when the phone has no waypoints", h.confirms.length === 1 && phoneRoute(L).length === 2]);
  S.latest = g([]); h.confirms.length = 0; fetchRoute();
  h.out.push(["empty in-game route never wipes the phone", h.confirms.length === 0 && phoneRoute(L).length === 2]);
  S.latest = Object.assign(st(0, 0), { valid: false, gameRoute: null }); fetchRoute();
  h.out.push(["not driving: nothing changes", phoneRoute(L).length === 2]);
  h.out.push(["nothing was ever sent to the game", h.fetches.filter((f) => f.url.includes("/game/route")).length === 0]);
  localStorage.setItem("tn.route.personal.level_old", '[{"eastM":5,"northM":6}]');
  localStorage.setItem("tn.route.personal.level_old2", '{"pts":[{"eastM":7,"northM":8}],"editedMs":5}');
  h.out.push(["older stored formats load", phoneRoute("level_old").length === 1 && phoneRoute("level_old2")[0].northM === 8]);
  phoneRoute(L);
  S.latest = g([]);
  // why a route is missing: driving without a located route says so (not "you're not driving")
  S.latest = Object.assign(st(0, 0), { gameRoute: null }); fetchRoute();
  h.out.push(["driving, route not found: says to place a point", document.getElementById("edit-text").textContent.startsWith("No in-game route found")]);
  // 6) the trail keeps the last 5 km only, and can be switched off
  S.trail = []; S.trailM = 0; S.trailKey = null;
  for (let i = 0; i <= 3000; i++) onState(Object.assign(st(i * 3, 0), { type: "state", levelId: L }));
  h.out.push(["trail capped at 5 km", S.trailM <= 5000 && S.trailM > 4990 && S.trail[S.trail.length - 1][0] === 9000]);
  document.getElementById("trail-toggle").onclick();
  h.out.push(["trail switch stored", S.showTrail === false && localStorage.getItem("tn.trail") === "0"]);
  S.latest = g([]);
  // 7) pins persist per map until unpinned; pings expire after 30 s
  S.pinMenu = { level: L, hit: -1, e: 4, n: 5 }; addPin();
  S.pins.level = null;
  h.out.push(["pin stored per map and reloaded", pinsFor(L).length === 1 && pinsFor(L)[0].northM === 5 && pinsFor("level_other").length === 0]);
  S.pinMenu = { level: L, hit: 0, e: 4, n: 5 }; pinsFor(L); removePin();
  h.out.push(["unpin removes it", pinsFor(L).length === 0 && localStorage.getItem("tn.pins.level_test") === "[]"]);
  addPing(L, 1, 1, 1000);
  h.out.push(["ping lasts 30 s", S.pings.length === 1 && S.pings[0].until === 31000]);
  addPing(L, 2, 2, 32000);
  h.out.push(["expired pings are dropped", S.pings.length === 1 && S.pings[0].eastM === 2]);
  // 5) edit bar
  updateEditBar();
  h.out.push(["edit bar counts", document.getElementById("edit-text").textContent.startsWith("2 waypoints")]);
  // 8) an updated bridge makes the open page reload itself (once)
  let reloads = 0; location.reload = () => { reloads++; };
  const vm1 = Object.assign(st(0, 0), { clientVersion: "a" });
  onState(vm1); onState(vm1);
  h.out.push(["same version: no reload", reloads === 0]);
  onState(Object.assign(st(0, 0), { clientVersion: "b" }));
  h.out.push(["new version: reload", reloads === 1]);
  S.clientVersion = null;
`);
