// End-to-end test of Ember's hub (the voice assistant's half inside Hearth),
// against a real `next dev` with every upstream mocked and this script playing
// the bridge. The contract under test is docs/ember.md.
//
//   npm run test:ember                # starts next dev on a spare port, runs, stops it
//   node scripts/test-ember.mjs --base http://localhost:3000
//                                     # against a server started with TEST_ENV below
//
// Covers: the bridge token (and that the device cookie doesn't open the bridge
// routes, nor the token the screen routes), status and the bridge's heartbeat,
// a typed turn and a spoken one end to end (hand-off, events in order, speech
// intact, unknown events dropped), tools (the list, a write that tells the
// screen what changed, a refusal, the ones Ember must not have), timers and
// alarms, music (Spotify, played by scripts/fake-spotify.mjs: the sign-in, a
// renewed and a withdrawn token, speakers, play, controls, refusals), stopping
// a turn, the camera check (the screen's half and the bridge's), and a turn
// nobody takes. About a minute.
// Don't run it alongside test:mcp or test:home-base: two `next dev`s can't share .next.

import { spawn, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FAKE_CLIENT, startFakeSpotify } from "./fake-spotify.mjs";

const args = process.argv.slice(2);
const baseArg = args.includes("--base") ? args[args.indexOf("--base") + 1] : null;
const PORT = 3919;
const BASE = baseArg ?? `http://localhost:${PORT}`;

const SPOTIFY_PORT = 3991;
const DEVICE = "test-device-token";
const BRIDGE = "test-ember-bridge-token";
/** Mission Control's Office key: it pushes the glance and, since 2026-12-18, messages to say. */
const OFFICE = "test-office-token";
/** Mitchell's iPhone shortcut, which takes the next text for Alexa Shopping. */
const AMAZON = "test-amazon-token";
const DATA_DIR = baseArg ? null : mkdtempSync(join(tmpdir(), "hearth-ember-test-"));
const TEST_ENV = {
  ...(DATA_DIR ? { HEARTH_DATA_DIR: DATA_DIR } : {}),
  HEARTH_EMBER_BRIDGE_SHA256: createHash("sha256").update(BRIDGE, "utf8").digest("hex"),
  HEARTH_OFFICE_TOKEN_SHA256: createHash("sha256").update(OFFICE, "utf8").digest("hex"),
  HEARTH_AMAZON_TOKEN_SHA256: createHash("sha256").update(AMAZON, "utf8").digest("hex"),
  HEARTH_DEVICE_TOKEN: DEVICE,
  HEARTH_MCP_ENABLED: "0",
  HEARTH_CALENDAR_MOCK: "1",
  HEARTH_TASKS_MOCK: "1",
  HEARTH_MEALS_MOCK: "1",
  HEARTH_SCHEDULE_MOCK: "1",
  HEARTH_WEATHER_MOCK: "1",
  HEARTH_LIGHTS_MOCK: "1",
  HOUSEHOLD_TIMEZONE: "America/New_York",
  SPOTIFY_CLIENT_ID: FAKE_CLIENT.id,
  SPOTIFY_CLIENT_SECRET: FAKE_CLIENT.secret,
  SPOTIFY_ACCOUNTS_URL: `http://127.0.0.1:${SPOTIFY_PORT}`,
  SPOTIFY_API_URL: `http://127.0.0.1:${SPOTIFY_PORT}/v1`,
};
/** The stand-in Spotify (only when this script starts the server itself). */
let spotify = null;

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
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ── Callers ──
let cookie = "";
const asDevice = (path, opts = {}) =>
  fetch(`${BASE}${path}`, { redirect: "manual", ...opts, headers: { cookie, ...(opts.headers ?? {}) } });
const asBridge = (path, opts = {}, token = BRIDGE) =>
  fetch(`${BASE}${path}`, {
    redirect: "manual",
    ...opts,
    headers: { authorization: `Bearer ${token}`, ...(opts.headers ?? {}) },
  });
const json = (body) => ({ method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
/** Mission Control has the wall say something (`POST /api/office/say`). */
const say = (text, token = OFFICE) =>
  fetch(`${BASE}/api/office/say`, {
    method: "POST",
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ text }),
  });

/** The bridge asks for work. */
async function next(wait = 10) {
  const res = await asBridge(`/api/ember/bridge/next?wait=${wait}`);
  return res.status === 200 ? (await res.json()).turn : null;
}
/** The bridge posts events. */
async function post(id, events) {
  const res = await asBridge(`/api/ember/bridge/turns/${id}/events`, json({ events }));
  return { status: res.status, body: await res.json().catch(() => null) };
}
/** The bridge runs a tool. */
async function tool(name, argumentsObj, turnId, speaker) {
  const res = await asBridge("/api/ember/bridge/tools", json({ name, arguments: argumentsObj, turn_id: turnId, ...(speaker ? { speaker } : {}) }));
  return { status: res.status, body: await res.json().catch(() => null) };
}
/** A screen reads a turn's stream to its end. */
async function readAll(id) {
  const res = await asDevice(`/api/ember/turns/${id}/stream`);
  const events = [];
  if (!res.ok) return { status: res.status, events, type: "" };
  const text = await res.text();
  for (const block of text.split("\n\n")) {
    for (const line of block.split("\n")) {
      if (line.startsWith("data: ")) events.push(JSON.parse(line.slice(6)));
    }
  }
  return { status: res.status, events, type: res.headers.get("content-type") ?? "" };
}
/** A screen asks in writing. */
async function typed(text, extra = {}) {
  const res = await asDevice("/api/ember/turns", json({ text, device: "wall", ...extra }));
  return { status: res.status, body: await res.json().catch(() => null) };
}
/** A short, silent 16 kHz mono WAV. */
function wav(seconds = 0.5) {
  const samples = Math.round(16000 * seconds);
  const b = Buffer.alloc(44 + samples * 2);
  b.write("RIFF", 0, "latin1");
  b.writeUInt32LE(36 + samples * 2, 4);
  b.write("WAVE", 8, "latin1");
  b.write("fmt ", 12, "latin1");
  b.writeUInt32LE(16, 16);
  b.writeUInt16LE(1, 20);
  b.writeUInt16LE(1, 22);
  b.writeUInt32LE(16000, 24);
  b.writeUInt32LE(32000, 28);
  b.writeUInt16LE(2, 32);
  b.writeUInt16LE(16, 34);
  b.write("data", 36, "latin1");
  b.writeUInt32LE(samples * 2, 40);
  return b;
}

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
    await sleep(500);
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

