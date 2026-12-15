// The wall's page-load guard (public/wall-sw.js), run in a stand-in service
// worker scope: a page load that can't reach Hearth (no answer, 502/503/504)
// gets the self-retrying waiting page; everything else passes through
// untouched. `npm run test:wall-sw` (a second or two, no server).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import assert from "node:assert/strict";

const source = readFileSync(fileURLToPath(new URL("../public/wall-sw.js", import.meta.url)), "utf8");
const ORIGIN = "https://hearth.example";

/**
 * Load the worker with `network` standing in for fetch. Returns its fetch
 * handler and what install/activate did.
 */
function loadWorker(network) {
  const listeners = {};
  const calls = { skipWaiting: 0, claim: 0 };
  const scope = {
    location: new URL(`${ORIGIN}/wall-sw.js`),
    skipWaiting: () => calls.skipWaiting++,
    clients: { claim: async () => calls.claim++ },
    addEventListener: (type, fn) => (listeners[type] = fn),
  };
  vm.runInNewContext(source, { self: scope, fetch: network, Response, URL, Set, Promise });
  return { listeners, calls };
}

/** Send one request through the worker. Undefined when it let the browser handle it. */
async function through(worker, { url = `${ORIGIN}/`, mode = "navigate", method = "GET" } = {}) {
  let answered;
  worker.listeners.fetch({ request: { url, mode, method }, respondWith: (p) => (answered = p) });
  return answered === undefined ? undefined : await answered;
}

const ok = new Response("<p>Today</p>", { status: 200 });
const tests = [
  ["installs and takes over at once", async () => {
    const w = loadWorker(async () => ok);
    w.listeners.install({});
    let waited;
    w.listeners.activate({ waitUntil: (p) => (waited = p) });
    await waited;
    assert.equal(w.calls.skipWaiting, 1);
    assert.equal(w.calls.claim, 1);
  }],
  ["a page that loads passes through unchanged", async () => {
    const page = new Response("<p>Today</p>", { status: 200 });
    const res = await through(loadWorker(async () => page));
    assert.equal(res, page);
  }],
  ["a 404 or 401 is not the guard's business", async () => {
    for (const status of [401, 404, 500]) {
      const page = new Response("x", { status });
      assert.equal(await through(loadWorker(async () => page)), page, `status ${status}`);
    }
  }],
  ["502, 503 and 504 get the waiting page", async () => {
    for (const status of [502, 503, 504]) {
      const res = await through(loadWorker(async () => new Response("Application failed to respond", { status })));
      const html = await res.text();
      assert.match(html, /Back in a moment/, `status ${status}`);
      assert.match(html, /http-equiv="refresh" content="5"/, "it tries again by itself");
      assert.equal(res.headers.get("cache-control"), "no-store");
    }
  }],
  ["no answer at all (Wi-Fi down) gets the waiting page", async () => {
    const res = await through(loadWorker(async () => { throw new TypeError("Failed to fetch"); }));
    assert.match(await res.text(), /Hearth is updating/);
  }],
  ["data requests, posts and other sites are left alone", async () => {
    let fetched = 0;
    const w = loadWorker(async () => { fetched++; return ok; });
    assert.equal(await through(w, { mode: "cors", url: `${ORIGIN}/api/ember/relay?device=wall` }), undefined);
    assert.equal(await through(w, { method: "POST" }), undefined);
    assert.equal(await through(w, { url: "https://accounts.spotify.com/authorize" }), undefined);
    assert.equal(fetched, 0);
  }],
];

let failed = 0;
for (const [name, run] of tests) {
  try {
    await run();
    console.log(`ok    ${name}`);
  } catch (err) {
    failed++;
    console.log(`FAIL  ${name}\n      ${err.message}`);
  }
}
console.log(failed ? `\n${failed} of ${tests.length} failed` : `\nall ${tests.length} passed`);
process.exit(failed ? 1 : 0);
