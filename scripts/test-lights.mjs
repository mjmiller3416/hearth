// End-to-end test of how fast the Lights page's reads are, against a real
// `next dev` and a fake Govee served from this process that answers as slowly
// as the real one (a light's state ~0.5 s here; 2 to 3.5 s for real).
//
//   npm run test:lights        # starts next dev on :3920, runs, stops it
//
// Covers (2026-12-14, Mitchell via Penelope: the Lights page "loads so slowly
// it feels broken"): every light is read at once, not four at a time; the
// page's read and the bar's switch's first read share one read instead of
// asking Govee twice; a read inside the 20 s state cache asks Govee nothing;
// the switch's read answers from memory once the lights are known; Hearth's
// key reaches Govee. And (2026-12-15, Mitchell: a new light should "auto update
// on the wall") a light added, removed or renamed in the Govee app: the list is
// fetched again once it is a minute old while a Lights page reads, the screens
// are told, and the next read has the new house; a list that comes back the
// same tells nobody. Run it on its own: two `next dev`s can't share `.next`.

import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";

const PORT = 3920;
const FAKE_PORT = 3993;
const BASE = `http://localhost:${PORT}`;
const DEVICE = "test-device-token";
const KEY = "test-govee-key";
const LIGHTS = 12;
/** How long the fake takes to answer one light's state, and the device list. */
const STATE_MS = 500;
const LIST_MS = 600;
const DATA_DIR = mkdtempSync(join(tmpdir(), "hearth-lights-test-"));

const TEST_ENV = {
  HEARTH_DEVICE_TOKEN: DEVICE,
  HEARTH_DATA_DIR: DATA_DIR,
  HEARTH_MCP_ENABLED: "0",
  HOUSEHOLD_TIMEZONE: "America/New_York",
  GOVEE_API_KEY: KEY,
  GOVEE_API_URL: `http://localhost:${FAKE_PORT}`,
  // The real client against the fake, never the in-memory mock.
  HEARTH_LIGHTS_MOCK: "0",
};

// ── Tiny harness ──
let passed = 0;
const failures = [];
function check(name, cond, detail = "") {
  if (cond) {
    passed++;
    console.log(`  ✓ ${name}`);
  } else {
    failures.push(name);
    console.log(`  ✗ ${name}${detail ? ` — ${detail}` : ""}`);
  }
}

// ── Fake Govee ──
const seen = { states: 0, lists: 0, inFlight: 0, mostAtOnce: 0, badKey: 0 };
function resetSeen() {
  seen.states = 0;
  seen.lists = 0;
  seen.mostAtOnce = 0;
}
/** One light as Govee's device list gives it. */
function light(i, name = `Test light ${i + 1}`) {
  return {
    sku: "H6008",
    device: `AA:BB:CC:DD:EE:${String(i).padStart(2, "0")}`,
    deviceName: name,
    type: "devices.types.light",
    capabilities: [
      { type: "devices.capabilities.on_off", instance: "powerSwitch", parameters: {} },
      { type: "devices.capabilities.range", instance: "brightness", parameters: { range: { min: 1, max: 100 } } },
    ],
  };
}
/** The account's lights. The last part of the test changes them, as the Govee app would. */
const DEVICES = Array.from({ length: LIGHTS }, (_, i) => light(i));

const fake = createServer((req, res) => {
  const send = (body) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  };
  if (req.headers["govee-api-key"] !== KEY) seen.badKey++;
  if (req.method === "GET" && req.url === "/router/api/v1/user/devices") {
    seen.lists++;
    setTimeout(() => send({ code: 200, data: DEVICES }), LIST_MS);
    return;
  }
  if (req.method === "POST" && req.url === "/router/api/v1/device/state") {
    req.resume();
    seen.states++;
    seen.inFlight++;
    seen.mostAtOnce = Math.max(seen.mostAtOnce, seen.inFlight);
    setTimeout(() => {
      seen.inFlight--;
      send({
        code: 200,
        payload: {
          capabilities: [
            { instance: "online", state: { value: true } },
            { instance: "powerSwitch", state: { value: 1 } },
            { instance: "brightness", state: { value: 50 } },
          ],
        },
      });
    }, STATE_MS);
    return;
  }
  res.writeHead(404);
  res.end();
});

