// Missions logic (next step, texts, phone guidance start/stop) against app.js with stubbed browser APIs.
// Run: node client/tests/missions.test.js
require("./env")(`
  const L = "level_test";
  const place = (zone, e, n, name) => ({ level: L, zone, name, eastM: e, northM: n });
  const o = { id: "C1", kind: "contract", title: "Don's Right Hand", employer: "ACME", giver: null, givers: [], blockers: [],
    rewards: { money: 1, xp: 1, unlocks: [], medals: [] },
    stages: [
      { steps: [{ type: "deliver", text: "Deliver to <y>River Port</>:", cargo: "Concrete Blocks", cargoId: "CargoConcreteBlocks", count: 2,
                  target: place("PORT_Z", 100, 0, "Don's Right Hand") }], pickups: [] },
      { steps: [{ type: "visit", text: "Visit the <y>Hill</>", target: place("HILL", 0, 50, "Hill") },
                { type: "deliver", text: "", cargo: "Bags", count: 3, target: { level: "level_other", zone: "Z", name: "Far", levelName: "Other" } }], pickups: [] },
    ], state: { status: "available" } };
  const t = { id: "T1", kind: "task", title: "Old Bridge", giver: place("BR", -5, -5, "Old Bridge"), givers: ["BR"], blockers: [],
    rewards: { money: 1, xp: 1, unlocks: [], medals: [] }, stages: [{ steps: [], pickups: [] }], state: { status: "available" } };
  S.obj[L] = { revision: "r", session: "own", objectives: [o, t] };

  let n = missionNext(o, L);
  h.out.push(["not started contract points at its first step", n.place.zone === "PORT_Z" && n.label === "River Port"]);
  h.out.push(["step text uses the game's words and the count", n.text === "Deliver to River Port: Concrete Blocks ×2"]);
  n = missionNext(t, L);
  h.out.push(["not started task points at its giver", n.place.zone === "BR" && n.text === "Start at Old Bridge"]);
  o.state = { status: "active", stage: 0, progress: [[{ cur: 1, aim: 2, done: false }], [{ done: false }, { done: false }]] };
  h.out.push(["active: progress in the step text", missionNext(o, L).text === "Deliver to River Port: Concrete Blocks 1/2"]);
  o.state = { status: "active", stage: 1, progress: [[{ cur: 2, aim: 2, done: true }], [{ done: true }, { cur: 0, aim: 3, done: false }]] };
  n = missionNext(o, L);
  h.out.push(["first unfinished step of the current stage", n.step.cargo === "Bags"]);
  h.out.push(["a step on another map has no place here", n.place === null]);
  o.state = { status: "done" };
  h.out.push(["completed: nothing to go to", missionNext(o, L).place === null && missionNext(o, L).text === "Completed"]);
  h.out.push(["plain() drops game tags and the trailing colon", plain("Deliver to <y>X</>:") === "Deliver to X"]);

  // start / stop is per map and stored on this device only
  S.latest = { levelId: L, valid: false };
  setTracked(L, "T1");
  h.out.push(["started mission remembered", trackedId(L) === "T1" && localStorage.getItem("tn.track.level_test") === "T1"]);
  h.out.push(["other map unaffected", trackedId("level_other") === null]);
  setTracked(L, null);
  h.out.push(["stop clears it", trackedId(L) === null]);
  // + Route appends to the phone's own route; nothing is sent anywhere
  addRoutePoint(L, place("BR", -5, -5, "x"));
  h.out.push(["+ Route adds a phone waypoint", phoneRoute(L).length === 1 && phoneRoute(L)[0].eastM === -5]);
  h.out.push(["no network writes", h.fetches.every((f) => !f.method || f.method === "GET")]);
`);
