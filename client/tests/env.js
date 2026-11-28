// Loads client/app.js in a Node VM with minimal browser stubs, then runs `testCode` in the same script scope.
const fs = require("fs"), path = require("path"), vm = require("vm");
module.exports = function runApp(testCode) {
  const src = fs.readFileSync(path.join(__dirname, "..", "app.js"), "utf8");
  const noop = () => {};
  const ctxStub = new Proxy({}, { get: (t, k) => (k in t ? t[k] : noop), set: (t, k, v) => { t[k] = v; return true; } });
  function el() {
    const cls = new Set();
    return { classList: { add: (c) => cls.add(c), remove: (c) => cls.delete(c),
      toggle: (c, on) => (on === undefined ? (cls.has(c) ? cls.delete(c) : cls.add(c)) : on ? cls.add(c) : cls.delete(c)),
      contains: (c) => cls.has(c) },
      style: {}, textContent: "", children: [], setAttribute: noop, appendChild: noop, addEventListener: noop,
      setPointerCapture: noop, getContext: () => ctxStub, innerHTML: "", dataset: {} };
  }
  const els = {}, store = new Map();
  const h = { confirmAnswer: true, confirms: [], fetches: [], out: [] };
  const sandbox = {
    console, performance, URLSearchParams, JSON, Math, Number, Array, Object, Promise, String, Set, Map,
    setTimeout: noop, clearTimeout: noop, addEventListener: noop, requestAnimationFrame: noop,
    document: { getElementById: (id) => (els[id] ||= el()), body: el(), createElement: () => el(), addEventListener: noop },
    window: { innerWidth: 400, innerHeight: 800, devicePixelRatio: 1 },
    location: { hash: "", search: "", hostname: "127.0.0.1", host: "127.0.0.1:8765", pathname: "/" },
    history: { replaceState: noop },
    localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k) },
    navigator: { vibrate: noop },
    fetch: (url, opts) => { h.fetches.push(Object.assign({ url }, opts || {})); return Promise.reject(new Error("offline")); },
    WebSocket: class { constructor() {} },
    Image: class { constructor() { this.naturalWidth = 0; } },
    confirm: (msg) => { h.confirms.push(msg); return h.confirmAnswer; },
    h,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(src + "\n;(() => {\n" + testCode + "\n})();", sandbox, { filename: "app.js" });
  let bad = 0;
  for (const [name, ok] of h.out) { console.log((ok ? "PASS " : "FAIL ") + name); if (!ok) bad++; }
  console.log(bad ? `${bad} FAILED` : "all passed");
  process.exitCode = bad ? 1 : 0;
};