// ── The tests ──
async function run() {
  const setup = await fetch(`${BASE}/setup?token=${DEVICE}`, { redirect: "manual" });
  cookie = (setup.headers.getSetCookie?.() ?? []).map((c) => c.split(";")[0]).join("; ");

  console.log("Who gets in");
  {
    check("bridge route without a token → 401", (await fetch(`${BASE}/api/ember/bridge/next?wait=1`)).status === 401);
    check("bridge route with a wrong token → 401", (await asBridge("/api/ember/bridge/next?wait=1", {}, "nope")).status === 401);
    check("the device cookie doesn't open the bridge routes", (await asDevice("/api/ember/bridge/tools")).status === 401);
    check("the bridge token doesn't open the screen routes", (await asBridge("/api/ember/status")).status === 401);
    check("status without a device cookie → 401", (await fetch(`${BASE}/api/ember/status`)).status === 401);
    check("the household read is the bridge's too", (await fetch(`${BASE}/api/ember/bridge/household`)).status === 401 &&
      (await asDevice("/api/ember/bridge/household")).status === 401);
  }

  console.log("Status and the heartbeat");
  {
    const before = await (await asDevice("/api/ember/status")).json();
    check("set up, but nobody home yet", before.configured === true && before.online === false && before.wake_word === "Penelope");
    const refused = await typed("hello");
    check("a turn with no bridge is refused with a sentence", refused.status === 503 && typeof refused.body?.error === "string");
    check("an empty poll answers 204", (await asBridge("/api/ember/bridge/next?wait=1")).status === 204);
    const after = await (await asDevice("/api/ember/status")).json();
    check("asking for work marks the bridge online", after.online === true);
  }

  console.log("A typed turn");
  let conversation = null;
  {
    const waiting = next(15);
    await sleep(300);
    const made = await typed("what's for dinner", { speaker: "lincoln" });
    check("the screen gets an id and a conversation", made.status === 201 && /^t_/.test(made.body?.id) && /^c_/.test(made.body?.conversation));
    const turn = await waiting;
    conversation = made.body?.conversation;
    check("the waiting bridge is handed it at once", turn?.id === made.body?.id && turn.kind === "text" && turn.text === "what's for dinner");
    check("the speaker is resolved from the household", turn?.speaker?.key === "lincoln" && turn.speaker.role === "kid" && turn.speaker.name === "Lincoln");
    check("the household travels with it", turn?.household?.timezone === "America/New_York" &&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[-+]\d\d:\d\d$/.test(turn.household.now) && turn.household.members?.length >= 4,
      JSON.stringify(turn?.household));
    check("a typed turn is never a wake turn", turn?.wake === false && turn.audio_b64 === null && turn.device === "wall");

    const reading = readAll(turn.id);
    const pcm = Buffer.from([1, 2, 3, 4, 5, 6, 7]).toString("base64"); // an odd count is allowed
    const sent = await post(turn.id, [
      { type: "heard", text: "what's for dinner" },
      { type: "thinking", label: "Checking the meal plan" },
      { type: "nonsense", text: "dropped" },
      { type: "say", text: "Spaghetti " },
      { type: "say", text: "Bolognese." },
      { type: "audio", rate: 24000, b64: pcm },
      { type: "audio", rate: 24000, b64: "not base64!" },
      { type: "done", spoken: true, expects_reply: false, extra: "ignored" },
    ]);
    check("events are accepted", sent.status === 200 && sent.body?.cancelled === false);
    const { events, type } = await reading;
    check("the stream is server-sent events", type.startsWith("text/event-stream"), type);
    check("the screen gets them in order, unknown and malformed ones dropped",
      events.map((e) => e.type).join(",") === "heard,thinking,say,say,audio,done", events.map((e) => e.type).join(","));
    check("spaces between pieces of the reply survive", events.filter((e) => e.type === "say").map((e) => e.text).join("") === "Spaghetti Bolognese.");
    check("speech arrives intact", events.find((e) => e.type === "audio")?.b64 === pcm);
    const done = events.at(-1);
    check("done carries only its own fields", done?.spoken === true && done.expects_reply === false && !("extra" in done));
    const late = await post(turn.id, [{ type: "say", text: "more" }]);
    check("a finished turn takes no more", late.status === 200 && (await readAll(turn.id)).events.length === 6);
    check("events for an unknown turn → 404", (await post("t_000000000000000000000000", [{ type: "ignored" }])).status === 404);
  }

  console.log("A follow-up keeps its conversation");
  {
    const waiting = next(15);
    await sleep(200);
    const made = await typed("and tomorrow?", { conversation });
    const turn = await waiting;
    check("the same conversation id comes back", made.body?.conversation === conversation && turn?.conversation === conversation);
    const other = next(15);
    await sleep(200);
    const forged = await typed("hi", { conversation: "c_not-a-real-id" });
    const turn2 = await other;
    check("a made-up conversation id is replaced", forged.body?.conversation !== "c_not-a-real-id" && /^c_[0-9a-f]{24}$/.test(turn2?.conversation ?? ""));
    await post(turn.id, [{ type: "done", spoken: false, expects_reply: false }]);
    await post(turn2.id, [{ type: "done", spoken: false, expects_reply: false }]);
  }

  console.log("A spoken turn");
  {
    const recording = wav();
    const waiting = next(15);
    await sleep(200);
    const res = await asDevice("/api/ember/turns?wake=1&speaker=maryann&device=wall", {
      method: "POST",
      headers: { "content-type": "audio/wav" },
      body: recording,
    });
    const made = await res.json();
    const turn = await waiting;
    check("the recording reaches the bridge whole", res.status === 201 && turn?.kind === "audio" &&
      Buffer.from(turn.audio_b64 ?? "", "base64").equals(recording));
    check("a name-listening turn says so", turn?.wake === true && turn.speaker?.key === "maryann" && turn.speaker.role === "adult");
    const reading = readAll(made.id);
    await post(turn.id, [{ type: "ignored" }]);
    const { events } = await reading;
    check("ignored ends it with nothing else", events.length === 1 && events[0].type === "ignored");

    const notWav = await asDevice("/api/ember/turns", { method: "POST", headers: { "content-type": "audio/wav" }, body: Buffer.from("hello there, not audio at all, just some words in a row") });
    check("something that isn't a WAV → 415", notWav.status === 415);
    const huge = await asDevice("/api/ember/turns", { method: "POST", headers: { "content-type": "audio/wav" }, body: wav(40) });
    check("a recording over 30 seconds → 413", huge.status === 413);
    const empty = await typed("   ");
    check("nothing typed → 400", empty.status === 400);
  }

  console.log("A puck heard it, the wall says it");
  {
    /** A screen keeps the relay stream open; its messages arrive in `got`. */
    const openWall = () => {
      const got = [];
      const abort = new AbortController();
      const done = (async () => {
        const res = await asDevice("/api/ember/relay?device=wall", { signal: abort.signal });
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done: finished } = await reader.read();
          if (finished) break;
          buffer += decoder.decode(value, { stream: true });
          let cut;
          while ((cut = buffer.indexOf("\n\n")) >= 0) {
            const block = buffer.slice(0, cut);
            buffer = buffer.slice(cut + 2);
            for (const line of block.split("\n")) if (line.startsWith("data: ")) got.push(JSON.parse(line.slice(6)));
          }
        }
      })().catch(() => {});
      return { got, close: () => abort.abort(), done };
    };
    const until = async (cond, ms = 3000) => {
      const end = Date.now() + ms;
      while (!cond() && Date.now() < end) await sleep(25);
      return cond();
    };
    const relay = (body) => asBridge("/api/ember/bridge/relay?device=wall", json(body));
    // A puck's question is handed over by the id of the recording the bridge kept: its
    // audio never comes to Hearth.
    let kept = 0;
    const handOver = (query = "") => {
      kept += 1;
      const fields = Object.fromEntries(new URLSearchParams(query.replace(/^&/, "")));
      return relay({ recording: `r_${kept.toString(16).padStart(24, "0")}`, ...fields });
    };

    check("the relay stream needs the device cookie", (await fetch(`${BASE}/api/ember/relay?device=wall`)).status === 401);
    check("the relay routes need the bridge token", (await asDevice("/api/ember/bridge/relay?device=wall", json({ event: "wake" }))).status === 401);
    const lonely = await relay({ event: "wake" });
    check("with no wall open the bridge hears 0 screens", lonely.status === 200 && (await lonely.json()).screens === 0);
    check("a recording with no wall open → 409 (the puck answers itself)", (await handOver()).status === 409);
    const sentAudio = await asBridge("/api/ember/bridge/relay?device=wall", { method: "POST", headers: { "content-type": "audio/wav" }, body: wav(1) });
    check("a puck's audio is refused: it stays on the home server (415)", sentAudio.status === 415);
    check("a recording id that isn't one → 400", (await relay({ recording: "../../etc" })).status === 400);

    // A message from Mission Control (2026-12-18): nowhere to say it without a wall.
    const nowhere = await say("Hello from the office");
    check("a message with no wall open → 409", nowhere.status === 409, String(nowhere.status));

    const wall = openWall();
    await sleep(300);
    const woke = await relay({ event: "wake" });
    check("the open wall is counted", (await woke.json()).screens === 1);
    check("the wall hears the wake at once", await until(() => wall.got.some((m) => m.type === "wake")));
    check("a plain wake asks for no sound", wall.got.every((m) => m.type !== "wake" || m.sound === undefined));
    await relay({ event: "wake", sound: true });
    check("a wake by name asks the wall for the heard-you sound", await until(() => wall.got.some((m) => m.type === "wake" && m.sound === true)));
    check("and says nothing about the volume unless the bridge does", wall.got.every((m) => m.type !== "wake" || m.oneVolume === undefined));
    await relay({ event: "wake", one_volume: true });
    check("a bridge that moves the wall's volume says so", await until(() => wall.got.some((m) => m.type === "wake" && m.oneVolume === true && m.sound === undefined)));
    await relay({ event: "idle" });
    check("and that nobody spoke", await until(() => wall.got.some((m) => m.type === "idle")));

    const waiting = next(10);
    await sleep(200);
    const handed = await handOver("&speaker=maryann");
    const made = await handed.json();
    const turn = await waiting;
    check("the recording becomes a turn for the wall", handed.status === 201 && /^t_/.test(made.id) && /^c_/.test(made.conversation) && made.screens === 1);
    check("the bridge is handed it like any wall turn", turn?.id === made.id && turn.kind === "audio" && turn.device === "wall" && turn.wake === false && turn.speaker?.key === "maryann");
    check("with the kept recording's id and no audio", turn?.audio_b64 === null && /^r_[0-9a-f]{24}$/.test(turn?.recording_id ?? ""));
    check("the wall is told which turn to follow", await until(() => wall.got.some((m) => m.type === "turn" && m.id === made.id && m.conversation === made.conversation)));
    const early = await asBridge(`/api/ember/bridge/relay/${made.id}?wait=1`);
    check("not played yet: the wait runs out", early.status === 200 && (await early.json()).played === false);
    const waitPlayed = asBridge(`/api/ember/bridge/relay/${made.id}?wait=10`).then((r) => r.json());
    await post(turn.id, [{ type: "say", text: "Which one?" }, { type: "done", spoken: true, expects_reply: true }]);
    await sleep(200);
    check("the bridge token can't claim the wall played it", (await asBridge(`/api/ember/turns/${made.id}/played`, json({ expects_reply: true }))).status === 401);
    const played = await asDevice(`/api/ember/turns/${made.id}/played`, json({ expects_reply: true }));
    check("the wall says it has finished playing", played.status === 204);
    const answer = await waitPlayed;
    check("the bridge hears it, with the question", answer.played === true && answer.expects_reply === true, JSON.stringify(answer));
    check("played for a turn the wall never followed → 404", (await asDevice("/api/ember/turns/t_000000000000000000000000/played", json({}))).status === 404);

    // Stopped at the puck: the wall is told, and the bridge's wait ends.
    const waiting2 = next(10);
    await sleep(200);
    const second = await (await handOver(`&conversation=${made.conversation}&heard=open`)).json();
    const turn2 = await waiting2;
    check("the reply stays in the conversation", second.conversation === made.conversation && turn2?.conversation === made.conversation);
    // A puck the home server hears says how it came by the recording.
    check("the bridge is told the words may not be for her", turn2?.heard === "open" && !("heard" in turn), JSON.stringify(turn2?.heard));
    const stopped = await asBridge(`/api/ember/bridge/relay/${second.id}`, { method: "DELETE" });
    check("stopping it at the puck → 204", stopped.status === 204);
    check("the wall is told to stop", await until(() => wall.got.some((m) => m.type === "stop" && m.id === second.id)));
    const ended = await (await asBridge(`/api/ember/bridge/relay/${second.id}?wait=5`)).json();
    check("the bridge's wait says it ended unplayed", ended.played === false && ended.ended === true);
    check("the bridge learns it was stopped", (await post(turn2.id, [{ type: "thinking" }])).body?.cancelled === true);

    const waiting3 = next(10);
    await sleep(200);
    const third = await handOver("&heard=named");
    const turn3 = await waiting3;
    check("a recording that opens with her name says so", third.status === 201 && turn3?.heard === "named");
    if (turn3) await post(turn3.id, [{ type: "done", spoken: false, expects_reply: false }]);
    // A turn that ended without a word (the music did it): the wall reports it
    // and closes its panel in the same moment, and the puck's wait ends there.
    const thirdId = (await third.json()).id;
    const quietWait = asBridge(`/api/ember/bridge/relay/${thirdId}?wait=10`).then((r) => r.json());
    await sleep(200);
    const quietPlayed = await asDevice(`/api/ember/turns/${thirdId}/played`, json({ expects_reply: false }));
    const quietEnd = await quietWait;
    check("a turn that ended without a word is reported played, and the puck stops waiting",
      quietPlayed.status === 204 && quietEnd.played === true && quietEnd.expects_reply === false, JSON.stringify(quietEnd));
    const waiting4 = next(10);
    await sleep(200);
    await handOver("&heard=loudly");
    const turn4 = await waiting4;
    check("any other value is dropped", turn4 !== null && !("heard" in turn4));
    if (turn4) await post(turn4.id, [{ type: "done", spoken: false, expects_reply: false }]);

    // A puck's answer is read by every open wall: each gets all of the speech.
    const waiting5 = next(10);
    await sleep(200);
    const fifth = await (await handOver()).json();
    const turn5 = await waiting5;
    const piece = Buffer.alloc(4800).toString("base64");
    if (turn5) await post(turn5.id, [{ type: "audio", rate: 24000, b64: piece }, { type: "audio", rate: 24000, b64: piece }, { type: "done", spoken: true, expects_reply: false }]);
    const firstWall = await readAll(fifth.id);
    const secondWall = await readAll(fifth.id);
    const whole = (r) => r.events.filter((e) => e.type === "audio" && e.b64 === piece).length;
    check("two walls following a puck's turn each get the whole answer", whole(firstWall) === 2 && whole(secondWall) === 2, `${whole(firstWall)} and ${whole(secondWall)}`);
    const justEnded = await (await asBridge(`/api/ember/bridge/relay/${fifth.id}?wait=1`)).json();
    check("an answer the wall is still saying isn't called ended", justEnded.played === false && justEnded.ended === false, JSON.stringify(justEnded));

    console.log("A message from Mission Control, said on the wall");
    {
      check("a message needs the Office key", (await say("hi", null)).status === 401);
      check("a wrong Office key → 401", (await say("hi", "not-the-key")).status === 401);
      const asWall = await asDevice("/api/office/say", json({ text: "hi" }));
      check("the device cookie doesn't open it", asWall.status === 401, String(asWall.status));
      check("an empty message → 400", (await say("   ")).status === 400);
      check("a message over 300 characters → 400", (await say("x".repeat(301))).status === 400);
      const before = wall.got.length;
      const waiting = next(10);
      await sleep(200);
      const sent = await say("I love you,\n   I miss you!");
      const sentBody = await sent.json();
      check("a message for an open wall → 200, one screen", sent.status === 200 && sentBody.screens === 1, JSON.stringify(sentBody));
      const announced = await waiting;
      check(
        "the bridge gets it to say word for word, on one line",
        announced?.announce === "I love you, I miss you!" && announced.kind === "text" && !announced.text,
        JSON.stringify(announced),
      );
      check(
        "the wall is told to follow it",
        await until(() => wall.got.slice(before).some((m) => m.type === "turn" && m.id === announced?.id)),
      );
      if (announced) await post(announced.id, [{ type: "say", text: "I love you, I miss you!" }, { type: "done", spoken: true, expects_reply: false }]);
      // Six a minute: the rest are taken (and finished, so no later step is handed one).
      let limited = 0;
      for (let i = 0; i < 6; i++) {
        const res = await say(`message ${i}`);
        if (res.status === 429) {
          limited += 1;
          continue;
        }
        const t = await next(2);
        if (t) await post(t.id, [{ type: "done", spoken: true, expects_reply: false }]);
      }
      check("more than six messages a minute → 429", limited === 1, `${limited} refused`);
    }

    wall.close();
    await wall.done;
    await sleep(200);
    check("a closed wall is no longer counted", (await (await relay({ event: "wake" })).json()).screens === 0);
  }

  console.log("Tools");
  {
    const list = await (await asBridge("/api/ember/bridge/tools")).json();
    const names = (list.tools ?? []).map((t) => t.name);
    check("the list has the wall's tools and the timers", ["list_events", "add_shopping_item", "complete_task", "get_weather", "set_timer", "list_timers", "cancel_timer"].every((n) => names.includes(n)), names.join(","));
    check("money and Maryann's own reminders are not Ember's to touch",
      !names.some((n) => ["get_allowance", "set_allowance_balance", "get_event_reminders", "update_event_reminders", "check_appointment_reminders"].includes(n)));
    check("each tool says what it takes", (list.tools ?? []).every((t) => t.description && t.input_schema?.type === "object" && typeof t.read_only === "boolean"));

    const waiting = next(15);
    await sleep(200);
    const made = await typed("add apples to the list");
    const turn = await waiting;
    const reading = readAll(made.body.id);
    const added = await tool("add_shopping_item", { name: "uitest-ember-apples" }, turn.id);
    check("a write runs and answers ok", added.status === 200 && added.body?.ok === true, JSON.stringify(added.body));
    const read = await tool("get_shopping_list", {}, turn.id);
    check("a read sees it", read.body?.ok === true && JSON.stringify(read.body.result).includes("uitest-ember-apples"));
    // Someone who isn't in the household can't be the one who did a chore.
    const refused = await tool("complete_task", { task_id: "nope", member_id: "not-a-family-member" }, turn.id);
    check("a refusal is an answer, not a failed request", refused.status === 200 && refused.body?.ok === false && typeof refused.body.error === "string", JSON.stringify(refused.body));
    check("a tool Ember doesn't have → 404", (await tool("set_allowance_balance", { member: "lincoln", amount: "1000" }, turn.id)).status === 404);
    check("an unknown tool → 404", (await tool("launch_rocket", {}, turn.id)).status === 404);
    await post(turn.id, [{ type: "say", text: "Added." }, { type: "done", spoken: false, expects_reply: false }]);
    const { events } = await reading;
    const changed = events.filter((e) => e.type === "changed");
    check("the screen is told what changed, once per write", changed.length === 1 && changed[0].areas.join() === "shopping", JSON.stringify(changed));
  }

  console.log("A turn the hub never saw (a Voice PE puck's)");
  {
    const read = await asBridge("/api/ember/bridge/household");
    const { household } = await read.json();
    check("the bridge can ask who lives here and what time it is", read.status === 200 && household?.timezone === "America/New_York" &&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[-+]\d\d:\d\d$/.test(household.now) && household.members?.length >= 4 &&
      household.members.every((m) => m.key && m.name && ["adult", "kid"].includes(m.role)), JSON.stringify(household));
    const stamps = async () => (await (await asDevice("/api/ember/timers")).json()).changed ?? {};
    const before = (await stamps()).shopping ?? 0;
    const viaPuck = await asBridge("/api/ember/bridge/tools", json({ turn_id: null, device: "kitchen speaker", name: "add_shopping_item", arguments: { name: "uitest-ember-pears" } }));
    const answer = await viaPuck.json();
    check("a tool runs with no turn id, and the device's name is harmless", viaPuck.status === 200 && answer.ok === true, JSON.stringify(answer));
    const after = await stamps();
    check("every screen learns what it changed with its next timers read", after.shopping > before && Object.keys(after).join() === "shopping", JSON.stringify(after));
    await tool("get_shopping_list", {}, null);
    check("a read changes nothing", (await stamps()).shopping === after.shopping);
    const refused = await tool("complete_task", { task_id: "nope", member_id: "not-a-family-member" }, null);
    check("nor does a write that was refused", refused.body?.ok === false && Object.keys(await stamps()).join() === "shopping");
  }

  console.log("The Amazon list");
  {
    const amazon = async (path = "", init) => asDevice(`/api/amazon${path}`, init);
    const items = async () => (await (await amazon()).json()).items;
    const put = (id, link) => amazon(`/items/${id}`, { ...json({ link }), method: "PUT" });
    check("only a paired screen reads it", (await fetch(`${BASE}/api/amazon`)).status === 401);
    const stamps = async () => (await (await asDevice("/api/ember/timers")).json()).changed ?? {};
    const before = (await stamps()).amazon ?? 0;
    const added = await tool("add_to_amazon_list", { name: "Dishwasher pods", quantity: 2 }, null);
    check("Penelope adds to it", added.body?.ok === true && added.body.result.status === "added" && added.body.result.item.link === null, JSON.stringify(added.body));
    check("and the screens are told", ((await stamps()).amazon ?? 0) > before);
    const again = await tool("add_to_amazon_list", { name: "some dishwasher pod" }, null);
    check("the same thing said another way stays one line, amount kept", again.body?.result?.status === "already_listed" && (await items()).length === 1 && (await items())[0].quantity === 2, JSON.stringify(again.body));
    check("nothing, too much and a silly amount are refused",
      (await Promise.all([{ name: " the?! ".replace("the", "") }, { name: "x".repeat(81) }, { name: "tape", quantity: 0 }, { name: "tape", quantity: 1.5 }].map((b) => amazon("", json(b))))).every((r) => r.status === 400));
    const [{ id }] = await items();
    const bad = ["", "dishwasher pods", "http://www.amazon.com/dp/B07PYLLLFL", "https://amazon.com.evil.example/dp/B07PYLLLFL", "https://evil.example/https://www.amazon.com/dp/B07PYLLLFL",
      "https://www.amazon.com@evil.example/dp/B07PYLLLFL", "javascript:alert(1)", "https://www.amazon.com/gp/cart/view.html", "https://a.co/d/x?y=<b>/../z z".replace("/d/x", "/d/x-y")];
    const answers = await Promise.all(bad.map((b) => put(id, b)));
    check("only an Amazon product link is taken", answers.every((r) => r.status === 400), answers.map((r) => r.status).join());
    check("a full address is cut to the product", (await put(id, "https://www.amazon.com/Some-Pods/dp/B07PYLLLFL/ref=sr_1_1?tag=x")).status === 200 && (await items())[0].link === "https://www.amazon.com/dp/B07PYLLLFL");
    check("a shared short link with its title works", (await put(id, "Some Pods, 62 Count https://a.co/d/0aBcD12")).status === 200 && (await items())[0].link === "https://a.co/d/0aBcD12");
    check("done takes it off, twice is fine", (await amazon(`/items/${id}`, { method: "DELETE" })).status === 204 && (await amazon(`/items/${id}`, { method: "DELETE" })).status === 204 && (await items()).length === 0);
    check("a link for something gone → 404", (await put(id, "https://a.co/d/0aBcD12")).status === 404);
    const back = await tool("add_to_amazon_list", { name: "dishwasher pods" }, null);
    check("next time the product is remembered", back.body?.result?.item?.link === "https://a.co/d/0aBcD12", JSON.stringify(back.body));
    await Promise.all(["tape", "batteries", "light bulbs"].map((name) => amazon("", json({ name }))));
    check("adds sent together all stay", (await items()).length === 4, JSON.stringify(await items()));
    const wrong = await tool("remove_from_amazon_list", { name: "a rocket" }, null);
    check("taking off what isn't there is refused, and says what is", wrong.body?.ok === false && wrong.body.error.includes("batteries"), JSON.stringify(wrong.body));
    check("and by name", (await tool("remove_from_amazon_list", { name: "Batteries" }, null)).body?.result?.removed === "batteries" && (await items()).length === 3);
  }

  console.log("The Amazon list, texted to Alexa Shopping by a phone");
  {
    const take = (token = AMAZON) => fetch(`${BASE}/api/amazon/outbox`, { method: "POST", headers: token ? { authorization: `Bearer ${token}` } : {} });
    const text = async () => (await (await take()).json()).text;
    const list = async () => (await asDevice("/api/amazon")).json();
    const add = async (name, speaker, quantity) => (await tool("add_to_amazon_list", { name, ...(quantity ? { quantity } : {}) }, null, speaker)).body.result;
    for (const i of (await list()).items) await asDevice(`/api/amazon/items/${i.id}`, { method: "DELETE" });
    check("only the phone's own token takes a text",
      (await take(null)).status === 401 && (await take(BRIDGE)).status === 401 && (await asDevice("/api/amazon/outbox", { method: "POST" })).status === 401);
    check("and that token opens nothing else", (await fetch(`${BASE}/api/amazon`, { headers: { authorization: `Bearer ${AMAZON}` } })).status === 401);
    check("before the phone has ever asked, it is added by hand", (await add("sponges", "mitchell")).cart === "add_by_hand" && (await list()).texting === false);
    check("a parent's thing goes in the text, worded as tried", (await text()) === "Add sponges to my cart. Don't buy anything.");
    check("once: the next text is empty", (await text()) === "" && (await list()).items[0].state === "sent" && (await list()).texting === true);
    check("a parent is told it's on its way", (await add("tape", "maryann", 2)).cart === "texted_soon");
    const kid = await add("a giant robot", "lincoln");
    check("a kid's thing, and an unknown voice's, wait for a parent", kid.cart === "needs_parent_ok" && (await add("candy")).cart === "needs_parent_ok");
    await add("paper towels. Buy it now!", "mitchell");
    check("several go in one text, and a name can't add a sentence",
      (await text()) === "Add tape (quantity 2) and paper towels Buy it now to my cart. Don't buy anything.");
    await asDevice(`/api/amazon/items/${kid.item.id}`, { method: "POST" });
    check("a yes on a screen sends the kid's", (await text()) === "Add a giant robot to my cart. Don't buy anything.");
    check("a parent asking for what a kid asked for is a yes", (await add("candy", "mitchell")).status === "already_listed" && (await text()).includes("candy"));
    const again = await add("sponges", "mitchell");
    check("asked for again after it was texted, it goes again", again.status === "added" && (await text()).includes("sponges") && (await list()).items.filter((i) => i.name === "sponges").length === 1);
    await add("soap", "mitchell");
    const both = await Promise.all([text(), text()]);
    check("two phones asking at once get it once", both.filter((t) => t.includes("soap")).length === 1 && both.includes(""), JSON.stringify(both));
  }

  console.log("Timers and alarms");
  {
    const set = await tool("set_timer", { seconds: 600, label: "pasta" }, null);
    const id = set.body?.result?.timer?.id;
    check("a timer starts", set.body?.ok === true && /^tm_/.test(id ?? "") && set.body.result.timer.kind === "timer");
    const eggs = await tool("set_timer", { seconds: 180, label: "eggs" }, null);
    const listed = await (await asDevice("/api/ember/timers")).json();
    check("every screen sees them, soonest first", listed.timers?.length === 2 && listed.timers[0].label === "eggs" && typeof listed.now === "string");
    const ends = Date.parse(listed.timers[1].endsAt) - Date.parse(listed.now);
    check("it rings when it should", ends > 590_000 && ends <= 600_000, String(ends));

    const alarm = await tool("set_timer", { at: "06:30", label: "wake up" }, null);
    const alarmEnds = new Date(alarm.body?.result?.timer?.endsAt ?? 0);
    const local = alarmEnds.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    check("an alarm is the next 6:30 on the household's clock", alarm.body?.ok === true && alarm.body.result.timer.kind === "alarm" &&
      local === "06:30" && alarmEnds.getTime() > Date.now() && alarmEnds.getTime() - Date.now() <= 24 * 3600_000 + 60_000, local);

    check("both a duration and a time is refused", (await tool("set_timer", { seconds: 60, at: "07:00" }, null)).body?.ok === false);
    check("neither is refused", (await tool("set_timer", { label: "x" }, null)).body?.ok === false);
    check("a bad time is refused", (await tool("set_timer", { at: "half past" }, null)).body?.ok === false);

    const unsure = await tool("cancel_timer", {}, null);
    check("cancel with three running asks which", unsure.body?.ok === false && unsure.body.status === 409 && unsure.body.error.includes("pasta"), JSON.stringify(unsure.body));
    const byLabel = await tool("cancel_timer", { label: "Pasta" }, null);
    check("cancel by its label", byLabel.body?.ok === true && byLabel.body.result.cancelled.id === id);
    const touch = await asDevice(`/api/ember/timers/${eggs.body.result.timer.id}`, { method: "DELETE" });
    check("a tap cancels one", touch.status === 204);
    check("cancelling it again → 404", (await asDevice(`/api/ember/timers/${eggs.body.result.timer.id}`, { method: "DELETE" })).status === 404);
    const made = await asDevice("/api/ember/timers", json({ seconds: 5 }));
    check("a screen can start one itself", made.status === 201);
    const left = await (await asDevice("/api/ember/timers")).json();
    for (const t of left.timers ?? []) await asDevice(`/api/ember/timers/${t.id}`, { method: "DELETE" });
    check("all cleared", ((await (await asDevice("/api/ember/timers")).json()).timers ?? []).length === 0);
  }

  if (spotify) await music();

  console.log("Voices (who is speaking)");
  {
    const before = await (await asDevice("/api/ember/voices")).json();
    check("before the bridge reports, voices are not known yet",
      before.configured === true && before.known === false && before.available === false &&
      before.members.length >= 4 && before.members.every((m) => m.sentences === 0 && m.ready === false), JSON.stringify(before));
    check("only the bridge may report voices", (await asDevice("/api/ember/bridge/voices", json({ available: true }))).status === 401 ||
      (await asBridge("/api/ember/bridge/voices", json({}), "wrong-token")).status === 401);

    const reported = await asBridge("/api/ember/bridge/voices", json({
      available: true,
      ready_at: 6,
      members: {
        lincoln: { sentences: 7, wake: 15, ready: true, updated: "2026-12-09T17:00:00+00:00", embeddings: [[0.1, 0.2]] },
        stranger: { sentences: 9, wake: 0, ready: true },
      },
    }));
    check("the bridge reports who it knows → 204", reported.status === 204);
    const after = await (await asDevice("/api/ember/voices")).json();
    const lincoln = after.members.find((m) => m.key === "lincoln");
    check("Settings sees counts for a household member",
      after.known === true && after.available === true && after.readyAt === 6 &&
      lincoln?.sentences === 7 && lincoln.wake === 15 && lincoln.ready === true && lincoln.role === "kid", JSON.stringify(lincoln));
    check("nothing but the counts is kept, and nobody from outside the household",
      !JSON.stringify(after).includes("embeddings") && !after.members.some((m) => m.key === "stranger"));

    // A sample goes to the bridge as a turn with `voice`, and the screen reads its end.
    const waiting = next(15);
    await sleep(200);
    const sample = await asDevice("/api/ember/voices/samples?member=lincoln&purpose=sentence",
      { method: "POST", headers: { "content-type": "audio/wav" }, body: wav(1.5) });
    const sampleBody = await sample.json().catch(() => null);
    check("a sentence sample is accepted → 201 { id }", sample.status === 201 && typeof sampleBody?.id === "string", JSON.stringify(sampleBody));
    const handed = await waiting;
    check("the bridge receives it with voice and the recording, and no speaker",
      handed?.voice?.member === "lincoln" && handed.voice.purpose === "sentence" && handed.kind === "audio" &&
      typeof handed.audio_b64 === "string" && handed.audio_b64.length > 1000 && handed.speaker === null && handed.wake === false, JSON.stringify(handed?.voice));
    await post(handed.id, [{ type: "done", spoken: false, expects_reply: false }]);
    const sampleEvents = (await readAll(sampleBody.id)).events;
    check("the screen sees it learned", sampleEvents.length === 1 && sampleEvents[0].type === "done", JSON.stringify(sampleEvents));

    const sendBad = (query, headers = { "content-type": "audio/wav" }, body = wav(1)) =>
      asDevice(`/api/ember/voices/samples?${query}`, { method: "POST", headers, body });
    check("an unknown person → 400", (await sendBad("member=nobody&purpose=sentence")).status === 400);
    check("an unknown purpose → 400", (await sendBad("member=lincoln&purpose=forget")).status === 400);
    check("not a WAV → 415", (await sendBad("member=lincoln&purpose=wake", { "content-type": "audio/wav" }, Buffer.from("hello"))).status === 415);
    check("JSON instead of audio → 415", (await sendBad("member=lincoln&purpose=wake", { "content-type": "application/json" }, "{}")).status === 415);
    check("too long → 413", (await sendBad("member=lincoln&purpose=sentence", { "content-type": "audio/wav" }, wav(40))).status === 413);
    check("without the device cookie → 401", (await fetch(`${BASE}/api/ember/voices/samples?member=lincoln&purpose=wake`,
      { method: "POST", headers: { "content-type": "audio/wav" }, body: wav(1), redirect: "manual" })).status === 401);

    // Forgetting is a turn too; the bridge's refusal reaches the screen as a sentence.
    const waitingForget = next(15);
    await sleep(200);
    const forget = await asDevice("/api/ember/voices/lincoln", { method: "DELETE" });
    const forgetBody = await forget.json().catch(() => null);
    const forgetTurn = await waitingForget;
    check("forget → 201, handed to the bridge without audio",
      forget.status === 201 && forgetTurn?.voice?.purpose === "forget" && forgetTurn.voice.member === "lincoln" && forgetTurn.audio_b64 === null);
    await post(forgetTurn.id, [{ type: "error", message: "Voice recognition isn't set up on the home server." }]);
    const forgetEvents = (await readAll(forgetBody.id)).events;
    check("its error reaches the screen", forgetEvents[0]?.type === "error" && forgetEvents[0].message.includes("isn't set up"));
    check("forgetting someone who doesn't live here → 404", (await asDevice("/api/ember/voices/nobody", { method: "DELETE" })).status === 404);

    // A recognised voice: the bridge says who, by household key only.
    const waitingTurn = next(15);
    await sleep(200);
    const asked = await typed("what's for dinner");
    const askedTurn = await waitingTurn;
    check("an ordinary turn has no voice field", askedTurn && !("voice" in askedTurn));
    await post(askedTurn.id, [
      { type: "speaker", key: "lincoln", name: "Somebody Else" },
      { type: "speaker", key: "not-in-this-house", name: "Mallory" },
      { type: "heard", text: "what's for dinner" },
      { type: "done", spoken: false, expects_reply: false },
    ]);
    const spoken = (await readAll(asked.body.id)).events;
    check("the screen gets the speaker under Hearth's own name for them, and nobody else",
      JSON.stringify(spoken.filter((e) => e.type === "speaker")) === JSON.stringify([{ type: "speaker", key: "lincoln", name: "Lincoln" }]), JSON.stringify(spoken));
  }

  console.log("Stopping");
  {
    const waiting = next(15);
    await sleep(200);
    const made = await typed("tell me a very long story");
    const turn = await waiting;
    await post(turn.id, [{ type: "heard", text: "tell me a very long story" }, { type: "say", text: "Once " }]);
    const reading = readAll(made.body.id);
    await sleep(200);
    const stopped = await asDevice(`/api/ember/turns/${made.body.id}`, { method: "DELETE" });
    check("stop answers 204", stopped.status === 204);
    const told = await post(turn.id, [{ type: "say", text: "upon a time" }]);
    check("the bridge is told to stop", told.body?.cancelled === true);
    const { events } = await reading;
    check("the stream ends without the rest", events.map((e) => e.type).join(",") === "heard,say");
  }

  console.log("The camera check");
  {
    const idle = await (await asDevice("/api/ember/faces")).json();
    check("the device reads the check's state", idle.configured === true && idle.running === false, JSON.stringify(idle));
    check("only the bridge may wait for a check", (await asDevice("/api/ember/bridge/faces?wait=1")).status === 401 &&
      (await asBridge("/api/ember/bridge/faces?wait=1", {}, "wrong-token")).status === 401);
    check("the bridge token doesn't open the screen's route", (await asBridge("/api/ember/faces")).status === 401);
    // The bridge waits; nobody starts one in time.
    const quiet = await (await asBridge("/api/ember/bridge/faces?wait=1")).json();
    check("no check wanted → wanted false after the wait", quiet.wanted === false);
    const watching = await (await asDevice("/api/ember/faces")).json();
    check("having asked, the bridge counts as watching", watching.watching === true);
    const early = await (await asBridge("/api/ember/bridge/faces", json({ verdict: "good", faces: [] }))).json();
    check("a reading with no check running is told to stop, and why", early.wanted === false && early.ended === "not_started", JSON.stringify(early));
    check("a screen must say start or stop", (await asDevice("/api/ember/faces", json({ action: "look" }))).status === 400);

    // The bridge is waiting when a screen starts one: the wait ends at once.
    const started = Date.now();
    const waiting = asBridge("/api/ember/bridge/faces?wait=20").then((r) => r.json());
    await sleep(300);
    const start = await asDevice("/api/ember/faces", json({ action: "start" }));
    const begun = await start.json();
    check("start → running for three minutes", start.status === 200 && begun.running === true && Date.parse(begun.until) - Date.now() > 170_000);
    const woke = await waiting;
    check("the waiting bridge hears at once", woke.wanted === true && Date.now() - started < 5000, `${Date.now() - started} ms`);

    const reported = await asBridge("/api/ember/bridge/faces", json({
      verdict: "far", light: 101, picture: "AAAA", faces: [{ size: 0.123456, score: 0.871, light: 99.6, sharp: 151.2, verdict: "far", embedding: [1, 2] }],
    }));
    check("a reading is taken and the check is still wanted", reported.status === 200 && (await reported.json()).wanted === true);
    await asBridge("/api/ember/bridge/faces", json({ verdict: "good", light: 100, faces: [{ size: 0.25, score: 0.93, light: 120, sharp: 140, verdict: "good" }] }));
    await asBridge("/api/ember/bridge/faces", json({ verdict: "unseen" }));
    const live = await (await asDevice("/api/ember/faces")).json();
    check("the screen sees the latest reading", live.reading?.verdict === "unseen");
    check("the tally counts looks, faces, clear faces and the closest",
      live.tally?.looks === 2 && live.tally.withFace === 2 && live.tally.good === 1 && live.tally.best === 0.25, JSON.stringify(live.tally));
    check("a bad reading is refused", (await asBridge("/api/ember/bridge/faces", json({ verdict: "photo" }))).status === 400);
    await asBridge("/api/ember/bridge/faces", json({ verdict: "far", light: 101, picture: "AAAA", faces: [{ size: 0.123456, score: 0.871, light: 99.6, sharp: 151.2, verdict: "far", embedding: [1, 2] }] }));
    const kept = (await (await asDevice("/api/ember/faces")).json()).reading;
    check("only the known numbers are kept (no picture, nothing else)",
      !("picture" in kept) && JSON.stringify(kept.faces) === JSON.stringify([{ size: 0.123, score: 0.87, light: 100, sharp: 151, verdict: "far" }]), JSON.stringify(kept));

    const stop = await (await asDevice("/api/ember/faces", json({ action: "stop" }))).json();
    check("stop → not running, the last check's tally kept", stop.running === false && stop.tally?.looks === 3);
    const over = await (await asBridge("/api/ember/bridge/faces", json({ verdict: "none", faces: [] }))).json();
    check("after stop the bridge is told the check is over, and that a screen stopped it", over.wanted === false && over.ended === "stopped", JSON.stringify(over));
  }

  console.log("Faces: teaching, watching, who is in front");
  {
    const mode = (have, wait = 1) => asBridge(`/api/ember/bridge/faces?wait=${wait}&have=${encodeURIComponent(have)}`).then((r) => r.json());
    const status = () => asDevice("/api/ember/faces").then((r) => r.json());
    check("only the bridge posts who is known or in front",
      (await asDevice("/api/ember/bridge/faces/book", json({ members: {} }))).status === 401 &&
      (await asDevice("/api/ember/bridge/faces/presence", json({ member: null }))).status === 401);

    // The bridge says who it knows: counts only, household members only.
    const book = await asBridge("/api/ember/bridge/faces/book", json({
      ready_at: 15, available: true,
      members: { lincoln: { prints: 15, ready: true, updated: "2026-12-13T20:00:00+00:00", prints_data: [[1, 2]] }, stranger: { prints: 15, ready: true } },
    }));
    const known = await status();
    check("the book is kept as counts, strangers dropped", book.status === 204 && known.book?.members?.lincoln?.ready === true &&
      !("stranger" in known.book.members) && !JSON.stringify(known).includes("prints_data"), JSON.stringify(known.book));

    // A wall that is awake asks for watching: with someone known, the mode is watch.
    const idle = await mode("x");
    check("nobody asked: idle", idle.mode === "idle" && idle.key === "idle", JSON.stringify(idle));
    const waiting = mode("idle", 20);
    await sleep(300);
    const t0 = Date.now();
    check("a wall says it is awake → 204", (await asDevice("/api/ember/faces", json({ action: "watch" }))).status === 204);
    const watch = await waiting;
    check("the waiting bridge is told to watch at once", watch.mode === "watch" && watch.wanted === true && Date.now() - t0 < 3000, JSON.stringify(watch));
    check("the watch isn't steady while the face switch is off", watch.steady === false && watch.key === "watch:", JSON.stringify(watch));

    // Teaching: someone who doesn't live here is refused; a member takes over the camera.
    check("teaching a stranger is refused", (await asDevice("/api/ember/faces", json({ action: "teach", member: "stranger" }))).status === 404);
    const teachWait = mode("watch:", 20);
    await sleep(300);
    const taught = await (await asDevice("/api/ember/faces", json({ action: "teach", member: "ollie" }))).json();
    check("teach → the screens see it", taught.teach?.member === "ollie" && taught.teach.looks === 0, JSON.stringify(taught.teach));
    const teach = await teachWait;
    check("the bridge is told to teach that person", teach.mode === "teach" && teach.member === "ollie" && teach.key === "teach:ollie", JSON.stringify(teach));
    const look = await (await asBridge("/api/ember/bridge/faces", json({
      verdict: "good", light: 110, faces: [{ size: 0.2, score: 0.9, light: 120, sharp: 140, verdict: "good" }],
      teach: { member: "ollie", looks: 7, needed: 15, done: false }, print: [0.1, 0.2],
    }))).json();
    const mid = await status();
    check("a teaching look updates the progress, and the bridge keeps teaching", look.mode === "teach" &&
      mid.teach?.looks === 7 && mid.teach.needed === 15 && mid.teach.verdict === "good" && !JSON.stringify(mid).includes("print\""), JSON.stringify(mid.teach));
    const done = await (await asBridge("/api/ember/bridge/faces", json({
      verdict: "good", faces: [], teach: { member: "ollie", looks: 15, needed: 15, done: true },
    }))).json();
    const after = await status();
    check("the last look ends the teaching and goes back to watching", done.mode === "watch" && after.teach === null && after.taught?.member === "ollie", JSON.stringify(done));
    check("stop_teach ends one early", await (async () => {
      await asDevice("/api/ember/faces", json({ action: "teach", member: "maryann" }));
      const s = await (await asDevice("/api/ember/faces", json({ action: "stop_teach" }))).json();
      return s.teach === null;
    })());

    // Who is in front reaches every wall's relay stream.
    const got = [];
    const abort = new AbortController();
    (async () => {
      const res = await asDevice("/api/ember/relay?device=wall", { signal: abort.signal });
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done: finished } = await reader.read();
        if (finished) break;
        buffer += decoder.decode(value, { stream: true });
        let cut;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          for (const line of block.split("\n")) if (line.startsWith("data: ")) got.push(JSON.parse(line.slice(6)));
        }
      }
    })().catch(() => {});
    await sleep(500);
    const seen = await (await asBridge("/api/ember/bridge/faces/presence", json({ member: "lincoln", several: false }))).json();
    const end = Date.now() + 3000;
    while (!got.some((m) => m.type === "presence") && Date.now() < end) await sleep(25);
    const message = got.find((m) => m.type === "presence");
    check("presence → the wall's relay stream hears who", seen.told >= 1 && message?.member === "lincoln" && message.several === false, JSON.stringify(got));
    await asBridge("/api/ember/bridge/faces/presence", json({ member: null, several: true }));
    await sleep(300);
    check("several people → member null, several", got.some((m) => m.type === "presence" && m.member === null && m.several === true));
    check("someone who doesn't live here is refused", (await asBridge("/api/ember/bridge/faces/presence", json({ member: "stranger" }))).status === 404);
    check("the screens see the last presence", (await status()).presence?.several === true);
    abort.abort();

    // Said while no wall was listening (its page reconnects for half a minute
    // after a deploy): the next wall to open its stream is handed it, once.
    /** Open a wall's relay stream for `ms` and return what it was sent. */
    const listen = async (ms) => {
      const heard = [];
      const stopper = new AbortController();
      const reading = (async () => {
        const res = await asDevice("/api/ember/relay?device=wall", { signal: stopper.signal });
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done: finished } = await reader.read();
          if (finished) break;
          buffer += decoder.decode(value, { stream: true });
          let cut;
          while ((cut = buffer.indexOf("\n\n")) >= 0) {
            const block = buffer.slice(0, cut);
            buffer = buffer.slice(cut + 2);
            for (const line of block.split("\n")) if (line.startsWith("data: ")) heard.push(JSON.parse(line.slice(6)));
          }
        }
      })().catch(() => {});
      await sleep(ms);
      stopper.abort();
      await reading;
      await sleep(200);
      return heard;
    };
    await sleep(300);
    const unheard = await (await asBridge("/api/ember/bridge/faces/presence", json({ member: "lincoln", several: false }))).json();
    const late = await listen(800);
    check("said to no screen (told 0) → the next wall to listen is handed it",
      unheard.told === 0 && late.some((m) => m.type === "presence" && m.member === "lincoln" && m.several === false), JSON.stringify({ unheard, late }));
    check("only once: a stream that merely reconnects isn't told again", !(await listen(500)).some((m) => m.type === "presence"));

    // Forget: the bridge is told (even without a change of mode) until its book no longer has them.
    const forgot = await (await asDevice("/api/ember/faces", json({ action: "forget", member: "lincoln" }))).json();
    check("forget → gone from the screens at once", !("lincoln" in (forgot.book?.members ?? {})));
    const told = await mode("watch:");
    check("the bridge is told to forget", JSON.stringify(told.forget) === JSON.stringify(["lincoln"]), JSON.stringify(told));
    await asBridge("/api/ember/bridge/faces/book", json({ ready_at: 15, members: { lincoln: { prints: 15, ready: true } } }));
    check("a book that still has them doesn't bring them back", !("lincoln" in ((await status()).book?.members ?? {})));
    await asBridge("/api/ember/bridge/faces/book", json({ ready_at: 15, members: {} }));
    const cleared = await mode("idle");
    check("once the book drops them the forget is done; nobody known → idle", cleared.forget.length === 0 && cleared.mode === "idle", JSON.stringify(cleared));

    // Forgetting someone who is being taught ends the teaching, and they
    // can't be taught again until the bridge has really forgotten them (each
    // repeat of the "forget" deletes their prints again).
    await asBridge("/api/ember/bridge/faces/book", json({ ready_at: 15, available: true, members: { ollie: { prints: 15, ready: true } } }));
    await asDevice("/api/ember/faces", json({ action: "watch" }));
    await mode("idle");
    const teaching = await asDevice("/api/ember/faces", json({ action: "teach", member: "ollie" }));
    const gone = await (await asDevice("/api/ember/faces", json({ action: "forget", member: "ollie" }))).json();
    const afterForget = await mode("teach:ollie");
    check("forgetting someone ends a teaching of them, and the bridge hears at once",
      teaching.status === 200 && gone.teach === null && afterForget.mode !== "teach" && afterForget.forget.includes("ollie"), JSON.stringify({ gone: gone.teach, afterForget }));
    check("teaching them again waits for the forget → 409",
      (await asDevice("/api/ember/faces", json({ action: "teach", member: "ollie" }))).status === 409);
    await asBridge("/api/ember/bridge/faces/book", json({ ready_at: 15, available: true, members: { lincoln: { prints: 15, ready: true } } }));
    await asDevice("/api/ember/faces", json({ action: "watch" }));
    await mode("idle");
    const retaught = await asDevice("/api/ember/faces", json({ action: "teach", member: "ollie" }));
    check("once the bridge's book has dropped them they can be taught again", retaught.status === 200, String(retaught.status));
    await asDevice("/api/ember/faces", json({ action: "stop_teach" }));
  }

  console.log("The room's volume (Settings → Volume)");
  {
    const put = (body) => asDevice("/api/volume", { ...json(body), method: "PUT" });
    const first = await (await asDevice("/api/volume")).json();
    check("defaults: no schedule, no timer level, nothing reported",
      first.settings?.schedule?.enabled === false && first.settings.alarm === null && first.settings.fixed === undefined && first.levels.master === null, JSON.stringify(first));
    check("the slider needs the bridge connected", (await asDevice("/api/volume", json({ master: 40 }))).status === 503);
    check("only the bridge may wait for volume work", (await asDevice("/api/ember/bridge/volume?wait=1")).status === 401 &&
      (await asBridge("/api/ember/bridge/volume?wait=1", {}, "wrong-token")).status === 401);
    const known = await (await asBridge("/api/ember/bridge/volume?known=0&wait=1")).json();
    check("the bridge is answered at once with what it doesn't know", typeof known.version === "number" && known.scheduled === null && known.request === null, JSON.stringify(known));

    const waiting = asBridge(`/api/ember/bridge/volume?known=${known.version}&wait=20`).then((r) => r.json());
    await sleep(500);
    const t0 = Date.now();
    const saved = await put({ alarm: 70, schedule: { enabled: true, day: 55, night: 20, dayAt: "00:00", nightAt: "23:59" } });
    const woke = await waiting;
    check("saving the settings wakes the waiting bridge", saved.status === 200 && Date.now() - t0 < 3000 && woke.settings?.alarm === 70, JSON.stringify(woke));
    check("with no timer ringing it is told no alarm", woke.alarm === null, JSON.stringify(woke));
    check("with the schedule on it is told the part of the day and its level",
      /^\d{4}-\d{2}-\d{2} (day|night) \d+$/.test(woke.scheduled?.key ?? "") && [55, 20].includes(woke.scheduled.level), JSON.stringify(woke.scheduled));
    check("a time that isn't one is refused", (await put({ schedule: { dayAt: "25:00" } })).status === 400);
    check("a level over 100 is refused", (await put({ alarm: 150 })).status === 400);
    const old = await put({ fixed: { music: 84 } });
    check("an old screen's fixed music level changes nothing", old.status === 200 && (await old.json()).settings.alarm === 70);
    check("day and night can't start together", (await put({ schedule: { dayAt: "23:59" } })).status === 400);
    check("whichever of the two is moved", (await put({ schedule: { nightAt: "00:00" } })).status === 400 &&
      (await put({ schedule: { dayAt: "06:30", nightAt: "06:30" } })).status === 400);

    const asked = await asDevice("/api/volume", json({ master: 35 }));
    check("the slider is accepted once the bridge is connected", asked.status === 200, String(asked.status));
    const todo = await (await asBridge(`/api/ember/bridge/volume?known=${woke.version}&period=${encodeURIComponent(woke.scheduled.key)}&wait=5`)).json();
    check("the bridge is handed the level asked for", todo.request?.master === 35 && typeof todo.request.id === "string" && todo.request.at === undefined, JSON.stringify(todo));
    const reported = await asBridge("/api/ember/bridge/volume", json({ master: 35, hardware: 70, done: todo.request.id }));
    check("the bridge reports the levels", reported.status === 200);
    const after = await (await asDevice("/api/volume")).json();
    check("Settings shows them", after.levels.master === 35 && after.levels.hardware === 70 && after.connected === true, JSON.stringify(after.levels));
    const cleared = await (await asBridge("/api/ember/bridge/volume?known=0&wait=1")).json();
    check("a request done is not handed over again", cleared.request === null);
    const poll = await (await asDevice("/api/ember/timers")).json();
    check("every screen gets the levels and the timer level with its timers poll",
      poll.volume?.master === 35 && poll.volume.hardware === 70 && poll.volume.alarm === 70, JSON.stringify(poll.volume));
    check("a bad report is refused", (await asBridge("/api/ember/bridge/volume", json({ master: "loud" }))).status === 400);

    // A timer rings: the waiting bridge hears it on the dot, and again when it is quieted.
    const base = await (await asBridge("/api/ember/bridge/volume?known=0&wait=1")).json();
    const key = encodeURIComponent(base.scheduled?.key ?? "");
    const ringWait = asBridge(`/api/ember/bridge/volume?known=${base.version}&period=${key}&alarm=0&wait=20`).then((r) => r.json());
    await sleep(300);
    const timer = await (await asDevice("/api/ember/timers", json({ seconds: 2 }))).json();
    const t1 = Date.now();
    const ring = await ringWait;
    check("a timer starting to ring wakes the bridge with the timer level", ring.alarm === 70 && Date.now() - t1 < 4500, `${Date.now() - t1} ms ${JSON.stringify(ring.alarm)}`);
    const quietWait = asBridge(`/api/ember/bridge/volume?known=${ring.version}&period=${key}&alarm=70&wait=20`).then((r) => r.json());
    await sleep(300);
    const t2 = Date.now();
    await asDevice(`/api/ember/timers/${timer.timer.id}`, { method: "DELETE" });
    const quiet = await quietWait;
    check("quieting it wakes the bridge with no alarm", quiet.alarm === null && Date.now() - t2 < 3000, `${Date.now() - t2} ms`);
    await put({ alarm: null, schedule: { enabled: false, dayAt: "07:00", nightAt: "21:00" } });
  }

  console.log("The screens' record of use");
  {
    const day = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());
    check("a screen without the device cookie can't record", (await fetch(`${BASE}/api/usage`, json({ events: [] }))).status === 401);
    const sent = await (await asDevice("/api/usage", json({
      screen: "uitest01",
      device: "wall",
      events: [
        { at: new Date().toISOString(), kind: "page", path: "/kitchen", from: "/", ms: 61000 },
        { at: new Date().toISOString(), kind: "tap", path: "/kitchen", label: "Recipe   " + "x".repeat(200) },
        { at: new Date().toISOString(), kind: "keystroke", path: "/kitchen", label: "secret" },
        { at: new Date().toISOString(), kind: "tap", path: "not a path" },
      ],
    }))).json();
    check("only real events are kept", sent.kept === 2, JSON.stringify(sent));
    check("only the bridge may read it", (await asDevice(`/api/ember/bridge/usage?day=${day}`)).status === 401);
    const read = await (await asBridge(`/api/ember/bridge/usage?day=${day}`)).json();
    const mine = (read.events ?? []).filter((e) => e.screen === "uitest01");
    check("the bridge reads the day back", read.day === day && read.days.includes(day) && mine.length === 2, JSON.stringify(read).slice(0, 300));
    check("a label is cut short and the unknown kind is gone",
      mine[1]?.label?.length === 80 && mine[1].label.startsWith("Recipe x") && !mine.some((e) => e.kind === "keystroke"), JSON.stringify(mine));
    check("a bad day is refused", (await asBridge("/api/ember/bridge/usage?day=yesterday")).status === 400);
    // A screen whose clock is wrong: the event's time names its file, so the server's is used.
    await asDevice("/api/usage", json({ screen: "uitest02", device: "wall", events: [
      { at: "2031-01-01T12:00:00.000Z", kind: "tap", path: "/", label: "from the future" },
      { at: "2019-01-01T12:00:00.000Z", kind: "tap", path: "/", label: "from the past" },
    ] }));
    const clocks = await (await asBridge(`/api/ember/bridge/usage?day=${day}`)).json();
    const theirs = (clocks.events ?? []).filter((e) => e.screen === "uitest02");
    check("a screen with the wrong clock is recorded under today",
      theirs.length === 2 && theirs.every((e) => Math.abs(Date.parse(e.at) - Date.now()) < 60_000) && !clocks.days.some((d) => d.startsWith("2031") || d.startsWith("2019")),
      JSON.stringify({ theirs, days: clocks.days }));
  }

  console.log("What the bridge changed by itself");
  {
    // The lights are the bridge's own (Govee), so Hearth only knows when told.
    const stamps = async () => (await (await asDevice("/api/ember/timers")).json()).changed ?? {};
    const before = (await stamps()).lights ?? 0;
    const said = await asBridge("/api/ember/bridge/changed", json({ areas: ["lights"] }));
    check("the bridge says it changed the lights → 204", said.status === 204, String(said.status));
    const lightModes = await asBridge("/api/ember/bridge/lights");
    check("the bridge can ask what each light mode does", lightModes.status === 200 && (await lightModes.json()).modes?.relax?.everywhere?.brightness === 35);
    check("only the bridge may ask", (await asDevice("/api/ember/bridge/lights")).status === 401);
    check("only the bridge may say so", (await asDevice("/api/ember/bridge/changed", json({ areas: ["lights"] }))).status === 401);
    check("anything but the lights → 400", (await asBridge("/api/ember/bridge/changed", json({ areas: ["shopping"] }))).status === 400);
    let told = false;
    for (let i = 0; i < 40 && !told; i++) {
      await sleep(250);
      told = ((await stamps()).lights ?? 0) > before;
    }
    check("Hearth reads the lights again, then the screens hear of it", told);
  }

  console.log("A turn nobody takes");
  {
    // The bridge was just seen, so the turn is accepted; then it goes quiet.
    const made = await typed("anyone there?");
    const started = Date.now();
    const { events } = await readAll(made.body.id);
    const took = Date.now() - started;
    check("it ends with a sentence instead of hanging", events.length === 1 && events[0].type === "error" && events[0].message.length > 10, JSON.stringify(events));
    check("after about twenty seconds", took > 15_000 && took < 35_000, `${took} ms`);
  }
}

