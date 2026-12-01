// Vehicle drawings: which model each vehicle uses, trailers/cargo joining their truck, enlargement when zoomed out.
// Run: node client/tests/vehicles.test.js
require("./env")(`
  const model = (name, kind, len) => ({ state: "ok", sprites: new Map(),
    m: { name, kind, bounds: [-len / 2, len / 2, -1, 1], colors: ["#888"], tris: [[0, 0, 0, 100, 0, 0, 100]] } });
  S.models.set("truck_a", model("truck_a", "truck", 8));
  S.models.set("trailer_b", model("trailer_b", "trailer", 10));
  S.models.set("cargo_c", model("cargo_c", "cargo", 2));
  S.models.set("truck_d", model("truck_d", "truck", 7));
  S.layers = { players: true, vehicles: false };
  const m = { metersPerPx: 1, publicToPixel: [1, 0, 0, 0, -1, 0] };
  const vp = { s: 1, C: [200, 400], pc: [0, 0], L: [1, 0, 0, 1], Li: [1, 0, 0, 1] };   // 1 css px per metre: far out
  const d = { valid: true, truckModel: "truck_a",
    vehicles: [
      { id: "t1", eastM: 0, northM: -9.5, headingDeg: 0, kind: "parked", model: "trailer_b" },      // hitched behind us
      { id: "p1", eastM: 300, northM: 0, headingDeg: 90, kind: "player", model: "truck_d", name: "Kim" },
      { id: "x1", eastM: -300, northM: 0, headingDeg: 0, kind: "parked", model: "trailer_b" },     // lone parked trailer
      { id: "u1", eastM: 50, northM: 50, headingDeg: 0, kind: "parked" },                           // unknown vehicle
    ],
    cargo: [{ id: "c1", model: "cargo_c", eastM: 0, northM: -2, headingDeg: 0, on: "self" },
            { id: "c2", model: "cargo_c", eastM: 300, northM: 0, headingDeg: 0, on: "gone" }] };
  trackFleet(d, performance.now(), "k");
  const pose = { e: 0, n: 0, h: 0 };
  const f = buildFleet(d, m, vp, pose, true);
  const by = Object.fromEntries(f.items.map((i) => [i.id, i]));
  h.out.push(["own truck drawn with its model", by.self.e === S.models.get("truck_a") && by.self.group === "self"]);
  h.out.push(["hitched trailer joins the player's truck", by.t1.anchor === by.self && by.t1.style === "self" && by.t1.visible]);
  h.out.push(["cargo on the truck joins it", by["cargo:c1"] && by["cargo:c1"].anchor === by.self]);
  h.out.push(["cargo on an unknown vehicle is skipped", !by["cargo:c2"]]);
  h.out.push(["other player keeps their own group and layer", by.p1.style === "player" && by.p1.group === "other" && by.p1.visible]);
  h.out.push(["parked trailer follows the parked layer", by.x1.style === "parked" && !by.x1.visible]);
  h.out.push(["unknown vehicle has no model (arrow/square fallback)", by.u1.e === null]);
  const k = by.self.k;
  h.out.push(["zoomed out: the group is enlarged", k > 3]);
  h.out.push(["enlarged around the truck: trailer stays hitched", Math.abs(by.t1.Y - (400 + 9.5 * k)) < 1e-6 && by.t1.X === 200]);
  h.out.push(["parked things are enlarged less", by.x1.k <= PARKED_MAX_K]);
  const order = f.items.map((i) => i.id);
  h.out.push(["trailer under truck under cargo", order.indexOf("t1") < order.indexOf("self") && order.indexOf("self") < order.indexOf("cargo:c1")]);
  // a far-away parked trailer must not be hitched to us
  trackFleet({ ...d, vehicles: [{ id: "t9", eastM: 0, northM: -40, headingDeg: 0, kind: "parked", model: "trailer_b" }] }, performance.now(), "k");
  const f3 = buildFleet({ ...d, vehicles: [{ id: "t9", eastM: 0, northM: -40, headingDeg: 0, kind: "parked", model: "trailer_b" }] }, m, vp, pose, true);
  h.out.push(["distant trailer is not hitched", !f3.items.find((i) => i.id === "t9").anchor]);
  // zoomed in: true size
  const f4 = buildFleet(d, m, { ...vp, s: 20 }, pose, true);
  h.out.push(["zoomed in: true size", f4.items.find((i) => i.id === "self").k === 1]);
  // stale: the player's truck is still drawn, everything else is hidden
  const f5 = buildFleet(d, m, vp, pose, false);
  h.out.push(["stale: only the player's own truck, faded", f5.items.length === 1 && f5.items[0].alpha < 1]);
  h.out.push(["model names are validated before fetching", vmodel("../x") === null && vmodel("") === null]);
  // the game may report a truck at its cab body: the drawing (and its hitch) move by truckOrigin
  const dO = { ...d, truckOrigin: [-4, 0], vehicles: [{ id: "t2", eastM: 0, northM: -13.5, headingDeg: 0, kind: "parked", model: "trailer_b" }], cargo: [] };
  trackFleet(dO, performance.now(), "k");
  const fO = buildFleet(dO, m, { ...vp, s: 20 }, pose, true);
  h.out.push(["origin offset carried to the item", fO.items.find((i) => i.id === "self").o[0] === -4]);
  h.out.push(["hitch found from the shifted truck rear", !!fO.items.find((i) => i.id === "t2").anchor]);
  h.out.push(["absurd origins are ignored", validOrigin([1e9, 0])[0] === 0 && validOrigin(null)[1] === 0]);
  // live sample (Black River): Mack M917 (reported at its cab, 4.765 m ahead of the chassis) towing
  // trailer_flatbed_ramps_4 through a ~70 degree turn. The bent drawbar must end at the truck's hitch.
  S.models.set("mack_defense_m917", { state: "ok", sprites: new Map(), m: { name: "m917", kind: "truck",
    bounds: [-2.19, 6.98, -1.27, 1.29], hitch: [-2.155, 0], colors: ["#888"], tris: [[0, 0, 0, 100, 0, 0, 100]] } });
  S.models.set("trailer_flatbed_ramps_4", { state: "ok", sprites: new Map(), m: { name: "ramps", kind: "trailer",
    bounds: [-2.95, 11.78, -1.29, 1.29], pivot: [8.285, 0], colors: ["#888"], tris: [[0, 0, 0, 100, 0, 0, 100]] } });
  const live = { valid: true, truckModel: "mack_defense_m917", truckOrigin: [-4.765, 0], cargo: [],
    vehicles: [{ id: "r4", eastM: 264.5, northM: -529.8, headingDeg: 26, kind: "parked", model: "trailer_flatbed_ramps_4" }] };
  const lp = { e: 277.2, n: -522.4, h: 98 };
  trackFleet(live, performance.now(), "k2");
  const fl = buildFleet(live, m, { ...vp, s: 20, C: [0, 0], pc: [0, 0] }, lp, true);
  const tr4 = fl.items.find((i) => i.id === "r4");
  h.out.push(["sharp turn: trailer still hitched", !!tr4.anchor]);
  const bd = tr4.bend, at = (p, hh, f, l) => [p.e + f * Math.sin(rad(hh)) - l * Math.cos(rad(hh)), p.n + f * Math.cos(rad(hh)) + l * Math.sin(rad(hh))];
  const piv = at({ e: 264.5, n: -529.8 }, 26, 8.285, 0), len = (11.78 - 8.285) * bd.scale;
  const tip = [piv[0] + len * Math.sin(rad(26 - bd.angle)), piv[1] + len * Math.cos(rad(26 - bd.angle))];
  const hitchW = at(lp, 98, -2.155 - 4.765, 0);
  h.out.push(["bent drawbar ends at the truck's hitch", Math.hypot(tip[0] - hitchW[0], tip[1] - hitchW[1]) < 0.05]);
  // live: a 136 degree jackknife (sample from the same drive) must stay hitched
  const jk = { valid: true, truckModel: "mack_defense_m917", truckOrigin: [-4.765, 0], cargo: [],
    vehicles: [{ id: "jk", eastM: 264.5, northM: -529.8, headingDeg: 26, kind: "parked", model: "trailer_flatbed_ramps_4" }] };
  const th = 26 + 136, P = at({ e: 264.5, n: -529.8 }, 26, 8.285, 0);
  const Ht = [P[0] + 2.9 * Math.sin(rad(26 + 60)), P[1] + 2.9 * Math.cos(rad(26 + 60))];      // hitch 2.9 m from the pivot
  const back = 6.92, jp = { e: Ht[0] + back * Math.sin(rad(th)), n: Ht[1] + back * Math.cos(rad(th)), h: th };
  trackFleet(jk, performance.now(), "k3");
  const fj = buildFleet(jk, m, { ...vp, s: 20, C: [0, 0], pc: [0, 0] }, jp, true);
  h.out.push(["very tight turn (136 deg) stays hitched", !!fj.items.find((i) => i.id === "jk").anchor]);
`);