// ── Server lifecycle ──
let server = null;
async function startServer() {
  const nextBin = join("node_modules", "next", "dist", "bin", "next");
  server = spawn(process.execPath, [nextBin, "dev", "-p", String(PORT)], {
    env: { ...process.env, ...TEST_ENV, NODE_ENV: "development" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let log = "";
  server.stdout.on("data", (d) => (log += d));
  server.stderr.on("data", (d) => (log += d));
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`${BASE}/health`)).ok) return;
    } catch {
      // not up yet
    }
    if (server.exitCode !== null) throw new Error(`next dev exited:\n${log}`);
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`next dev didn't come up:\n${log}`);
}
function stopServer() {
  if (!server || server.exitCode !== null) return;
  if (process.platform === "win32") {
    try {
      execFileSync("taskkill", ["/pid", String(server.pid), "/T", "/F"], { stdio: "ignore" });
    } catch {
      // already gone
    }
  } else server.kill("SIGTERM");
}

let cookie = "";
/** GET a lights route with the device cookie: its status, body and how long it took. */
async function timed(path) {
  const started = Date.now();
  const res = await fetch(`${BASE}${path}`, { headers: { cookie } });
  const body = await res.json().catch(() => null);
  return { status: res.status, body, ms: Date.now() - started };
}

/** POST a change to the lights with the device cookie. */
async function post(path, body) {
  const res = await fetch(`${BASE}${path}`, { method: "POST", headers: { cookie, "content-type": "application/json" }, body: JSON.stringify(body) });
  return { status: res.status, body: await res.json().catch(() => null) };
}