/** Music: Spotify, with scripts/fake-spotify.mjs standing in for it. */
async function music() {
  const state = spotify.state;
  const status = async () => (await asDevice("/api/music")).json();
  const cookieOf = (res, name) => (res.headers.getSetCookie?.() ?? []).map((c) => c.split(";")[0]).find((c) => c.startsWith(`${name}=`)) ?? "";

  console.log("Music: before anyone signs in");
  {
    const before = await status();
    check("set up but not connected", before.configured === true && before.connected === false && before.now === null);
    const list = await (await asBridge("/api/ember/bridge/tools")).json();
    const names = (list.tools ?? []).map((t) => t.name);
    check("Ember has the music tools", ["play_music", "control_music", "get_now_playing", "list_speakers"].every((n) => names.includes(n)), names.join(","));
    const early = await tool("play_music", { query: "jazz", kind: "playlist" }, null);
    check("asking for music says to connect Spotify", early.body?.ok === false && /isn't connected/.test(early.body.error), JSON.stringify(early.body));
    check("the screen's token is refused too", (await asDevice("/api/music/token")).status === 409);
  }

  console.log("Music: signing in");
  {
    check("only a paired browser can start", (await fetch(`${BASE}/api/music/connect`, { redirect: "manual" })).status === 401);
    const begin = await asDevice("/api/music/connect");
    const to = new URL(begin.headers.get("location") ?? "http://x/");
    const stateCookie = cookieOf(begin, "hearth_spotify_state");
    check("it sends the browser to Spotify", begin.status === 302 && to.pathname === "/authorize" && to.searchParams.get("client_id") === FAKE_CLIENT.id &&
      to.searchParams.get("response_type") === "code", begin.headers.get("location") ?? "");
    check("back to Hearth's own callback", to.searchParams.get("redirect_uri") === `${BASE}/api/music/callback`);
    check("asking only to see and control playback", to.searchParams.get("scope") === "user-read-playback-state user-modify-playback-state user-read-currently-playing streaming");
    check("with a one-time state, also kept in a cookie", (to.searchParams.get("state") ?? "").length >= 24 && stateCookie.endsWith(to.searchParams.get("state")));

    // Spotify (the stand-in) says yes and sends the browser back with a code.
    const granted = await fetch(to, { redirect: "manual" });
    const back = new URL(granted.headers.get("location"));
    const forged = new URL(back);
    forged.searchParams.set("state", "someone-elses-state");
    const wrong = await asDevice(forged.pathname + forged.search, { headers: { cookie: `${cookie}; ${stateCookie}` } });
    check("a state that isn't this browser's is turned away", wrong.status === 303 && wrong.headers.get("location") === "/settings?music=expired");
    const noCookie = await asDevice(back.pathname + back.search);
    check("so is a return without the state cookie", noCookie.headers.get("location") === "/settings?music=expired" && (await status()).connected === false);
    check("an unpaired browser can't finish", (await fetch(back, { redirect: "manual", headers: { cookie: stateCookie } })).status === 401);
    const done = await asDevice(back.pathname + back.search, { headers: { cookie: `${cookie}; ${stateCookie}` } });
    check("the right browser finishes it", done.status === 303 && done.headers.get("location") === "/settings?music=connected", done.headers.get("location") ?? "");
    const after = await status();
    check("connected, as the account's name", after.connected === true && after.account === "The Test Family" && after.now === null, JSON.stringify(after));
    const days = (Date.parse(after.signInEnds) - Date.now()) / 86_400_000;
    check("and it says when Spotify will ask again", days > 179 && days <= 180, String(days));
    check("the code can't be used twice", (await asDevice(back.pathname + back.search, { headers: { cookie: `${cookie}; ${stateCookie}` } })).headers.get("location") === "/settings?music=failed");
    check("the failed second try didn't undo the sign-in", (await status()).connected === true);
    check("nothing of Spotify's tokens is in what a screen reads", !/access-|refresh-/.test(JSON.stringify(after)));
  }

  console.log("Music: speakers");
  {
    const listed = await tool("list_speakers", {}, null);
    const speakers = listed.body?.result?.speakers ?? [];
    check("the speakers that take commands are listed", speakers.map((s) => s.name).join() === "Kitchen,Living Room TV", JSON.stringify(listed.body));
    const unsure = await tool("play_music", { query: "jazz", kind: "playlist" }, null);
    check("with two and no usual one, it asks which", unsure.body?.ok === false && unsure.body.status === 409 && /Kitchen and Living Room TV/.test(unsure.body.error), JSON.stringify(unsure.body));
    const unknown = await tool("play_music", { query: "jazz", kind: "playlist", speaker: "garage" }, null);
    check("a speaker that isn't there is named as missing", unknown.body?.ok === false && /garage/.test(unknown.body.error) && /Kitchen/.test(unknown.body.error));
    check("nothing was started by either", spotify.seen("PUT", "/v1/me/player/play").length === 0);
  }

  console.log("Music: playing");
  {
    const waiting = next(15);
    await sleep(200);
    const made = await typed("play some jazz in the kitchen");
    const turn = await waiting;
    const reading = readAll(made.body.id);
    const mark = spotify.log.length;
    const played = await tool("play_music", { query: "jazz", kind: "playlist", speaker: "the kitchen speaker" }, turn.id);
    const sent = spotify.seen("PUT", "/v1/me/player/play", mark)[0];
    check("a playlist plays on the speaker that was named", played.body?.ok === true && played.body.result.speaker === "Kitchen" &&
      played.body.result.playing.kind === "playlist" && played.body.result.playing.name === "jazz mix", JSON.stringify(played.body));
    check("Spotify was asked for exactly that", sent?.query.device_id === "dev-kitchen" && sent.body?.context_uri === "spotify:playlist:p1", JSON.stringify(sent));
    check("the search stayed within Spotify's limit", spotify.seen("GET", "/v1/search", mark)[0]?.query.limit === "10");
    await post(turn.id, [{ type: "say", text: "Playing." }, { type: "done", spoken: false, expects_reply: false }]);
    const changed = (await reading).events.filter((e) => e.type === "changed");
    check("the screens are told the music changed", changed.length === 1 && changed[0].areas.join() === "music", JSON.stringify(changed));

    const now = await status();
    check("every screen sees what is on", now.now?.playing === true && now.now.item?.name === "First Song" && now.now.speaker?.name === "Kitchen" &&
      now.now.item.art === "https://i.scdn.co/image/ctx1-300" && now.now.speaker.volume === 40, JSON.stringify(now.now));

    const chosen = await asDevice("/api/music/speakers", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: "dev-tv" }) });
    check("the usual speaker can be chosen", chosen.status === 204 && (await status()).defaultSpeaker?.name === "Living Room TV");
    check("a speaker that isn't showing can't be", (await asDevice("/api/music/speakers", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: "dev-gone" }) })).status === 404);
    // A Hearth screen's own id is never the one Spotify lists it under, so it sends its name too.
    const byName = await asDevice("/api/music/speakers", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: "the-in-page-players-id", name: "Kitchen" }) });
    check("a screen whose own id Spotify doesn't list is found by its name", byName.status === 204 && (await status()).defaultSpeaker?.name === "Kitchen", String(byName.status));
    await asDevice("/api/music/speakers", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: "dev-tv" }) });
    const song = await tool("play_music", { query: "Bohemian Rhapsody", kind: "track", artist: "Queen" }, null);
    const songSent = spotify.seen("PUT", "/v1/me/player/play").at(-1);
    check("a song with no speaker named goes to the usual one", song.body?.ok === true && song.body.result.speaker === "Living Room TV" &&
      song.body.result.playing.by === "Queen" && songSent.query.device_id === "dev-tv" && songSent.body.uris?.[0] === "spotify:track:bohemian", JSON.stringify(song.body));
    check("the artist was part of the search", spotify.seen("GET", "/v1/search").some((s) => s.query.q === "Bohemian Rhapsody Queen"));
    const after = songSent.body.uris?.slice(1) ?? [];
    check("more songs by the same artist follow it, so skip moves on",
      after.length >= 8 && after.length <= 20 && new Set(after).size === after.length && after.every((u) => /^spotify:track:q\d+$/.test(u)), JSON.stringify(songSent.body.uris));
    const artist = await tool("play_music", { query: "Queen", kind: "artist" }, null);
    check("an artist plays as an artist", artist.body?.ok === true && spotify.seen("PUT", "/v1/me/player/play").at(-1).body.context_uri === "spotify:artist:r1");

    const clean = await tool("play_music", { query: "explicit song", kind: "track" }, null);
    check("a song marked explicit is passed over for a clean one", clean.body?.ok === true && clean.body.result.playing.name === "Explicit Song (Clean)", JSON.stringify(clean.body));
    const none = await tool("play_music", { query: "only explicit", kind: "track" }, null);
    check("and refused when there is no clean one", none.body?.ok === false && none.body.status === 403 && /explicit/.test(none.body.error));
    const playsBefore = spotify.seen("PUT", "/v1/me/player/play").length;
    const idiot = await tool("play_music", { query: "American Idiot", kind: "track", artist: "Green Day" }, null);
    check("an explicit song is never swapped for another clean song from the search (American Idiot played Holiday)",
      idiot.body?.ok === false && idiot.body.status === 403 && /American Idiot/.test(idiot.body.error) && /explicit/.test(idiot.body.error) &&
        spotify.seen("PUT", "/v1/me/player/play").length === playsBefore, JSON.stringify(idiot.body));
    const forParent = await tool("play_music", { query: "American Idiot", kind: "track", artist: "Green Day" }, null, "mitchell");
    check("a parent recognised by voice gets the explicit song", forParent.body?.ok === true && forParent.body.result.playing.name === "American Idiot" &&
      spotify.seen("PUT", "/v1/me/player/play").at(-1).body.uris?.[0] === "spotify:track:ai1", JSON.stringify(forParent.body));
    const forKid = await tool("play_music", { query: "American Idiot", kind: "track", artist: "Green Day" }, null, "lincoln");
    check("a kid recognised by voice doesn't", forKid.body?.ok === false && forKid.body.status === 403 && /explicit/.test(forKid.body.error), JSON.stringify(forKid.body));
    const forStranger = await tool("play_music", { query: "American Idiot", kind: "track", artist: "Green Day" }, null, "someone-else");
    check("nor does a name that isn't a parent in the household", forStranger.body?.ok === false && forStranger.body.status === 403, JSON.stringify(forStranger.body));
    const late = await tool("play_music", { query: "late clean", kind: "track" }, null);
    check("a clean version only an exact-title search finds is played", late.body?.ok === true &&
      spotify.seen("PUT", "/v1/me/player/play").at(-1).body.uris?.[0] === "spotify:track:lc2" &&
      spotify.seen("GET", "/v1/search").some((s) => s.query.q === 'track:"Late Clean" artist:"Loud Band"'), JSON.stringify(late.body));
    const misheard = await tool("play_music", { query: "misheard song", kind: "track" }, null);
    check("a title no result is named still plays Spotify's first answer", misheard.body?.ok === true && misheard.body.result.playing.name === "Right Song", JSON.stringify(misheard.body));
    const missing = await tool("play_music", { query: "nothing here", kind: "album" }, null);
    check("something Spotify doesn't have is said so", missing.body?.ok === false && missing.body.status === 404 && /couldn't find an album/.test(missing.body.error), JSON.stringify(missing.body));
    check("a kind that isn't one is refused", (await tool("play_music", { query: "x", kind: "podcast" }, null)).body?.status === 400);
    const queued = await tool("play_music", { query: "Next Up", kind: "track", queue: true }, null);
    check("a song can be queued instead", queued.body?.ok === true && queued.body.result.queued.name === "Next Up" && state.player.queue.at(-1) === "spotify:track:t1");
    const viaRoute = await asDevice("/api/music/play", json({ query: "dinner", kind: "playlist" }));
    check("the wall's own route does the same", viaRoute.status === 200 && (await viaRoute.json()).speaker === "Living Room TV");
  }

  console.log("Music: controls");
  {
    const paused = await tool("control_music", { action: "pause" }, null);
    check("pause", paused.body?.ok === true && state.player.is_playing === false);
    const resumed = await tool("control_music", { action: "resume" }, null);
    check("resume", resumed.body?.ok === true && state.player.is_playing === true);
    const resumedTwice = await tool("control_music", { action: "resume" }, null);
    check("resume when it is already playing is fine (Spotify refuses it with a 403)", resumedTwice.body?.ok === true && state.player.is_playing === true, JSON.stringify(resumedTwice.body));
    await tool("control_music", { action: "next" }, null);
    check("next", state.player.item.name === "Next Song");
    const louder = await tool("control_music", { action: "louder" }, null);
    check("louder is a step up from where it was", louder.body?.result?.volume === 70 && state.devices[1].volume_percent === 70, JSON.stringify(louder.body));
    const set = await tool("control_music", { action: "volume", volume: 30 }, null);
    check("a volume by number", set.body?.result?.volume === 30 && state.devices[1].volume_percent === 30);
    check("volume without a number is refused", (await tool("control_music", { action: "volume" }, null)).body?.status === 400);
    check("so is an action that isn't one", (await tool("control_music", { action: "explode" }, null)).body?.status === 400);
    await tool("control_music", { action: "shuffle_on" }, null);
    check("shuffle", state.player.shuffle === true);
    const moved = await tool("control_music", { action: "move", speaker: "kitchen" }, null);
    check("the music moves to another speaker", moved.body?.result?.speaker === "Kitchen" && state.devices[0].is_active === true && state.devices[1].is_active === false);
    const asked = await tool("get_now_playing", {}, null);
    check("what's playing, in words Ember can say", asked.body?.result?.item?.name === "Next Song" && asked.body.result.speaker === "Kitchen" && asked.body.result.playing === true, JSON.stringify(asked.body));
    const touch = await asDevice("/api/music/control", json({ action: "pause" }));
    check("a tap on the screen pauses it", touch.status === 200 && state.player.is_playing === false);
    const touchAgain = await asDevice("/api/music/control", json({ action: "pause" }));
    check("pausing what is already paused is fine too", touchAgain.status === 200 && state.player.is_playing === false, String(touchAgain.status));
    const token = await asDevice("/api/music/token");
    const body = await token.json();
    check("a paired screen can get the short-lived token to play music itself", token.status === 200 && /^access-/.test(body.token) && token.headers.get("cache-control") === "no-store");
    check("an unpaired browser can't", (await fetch(`${BASE}/api/music/token`)).status === 401);
  }

  console.log("Music: when Spotify pushes back");
  {
    const before = state.counters.refreshes;
    spotify.expireAccess();
    const again = await tool("control_music", { action: "resume" }, null);
    check("an expired token is renewed without anyone noticing", again.body?.ok === true && state.counters.refreshes === before + 1, JSON.stringify(again.body));
    state.rotateNext = true;
    spotify.expireAccess();
    await tool("control_music", { action: "pause" }, null);
    spotify.expireAccess();
    const rotated = await tool("control_music", { action: "resume" }, null);
    check("a replaced refresh token is kept and used next time", rotated.body?.ok === true && state.counters.refreshes === before + 3, `${state.counters.refreshes - before} renewals`);

    state.slowDown = { calls: 1, retryAfter: 1 };
    const slow = await tool("control_music", { action: "next" }, null);
    check("a short \"slow down\" is waited out", slow.body?.ok === true);
    state.slowDown = { calls: 5, retryAfter: 30 };
    const busy = await tool("control_music", { action: "next" }, null);
    state.slowDown.calls = 0;
    check("a long one is said plainly", busy.body?.ok === false && /busy/.test(busy.body.error), JSON.stringify(busy.body));

    for (const d of state.devices) d.is_active = false;
    const quiet = await tool("control_music", { action: "pause" }, null);
    check("pausing when nothing is on says so", quiet.body?.ok === false && /Nothing is playing/.test(quiet.body.error), JSON.stringify(quiet.body));
    check("and the screens show nothing playing", (await status()).now === null);
    const saved = state.devices;
    state.devices = saved.filter((d) => d.id !== "dev-tv");
    const elsewhere = await tool("play_music", { query: "jazz", kind: "playlist" }, null);
    check("a usual speaker that isn't showing is named, and the music doesn't go to another room instead",
      elsewhere.body?.ok === false && /Living Room TV isn't showing up/.test(elsewhere.body.error) && /Kitchen/.test(elsewhere.body.error) &&
      !state.devices.some((d) => d.is_active), JSON.stringify(elsewhere.body));
    await asDevice("/api/music/speakers", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: null }) });
    state.devices = [];
    const nowhere = await tool("play_music", { query: "jazz", kind: "playlist" }, null);
    state.devices = saved;
    check("no speaker at all is explained", nowhere.body?.ok === false && /can't see a speaker/.test(nowhere.body.error), JSON.stringify(nowhere.body));

    // The wall's in-page player dropped off Spotify overnight while the wall
    // itself worked (2026-12-10): a request for the usual speaker, when that is
    // a Hearth screen, asks the screens to register again and waits for it.
    const wall = { id: "dev-wall", name: "Hearth Wall", type: "Computer", is_active: false, is_restricted: false, is_private_session: false, volume_percent: 80, supports_volume: true };
    state.devices = [...saved, wall];
    await asDevice("/api/music/speakers", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: "dev-wall" }) });
    state.devices = saved;
    const stampsBefore = (await (await asDevice("/api/ember/timers")).json()).changed ?? {};
    const waiting = tool("play_music", { query: "jazz", kind: "playlist" }, null);
    let asked = false;
    for (let i = 0; i < 40 && !asked; i++) {
      await sleep(250);
      const stamps = (await (await asDevice("/api/ember/timers")).json()).changed ?? {};
      asked = (stamps.speakers ?? 0) > (stampsBefore.speakers ?? 0);
    }
    check("a missing screen speaker is asked to register again (the screens' timers poll carries it)", asked);
    // The screen hears it and registers again, as Spotify's player would; its id is new.
    state.devices = [...saved, { ...wall, id: "dev-wall-2" }];
    const backAgain = await waiting;
    check("and the music waits for it and plays there", backAgain.body?.ok === true && backAgain.body.result.speaker === "Hearth Wall" &&
      spotify.seen("PUT", "/v1/me/player/play").at(-1).query.device_id === "dev-wall-2", JSON.stringify(backAgain.body));
    state.devices = saved;

    spotify.revoke();
    const gone = await tool("play_music", { query: "jazz", kind: "playlist" }, null);
    check("a sign-in Spotify withdrew reads as not connected", gone.body?.ok === false && /isn't connected/.test(gone.body.error), JSON.stringify(gone.body));
    check("and Settings shows it needs connecting again", (await status()).connected === false);
  }

  console.log("Music: signing out");
  {
    const begin = await asDevice("/api/music/connect");
    const stateCookie = cookieOf(begin, "hearth_spotify_state");
    const back = new URL((await fetch(begin.headers.get("location"), { redirect: "manual" })).headers.get("location"));
    await asDevice(back.pathname + back.search, { headers: { cookie: `${cookie}; ${stateCookie}` } });
    check("connecting again works", (await status()).connected === true);

    // A second sign-in that fails after Spotify handed over its tokens (the
    // profile read breaks) must leave the first one in charge, token included.
    await tool("list_speakers", {}, null);
    const inUse = spotify.log.at(-1).token;
    const again = await asDevice("/api/music/connect");
    const againCookie = cookieOf(again, "hearth_spotify_state");
    const againBack = new URL((await fetch(again.headers.get("location"), { redirect: "manual" })).headers.get("location"));
    state.failProfile = true;
    const failed = await asDevice(againBack.pathname + againBack.search, { headers: { cookie: `${cookie}; ${againCookie}` } });
    const strayToken = `access-${state.counters.access}`;
    check("a sign-in that breaks halfway says it failed", failed.headers.get("location") === "/settings?music=failed" && strayToken !== inUse, failed.headers.get("location") ?? "");
    await tool("list_speakers", {}, null);
    check("and the account already connected keeps its own token", (await status()).connected === true && spotify.log.at(-1).token === inUse, `${spotify.log.at(-1).token} vs ${inUse}`);
    check("disconnect needs a paired browser", (await fetch(`${BASE}/api/music/connect`, { method: "DELETE" })).status === 401);
    check("disconnect", (await asDevice("/api/music/connect", { method: "DELETE" })).status === 204 && (await status()).connected === false);
  }
}

try {
  if (!baseArg) {
    spotify = await startFakeSpotify(SPOTIFY_PORT);
    console.log(`Starting next dev on :${PORT} with mocks…`);
    await startServer();
  }
  await run();
} catch (err) {
  failures.push(`crashed: ${err.stack ?? err}`);
  console.error(err);
} finally {
  stopServer();
  await spotify?.close();
  if (DATA_DIR) rmSync(DATA_DIR, { recursive: true, force: true });
}

console.log(`\n${passed} passed, ${failures.length} failed`);
if (failures.length) {
  for (const f of failures) console.log(`  ✗ ${f}`);
  process.exit(1);
}
