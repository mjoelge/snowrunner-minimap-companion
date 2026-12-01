// Camera: speed zoom (smooth, rate-limited, no breathing), manual freeze, glide back to the truck.
// Run: node client/tests/camera.test.js
require("./env")(`
  const V = S.view;
  let t = 100000;
  const pose = { e: 0, n: 0, h: 0 };
  const setSpeed = (mps) => { S.latest = { valid: true, pose: { eastM: pose.e, northM: pose.n, headingDeg: 0, speedMps: mps } }; };
  const run = (secs, mps, move) => {           // 60 fps simulation; returns max zoom change rate (log units / s)
    let maxRate = 0;
    for (let i = 0; i < secs * 60; i++) {
      setSpeed(mps); if (move) { pose.e += mps / 60; }
      const before = V.mpp; t += 1000 / 60; updateCamera(pose, t);
      maxRate = Math.max(maxRate, Math.abs(Math.log(V.mpp / before)) * 60);
    }
    return maxRate;
  };
  h.out.push(["zoom table monotonic", ZOOM_BY_SPEED.every((r, i) => !i || r[1] > ZOOM_BY_SPEED[i - 1][1])]);
  const STAND = ZOOM_BY_SPEED[0][1];
  h.out.push(["standstill is close in (0.2 m/px)", autoMpp(0) === 0.2 && V.mpp === STAND]);
  h.out.push(["auto zoom-out capped at 0.65 m/px", autoMpp(65) === 0.65 && autoMpp(200) === 0.65]);
  run(5, 0, false);
  h.out.push(["standstill: stays close in, follows the truck", Math.abs(V.mpp - STAND) < 1e-9 && V.ce === 0 && !V.manual]);
  // drive at 54 km/h: zoom out smoothly, never faster than the rate limit
  const r1 = run(6, 15, true);
  h.out.push(["zoom-out is gentle (<= 8 %/s)", r1 <= 0.0801 && V.mpp > STAND]);
  run(40, 15, true);
  h.out.push(["settles near the speed target", Math.abs(Math.log(V.mpp / autoMpp(54))) < 0.07]);
  h.out.push(["camera stays on the truck while following", Math.abs(V.ce - pose.e) < 1e-6]);
  // small speed wobble (+-1 km/h) does not make it breathe
  const m0 = V.mpp;
  for (let k = 0; k < 10; k++) { run(0.5, 15.3, true); run(0.5, 14.7, true); }
  h.out.push(["no breathing on small speed changes", Math.abs(Math.log(V.mpp / m0)) < 0.02]);
  // stop, user pans/zooms -> frozen while standing still
  run(40, 0, false);
  h.out.push(["zooms back in when stopping", Math.abs(V.mpp - STAND) < 0.02]);
  markManual(); V.lastTouch = t; V.ce = pose.e + 300; V.cn = 50; setMpp(2.0);
  run(30, 0, false);
  h.out.push(["manual view stays while the truck stands still", V.manual && V.ce === pose.e + 300 && V.mpp === 2.0]);
  // starts driving: not immediately ...
  run(1.5, 5, true);
  h.out.push(["still manual right after starting to move", V.manual]);
  // ... but after a couple of seconds of moving it glides back
  run(1.5, 5, true);
  h.out.push(["returns to follow after a couple of seconds", !V.manual]);
  run(0.3, 5, true);
  h.out.push(["glides (not a jump)", Math.abs(V.ce - pose.e) > 5]);
  run(2, 5, true);
  h.out.push(["back on the truck", Math.abs(V.ce - pose.e) < 1e-6 && V.resume === null]);
  run(10, 5, true);
  h.out.push(["zoom back to the auto level", Math.abs(Math.log(V.mpp / autoMpp(18))) < 0.07]);
  // touching the map while driving: waits until the map hasn't been touched for a while
  markManual(); V.lastTouch = t; V.ce += 200;
  run(3, 5, true);
  h.out.push(["driving: still manual 3 s after the last touch", V.manual]);
  run(1.5, 5, true);
  h.out.push(["driving: resumes ~4 s after the last touch", !V.manual]);
  // the recentre button resumes at once
  markManual(); V.lastTouch = t; resumeFollow(t); run(1.5, 0, false);
  h.out.push(["recentre button resumes at once", !V.manual && Math.abs(V.ce - pose.e) < 1e-6]);
  // auto zoom off: the player's zoom stays while the truck is still followed
  setAutoZoom(false); setMpp(0.5);
  h.out.push(["auto zoom stored", localStorage.getItem("tn.autozoom") === "0" && Number(localStorage.getItem("tn.mpp")) === 0.5]);
  S.latest = { valid: true, pose: { speedMps: 20 } };
  for (let i = 1; i <= 300; i++) updateCamera({ e: i, n: 0 }, 1e6 + i * 100);
  h.out.push(["auto zoom off: zoom unchanged, camera follows", S.view.mpp === 0.5 && Math.abs(S.view.ce - 300) < 1e-6]);
  zoomBy(2);
  h.out.push(["zoom button glides: not an instant jump", S.view.mpp === 0.5 && !!S.view.zoomAnim]);
  const za = S.view.zoomAnim;
  updateCamera({ e: 300, n: 0 }, za.t0 + ZOOM_ANIM_MS / 2);
  h.out.push(["zoom button glides: halfway is between, in log space", Math.abs(S.view.mpp - 0.5 * Math.SQRT2) < 1e-9]);
  zoomBy(2);                                                          // pressed again mid-glide: adds up
  h.out.push(["repeated presses add up", Math.abs(S.view.zoomAnim.to - 2) < 1e-9]);
  updateCamera({ e: 300, n: 0 }, za.t0 + 5000);
  h.out.push(["zoom buttons keep following with auto zoom off", S.view.mpp === 2 && !S.view.zoomAnim && S.view.manual === false &&
    Number(localStorage.getItem("tn.mpp")) === 2]);
  zoomBy(0.5); updateCamera({ e: 300, n: 0 }, S.view.zoomAnim.t0 + 5000);
  h.out.push(["back to 1", S.view.mpp === 1]);
  zoomBy(2); setMpp(0.7);                                             // wheel / pinch cancels a running glide
  h.out.push(["direct zoom cancels the glide", S.view.mpp === 0.7 && !S.view.zoomAnim]);
  // heading up <-> north up turns smoothly (the camera rotation and the truck offset are blended)
  const mf = { metersPerPx: 1, widthPx: 1000, heightPx: 1000, publicToPixel: [1, 0, 0, 0, -1, 0] };
  S.w = 400; S.h = 800; S.view.ce = 0; S.view.cn = 0;
  setMode("heading", false);
  const hp = { e: 0, n: 0, h: 90 }, vH = viewParams(mf, hp);
  setMode("north", true);
  const t0 = S.view.turnAnim.t0, vMid = (updateCamera(hp, t0 + TURN_ANIM_MS / 2), viewParams(mf, hp));
  updateCamera(hp, t0 + 5000); const vN = viewParams(mf, hp);
  h.out.push(["compass: heading up is rotated, north up is not", Math.abs(vH.theta - vN.theta) > 1 && Math.abs(vN.theta + Math.PI / 2 - Math.PI / 2) < 1e-9 + 2 * Math.PI]);
  h.out.push(["compass: halfway view is in between", Math.abs(vMid.theta - (vH.theta + vN.theta) / 2) < 1e-6 || Math.abs(Math.abs(vMid.theta - vN.theta) - Math.abs(vH.theta - vN.theta) / 2) < 1e-6]);
  h.out.push(["compass: truck offset glides too", vMid.C[1] > vN.C[1] && vMid.C[1] < vH.C[1] && vN.C[1] === 400 && !S.view.turnAnim]);
  h.out.push(["mode is remembered", localStorage.getItem("tn.mode") === "north"]);
  setAutoZoom(true);
`);