/** When the screens were last told the lights changed (the stamp in their timers poll). */
async function lightsStamp() {
  return (await timed("/api/ember/timers")).body?.changed?.lights ?? 0;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function run() {
  const setup = await fetch(`${BASE}/setup?token=${DEVICE}`, { redirect: "manual" });
  cookie = (setup.headers.getSetCookie?.() ?? []).map((c) => c.split(";")[0]).join("; ");
  // Compile the route first, so the timings below are Hearth's, not the compiler's.
  check("lights without the device cookie → 401", (await fetch(`${BASE}/api/lights`)).status === 401);

  console.log("A fresh start: the page and the bar's switch at the same moment");
  {
    resetSeen();
    const [page, corner] = await Promise.all([timed("/api/lights"), timed("/api/lights?cached=1")]);
    check("the page's read lists every light", page.status === 200 && page.body?.lights?.length === LIGHTS, JSON.stringify(page.body)?.slice(0, 200));
    check("the switch's read lists every light too", corner.status === 200 && corner.body?.lights?.length === LIGHTS);
    check("every light is read at once", seen.mostAtOnce === LIGHTS, `at most ${seen.mostAtOnce} at once`);
    check("the two reads share one: each light asked once", seen.states === LIGHTS, `${seen.states} state reads`);
    check("the device list is asked for once", seen.lists === 1, `${seen.lists} lists`);
    // Four at a time is 3 rounds of STATE_MS plus the list: 2.1 s. At once: 1.1 s.
    const limit = LIST_MS + 2 * STATE_MS;
    check(`the page's read is done in under ${limit} ms`, page.ms < limit, `${page.ms} ms`);
    check("Hearth's key reaches Govee", seen.badKey === 0, `${seen.badKey} without it`);
  }

  console.log("Known lights");
  {
    resetSeen();
    const corner = await timed("/api/lights?cached=1");
    check("the switch's read answers from memory", corner.status === 200 && seen.states === 0 && corner.ms < STATE_MS, `${corner.ms} ms, ${seen.states} reads`);
    const page = await timed("/api/lights");
    check("a page read inside 20 s asks Govee nothing", page.status === 200 && seen.states === 0 && seen.lists === 0, `${seen.states} reads`);
  }

  console.log("After the 20 s state cache (waiting 21 s)");
  {
    await new Promise((r) => setTimeout(r, 21_000));
    resetSeen();
    const page = await timed("/api/lights");
    check("the page reads every light again, all at once", seen.states === LIGHTS && seen.mostAtOnce === LIGHTS, `${seen.states} reads, ${seen.mostAtOnce} at once`);
    check("the device list on hand is used", seen.lists === 0, `${seen.lists} lists`);
    check(`and is done in under ${2 * STATE_MS} ms`, page.ms < 2 * STATE_MS, `${page.ms} ms`);
  }

  console.log("The Govee app's list, unchanged");
  {
    // A change for a light Hearth doesn't know makes it fetch the list anew.
    const before = await lightsStamp();
    resetSeen();
    const answer = await post("/api/lights", { lights: ["not-a-light"], power: true });
    check("a light Hearth doesn't know → the list is fetched, then 404", answer.status === 404 && seen.lists === 1, `${answer.status}, ${seen.lists} lists`);
    check("the same list tells the screens nothing", (await lightsStamp()) === before);
  }
  /** About when Hearth last got its device list (a little after, so the wait below errs long). */
  const listedAt = Date.now();

  console.log("A light added, one removed and one renamed in the Govee app (waiting until the list is a minute old)");
  {
    await sleep(Math.max(0, listedAt + 61_000 - Date.now()));
    DEVICES.shift(); // "Test light 1" is taken off the account
    DEVICES[0].deviceName = "Renamed light"; // was "Test light 2"
    DEVICES.push(light(LIGHTS, "New light"));
    const before = await lightsStamp();
    resetSeen();
    const first = await timed("/api/lights");
    const firstNames = (first.body?.lights ?? []).map((l) => l.name);
    check("a page read answers from the list on hand, without waiting for Govee's", first.status === 200 && firstNames.includes("Test light 1") && !firstNames.includes("New light"), firstNames.join(", "));
    let stamp = before;
    for (const until = Date.now() + 5_000; Date.now() < until && stamp === before; await sleep(200)) stamp = await lightsStamp();
    check("and has the list fetched again behind it, once", seen.lists === 1, `${seen.lists} lists`);
    check("the screens are told the lights changed", stamp > before);

    const readsBefore = seen.states;
    const page = await timed("/api/lights");
    const names = (page.body?.lights ?? []).map((l) => l.name);
    check("the next read has the new light", names.includes("New light"), names.join(", "));
    check("not the one that was removed", !names.includes("Test light 1"));
    check("and the renamed one under its new name", names.includes("Renamed light") && !names.includes("Test light 2"));
    check("only the new light had to be read", seen.states - readsBefore === 1, `${seen.states - readsBefore} reads`);
    check("the new light's state is shown", page.body?.lights?.find((l) => l.name === "New light")?.on === true);
    const corner = await timed("/api/lights?cached=1");
    const cornerNames = (corner.body?.lights ?? []).map((l) => l.name);
    check("the switch's read has the same house", cornerNames.join() === names.join(), cornerNames.join(", "));
    const lists = seen.lists;
    await timed("/api/lights");
    check("a list under a minute old isn't fetched again", seen.lists === lists, `${seen.lists - lists} more`);
  }
}

try {
  await new Promise((r) => fake.listen(FAKE_PORT, r));
  console.log(`Starting next dev on :${PORT} with a slow fake Govee…`);
  await startServer();
  await run();
} catch (err) {
  failures.push(`crashed: ${err.stack ?? err}`);
  console.error(err);
} finally {
  stopServer();
  fake.close();
  rmSync(DATA_DIR, { recursive: true, force: true });
}

console.log(`\n${passed} passed, ${failures.length} failed`);
if (failures.length) {
  for (const f of failures) console.log(`  ✗ ${f}`);
  process.exit(1);
}
process.exit(0);
