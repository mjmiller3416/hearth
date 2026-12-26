import { emberConfigured } from "./auth";
import { tellRelay, type RelayMessage } from "./hub";
import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { FACE_SWITCH_ENABLED } from "@/lib/config";
import { getHousehold } from "@/lib/household";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import {
  CHECK_MS,
  TEACH_MS,
  type FaceBookSummary,
  type FaceCheckStatus,
  type FacePresence,
  type FaceReading,
  type FaceSeen,
  type FaceTeaching,
  type FaceVerdict,
} from "./types";

// The wall's camera, Hearth's half (the bridge's is ember-bridge/ember_bridge/faces.py).
// Hearth decides what the camera does and the bridge follows (a long-poll that
// answers when the mode changes):
//
// - watch: a wall screen that is awake says so every 20 seconds (`action:
//   "watch"`), and while one has and someone has taught the wall their face, the
//   bridge has the camera on and looks while someone is talking to Penelope. With
//   the face switch on (FACE_SWITCH_ENABLED) the watch is `steady`: it looks three
//   times a second all day. Each look can crash the wall's kiosk app (faces.py,
//   GLANCE_SECONDS), so steady is only for when the page depends on it. It says who
//   is in front (`presence`); Hearth passes that to the wall screens over their
//   relay stream, and the wall switches to that person's page (FaceSwitch).
// - teach: Settings → Faces, Teach for one person, TEACH_MS at most. The bridge
//   keeps that person's face prints on the home server; Hearth learns counts.
// - check: the camera check, CHECK_MS at most; numbers per still.
//
// Hearth never sees a picture or a face print: what arrives is numbers, names
// and counts. The running check or teaching, the counts and pending "forget"s
// are written to `camera-check.json` in the data dir, so a deploy in the
// middle of one doesn't end it (two deploys cut Ollie's first checks short).

/** The bridge counts as online while it has asked within this long (it long-polls for 25 s). */
const WATCHING_MS = 60_000;
/** The longest the bridge's long-poll is held. */
const MAX_WAIT_MS = 50_000;
/** A wall screen's "I'm awake" lasts this long (it says it every 20 seconds). */
const WATCH_MS = 45_000;
/** During a check the file is rewritten at most this often (a reading comes every second). */
const SAVE_EVERY_MS = 3_000;
/** A "forget" the bridge hasn't carried out is sent again after this long. */
const FORGET_AGAIN_MS = 10_000;
/** After a read of the file that failed, the next try waits this long. */
const READ_AGAIN_MS = 5_000;
/** What the camera last said is told to a wall screen that starts listening within this long. */
const PRESENCE_FRESH_MS = 120_000;
const FILE = "camera-check.json";

const VERDICTS: readonly FaceVerdict[] = ["none", "far", "dark", "blurry", "good", "several", "unseen"];

/** Why a check is over, as the bridge is told (and writes in its journal). */
type EndedBy = "stopped" | "time_up" | "not_started";
type Mode = { mode: "idle" | "check" | "teach" | "watch"; member: string | null; key: string };

interface FaceFile {
  wantedUntil: number;
  stopped: boolean;
  reading: FaceReading | null;
  tally: FaceCheckStatus["tally"];
  teach: FaceTeaching | null;
  taught: FaceCheckStatus["taught"];
  book: FaceBookSummary | null;
  forget: string[];
}

interface FaceState extends FaceFile {
  bridgeAskedAt: number;
  waiters: Set<() => void>;
  /** The file, read once per process: a promise from the first use on (null again after a read that failed). */
  loaded: Promise<void> | null;
  /** The last read of the file failed (and when): nothing is written until one works. */
  readFailed: boolean;
  readFailedAt: number;
  /** Something changed while the file couldn't be read, and is still to be written. */
  unsaved: boolean;
  savedAt: number;
  watchUntil: number;
  presence: FacePresence | null;
  /** That last word reached no wall screen (none was listening): see `takeUntoldFacePresence`. */
  presenceUntold: boolean;
  forgetSentAt: number;
}

const blank = (): FaceState => ({
  wantedUntil: 0,
  stopped: false,
  reading: null,
  tally: null,
  teach: null,
  taught: null,
  book: null,
  forget: [],
  bridgeAskedAt: 0,
  waiters: new Set(),
  loaded: null,
  readFailed: false,
  readFailedAt: 0,
  unsaved: false,
  savedAt: 0,
  watchUntil: 0,
  presence: null,
  presenceUntold: false,
  forgetSentAt: 0,
});

const g = globalThis as typeof globalThis & { __hearthFaces?: FaceState };
g.__hearthFaces ??= blank();
const state = g.__hearthFaces;
// A process that loaded an older version of this module keeps its object: fill in what's new.
for (const [k, v] of Object.entries(blank())) {
  if ((state as unknown as Record<string, unknown>)[k] === undefined) (state as unknown as Record<string, unknown>)[k] = v;
}

const running = () => Date.now() < state.wantedUntil;
const memberKeys = () => new Set(getHousehold().members.map((m) => m.key));
const anyoneKnown = () => Object.values(state.book?.members ?? {}).some((m) => m.ready);

/** What the camera should be doing now. Teaching first, then a check, then watching. */
function modeNow(): Mode {
  const now = Date.now();
  if (state.teach && now < Date.parse(state.teach.until)) {
    return { mode: "teach", member: state.teach.member, key: `teach:${state.teach.member}` };
  }
  if (running()) return { mode: "check", member: null, key: "check:" };
  if (now < state.watchUntil && anyoneKnown()) {
    // Another key, so the bridge hears of the switch being turned on or off.
    return { mode: "watch", member: null, key: FACE_SWITCH_ENABLED ? "watch:steady" : "watch:" };
  }
  return { mode: "idle", member: null, key: "idle" };
}

/** When the current mode runs out by itself (ms from now), or null. */
function msUntilModeEnds(): number | null {
  const m = modeNow();
  const now = Date.now();
  if (m.mode === "teach" && state.teach) return Date.parse(state.teach.until) - now;
  if (m.mode === "check") return state.wantedUntil - now;
  if (m.mode === "watch") return state.watchUntil - now;
  return null;
}

function wake(): void {
  for (const done of [...state.waiters]) done();
}

/**
 * Take what the file holds. Only fields of the right shape; the screens show
 * these as they are. On the first read nothing is in memory yet and the file
 * is taken whole. After a read that failed, things may have happened in the
 * meantime: what memory already has wins (a check or a teaching started since),
 * and the people waiting to be forgotten are added together.
 */
function applyFile(file: Partial<FaceFile>): void {
  if (state.wantedUntil === 0 && !state.stopped && !state.tally) {
    if (typeof file.wantedUntil === "number" && Number.isFinite(file.wantedUntil)) {
      state.wantedUntil = Math.min(file.wantedUntil, Date.now() + CHECK_MS);
    }
    state.stopped = file.stopped === true;
    if (file.reading && typeof file.reading === "object") state.reading = file.reading;
    if (file.tally && typeof file.tally === "object") state.tally = file.tally;
  }
  if (!state.teach && !state.taught) {
    if (file.teach && typeof file.teach === "object" && typeof file.teach.member === "string") state.teach = file.teach;
    if (file.taught && typeof file.taught === "object") state.taught = file.taught;
  }
  if (!state.book && file.book && typeof file.book === "object") state.book = file.book;
  if (Array.isArray(file.forget)) {
    const waiting = file.forget.filter((k): k is string => typeof k === "string");
    state.forget = [...new Set([...state.forget, ...waiting])].slice(0, 20);
  }
}

/**
 * Read `camera-check.json` once per process, so what was running before a
 * restart carries on.
 *
 * A read that fails (the disk, not a missing file) doesn't count as read: it is
 * tried again at a later request, callers carry on from memory, and nothing is
 * written until a read has worked. Until 2026-12-13 one failed read at first
 * use was remembered as "nothing saved", and the next write replaced the file
 * with that: pending "forget"s and a running check were lost.
 */
function ensureLoaded(): Promise<void> {
  if (!state.loaded && state.readFailed && Date.now() - state.readFailedAt < READ_AGAIN_MS) return Promise.resolve();
  state.loaded ??= (async () => {
    let file: Partial<FaceFile> | null;
    try {
      // `forWrite`: a file that is there but can't be read throws, instead of reading as empty.
      file = await readDataFile<Partial<FaceFile>>(FILE, true);
    } catch (err) {
      console.error("[faces] couldn't read the camera state; trying again shortly:", (err as NodeJS.ErrnoException)?.code ?? err);
      state.readFailed = true;
      state.readFailedAt = Date.now();
      state.loaded = null;
      return;
    }
    state.readFailed = false;
    if (file) applyFile(file);
    if (state.unsaved) {
      state.unsaved = false;
      save(true);
    }
    if (running()) console.log("[faces] a camera check carried on after a restart");
  })();
  return state.loaded;
}

// One write at a time.
let chain: Promise<unknown> = Promise.resolve();
let trailing: ReturnType<typeof setTimeout> | null = null;
/**
 * Write to disk. `now` writes at once; otherwise at most every SAVE_EVERY_MS,
 * with one write left pending so the latest numbers always reach the disk.
 */
function save(now: boolean): void {
  if (state.readFailed) {
    // The file is there but couldn't be read: writing now would replace it with
    // less than it holds. This change stays in memory and is written by
    // `ensureLoaded` once a read has worked.
    state.unsaved = true;
    return;
  }
  const wait = SAVE_EVERY_MS - (Date.now() - state.savedAt);
  if (!now && wait > 0) {
    trailing ??= setTimeout(() => {
      trailing = null;
      save(true);
    }, wait);
    return;
  }
  if (trailing) {
    clearTimeout(trailing);
    trailing = null;
  }
  state.savedAt = Date.now();
  const snapshot: FaceFile = {
    wantedUntil: state.wantedUntil,
    stopped: state.stopped,
    reading: state.reading,
    tally: state.tally ? { ...state.tally } : null,
    teach: state.teach ? { ...state.teach } : null,
    taught: state.taught,
    book: state.book,
    forget: [...state.forget],
  };
  const write = () =>
    writeDataFile(FILE, snapshot).catch((err) => {
      // It all still runs from memory; it just won't survive a restart.
      console.error("[faces] couldn't save the camera state:", (err as NodeJS.ErrnoException)?.code ?? err);
    });
  chain = chain.then(write, write);
}

function endedBy(): EndedBy {
  if (state.stopped) return "stopped";
  return state.wantedUntil > 0 ? "time_up" : "not_started";
}

/** What the bridge is told: the mode, and anyone to forget. */
function answer(extra: Record<string, unknown> = {}): Record<string, unknown> {
  const m = modeNow();
  const ends = msUntilModeEnds();
  return {
    wanted: m.mode !== "idle",
    mode: m.mode,
    member: m.member,
    key: m.key,
    steady: m.mode === "watch" && FACE_SWITCH_ENABLED,
    until: ends !== null ? new Date(Date.now() + ends).toISOString() : null,
    forget: [...state.forget],
    ...extra,
  };
}

function status(): FaceCheckStatus {
  const configured = emberConfigured();
  const m = modeNow();
  return {
    configured,
    watching: configured && Date.now() - state.bridgeAskedAt < WATCHING_MS,
    running: running(),
    until: running() ? new Date(state.wantedUntil).toISOString() : null,
    reading: state.reading,
    tally: state.tally,
    teach: m.mode === "teach" ? state.teach : null,
    taught: state.taught,
    book: state.book,
    presence: state.presence,
    watch: m.mode === "watch",
  };
}

/** GET /api/ember/faces : the camera's state, for the screens. */
export async function faceCheckStatus(): Promise<ActionResult> {
  await ensureLoaded();
  return ok(status());
}

/**
 * POST /api/ember/faces from a screen. `{action}`: `start` / `stop` (the camera
 * check), `teach` / `stop_teach` with `member`, `forget` with `member`, and
 * `watch` (a wall screen saying it is awake; every 20 seconds).
 */
export async function controlFaceCheck(input: unknown): Promise<ActionResult> {
  if (!emberConfigured()) return fail("The assistant isn't set up.", 404);
  await ensureLoaded();
  const body = input && typeof input === "object" ? (input as Record<string, unknown>) : {};
  const action = body.action;
  const member = typeof body.member === "string" ? body.member : "";
  const before = modeNow().key;
  const changed = () => {
    if (modeNow().key !== before) wake();
  };

  switch (action) {
    case "watch":
      state.watchUntil = Date.now() + WATCH_MS;
      changed();
      return noContent();
    case "stop":
      if (running()) console.log("[faces] a screen stopped the camera check");
      state.wantedUntil = 0;
      state.stopped = true;
      save(true);
      changed();
      return ok(status());
    case "start":
      if (!status().watching) return fail("The home server isn't watching the camera right now.", 503);
      if (!running()) {
        state.reading = null;
        state.tally = { looks: 0, withFace: 0, good: 0, best: null };
      }
      state.wantedUntil = Date.now() + CHECK_MS;
      state.stopped = false;
      save(true);
      console.log("[faces] a screen started a camera check");
      changed();
      return ok(status());
    case "teach": {
      if (!memberKeys().has(member)) return fail("That person doesn't live here.", 404);
      if (!status().watching) return fail("The home server isn't watching the camera right now.", 503);
      if (state.book && !state.book.available) return fail("The home server can't learn faces yet: its face model isn't installed.", 409);
      // A "forget" the bridge hasn't confirmed is sent to it again every few seconds,
      // and each time it deletes that person's prints: a teaching finished in between
      // would be wiped by the next one (2026-12-13). It clears within seconds.
      if (state.forget.includes(member)) return fail("The wall is still forgetting that face. Try again in a moment.", 409);
      state.teach = { member, looks: 0, needed: state.book?.readyAt ?? 15, verdict: null, until: new Date(Date.now() + TEACH_MS).toISOString() };
      state.taught = null;
      // A check gives way: one person at the wall, one job for the camera.
      state.wantedUntil = 0;
      save(true);
      console.log(`[faces] teaching the wall ${member}'s face`);
      changed();
      return ok(status());
    }
    case "stop_teach":
      state.teach = null;
      save(true);
      changed();
      return ok(status());
    case "forget": {
      if (!memberKeys().has(member)) return fail("That person doesn't live here.", 404);
      if (!state.forget.includes(member)) state.forget.push(member);
      // Forgetting someone ends a teaching of them: it went on, and at fifteen looks
      // their prints were back (2026-12-13).
      if (state.teach?.member === member) state.teach = null;
      if (state.book?.members[member]) {
        const { [member]: _gone, ...rest } = state.book.members;
        void _gone;
        state.book = { ...state.book, members: rest };
      }
      if (state.taught?.member === member) state.taught = null;
      if (state.presence?.member === member) state.presence = null;
      state.forgetSentAt = 0;
      save(true);
      console.log(`[faces] forgetting ${member}'s face`);
      wake();
      return ok(status());
    }
    default:
      return fail("Say start, stop, teach, stop_teach, forget or watch.", 400);
  }
}

/**
 * GET /api/ember/bridge/faces?wait=25&have=<key> : the bridge waits for the
 * mode to differ from `have` (answered at once when it already does, or when a
 * "forget" is waiting). No `have` (a bridge from before the modes) waits while idle. Each call is also how the screens know the bridge is
 * there.
 */
export async function waitForFaceCheck(waitSeconds: number, signal: AbortSignal, have = "idle"): Promise<ActionResult> {
  await ensureLoaded();
  state.bridgeAskedAt = Date.now();
  const forgetDue = () => state.forget.length > 0 && Date.now() - state.forgetSentAt > FORGET_AGAIN_MS;
  if (modeNow().key === have && !forgetDue()) {
    const ends = msUntilModeEnds();
    const waitMs = Math.max(
      200,
      Math.min(MAX_WAIT_MS, Math.max(1000, waitSeconds * 1000), ends !== null ? ends + 100 : Infinity),
    );
    await new Promise<void>((resolve) => {
      const done = () => {
        clearTimeout(timer);
        state.waiters.delete(done);
        signal.removeEventListener("abort", done);
        resolve();
      };
      const timer = setTimeout(done, waitMs);
      state.waiters.add(done);
      signal.addEventListener("abort", done, { once: true });
    });
    state.bridgeAskedAt = Date.now();
  }
  if (forgetDue()) state.forgetSentAt = Date.now();
  return ok(answer());
}

const num = (v: unknown, max: number, digits = 0): number | null => {
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0) return null;
  const f = 10 ** digits;
  return Math.round(Math.min(v, max) * f) / f;
};
const verdictOf = (v: unknown): FaceVerdict | null =>
  typeof v === "string" && (VERDICTS as readonly string[]).includes(v) ? (v as FaceVerdict) : null;

/**
 * POST /api/ember/bridge/faces : one look's numbers from the bridge, a check's
 * or a teaching's (`teach: {member, looks, needed, done}`). Only the known
 * fields are kept (anything else, a picture included, is dropped). Answers
 * with the mode; a check's reading once the check is over also gets `ended`.
 */
export async function receiveFaceReading(input: unknown): Promise<ActionResult> {
  if (!input || typeof input !== "object") return fail("Send the reading as JSON.", 400);
  await ensureLoaded();
  state.bridgeAskedAt = Date.now();
  const body = input as Record<string, unknown>;
  const verdict = verdictOf(body.verdict);
  if (!verdict) return fail("A reading needs a verdict.", 400);
  const faces: FaceSeen[] = [];
  for (const raw of Array.isArray(body.faces) ? body.faces.slice(0, 8) : []) {
    if (!raw || typeof raw !== "object") continue;
    const f = raw as Record<string, unknown>;
    const size = num(f.size, 1, 3);
    const v = verdictOf(f.verdict);
    if (size === null || !v) continue;
    faces.push({ size, score: num(f.score, 1, 2) ?? 0, light: num(f.light, 255) ?? 0, sharp: num(f.sharp, 100_000) ?? 0, verdict: v });
  }

  // A teaching's look.
  if (body.teach && typeof body.teach === "object") {
    const t = body.teach as Record<string, unknown>;
    const m = modeNow();
    if (m.mode === "teach" && state.teach && t.member === state.teach.member) {
      state.teach = {
        ...state.teach,
        looks: Math.round(num(t.looks, 1000) ?? 0),
        needed: Math.round(num(t.needed, 1000) ?? state.teach.needed),
        verdict,
      };
      if (t.done === true) {
        console.log(`[faces] the wall knows ${state.teach.member}'s face now`);
        state.taught = { member: state.teach.member, at: new Date().toISOString() };
        state.teach = null;
        save(true);
        wake();
      } else {
        save(false);
      }
    }
    return ok(answer());
  }

  // A check's look.
  if (!running()) return ok(answer({ ended: endedBy() }));
  state.reading = { at: new Date().toISOString(), verdict, light: num(body.light, 255), faces };
  const tally = (state.tally ??= { looks: 0, withFace: 0, good: 0, best: null });
  if (verdict !== "unseen") {
    tally.looks++;
    if (faces.length) tally.withFace++;
    if (faces.some((f) => f.verdict === "good")) tally.good++;
    for (const f of faces) tally.best = Math.max(tally.best ?? 0, f.size);
  }
  save(false);
  return ok(answer());
}

/**
 * POST /api/ember/bridge/faces/presence : `{member, several}`, who is in front
 * of the wall now (a member's key, several people, or nobody). Passed to every
 * wall screen over its relay stream.
 */
export async function receiveFacePresence(input: unknown): Promise<ActionResult> {
  if (!input || typeof input !== "object") return fail("Send who is there as JSON.", 400);
  await ensureLoaded();
  state.bridgeAskedAt = Date.now();
  const body = input as Record<string, unknown>;
  const member = typeof body.member === "string" && memberKeys().has(body.member) ? body.member : null;
  if (typeof body.member === "string" && !member) return fail("That person doesn't live here.", 404);
  const several = body.several === true;
  state.presence = { member, several, at: new Date().toISOString() };
  // `told` is how many wall screens were listening. At 0 the bridge says it again
  // a few seconds later (ember_bridge/faces.py), and `takeUntoldFacePresence` is
  // for the screen that starts listening in between.
  const told = tellRelay("wall", { type: "presence", member, several });
  state.presenceUntold = told === 0;
  return ok({ told });
}

/**
 * Who the camera last said is in front of the wall, as the message a wall
 * screen gets over its relay stream, when that word reached NO screen and is
 * under two minutes old; else null. For a wall whose relay stream has just
 * opened: after a deploy it reconnects for up to half a minute, and a person
 * the camera named in that time was told to nobody (2026-12-13). Taking it
 * marks it told, so it is handed over once. A word a screen already heard is
 * never repeated here: a stream that merely reconnected would send whoever
 * was named a minute ago back to Today from the page they were reading. In
 * memory only: a restart forgets it.
 */
export function takeUntoldFacePresence(): Extract<RelayMessage, { type: "presence" }> | null {
  const last = state.presence;
  if (!last || !state.presenceUntold) return null;
  const age = Date.now() - Date.parse(last.at);
  if (!(age >= 0 && age < PRESENCE_FRESH_MS)) return null;
  state.presenceUntold = false;
  return { type: "presence", member: last.member, several: last.several };
}

/**
 * POST /api/ember/bridge/faces/book : who has taught the wall their face
 * (counts only), posted on start, after each change and every two minutes.
 * A person still waiting to be forgotten who no longer appears is done.
 */
export async function receiveFaceBook(input: unknown): Promise<ActionResult> {
  if (!input || typeof input !== "object") return fail("Send the counts as JSON.", 400);
  await ensureLoaded();
  state.bridgeAskedAt = Date.now();
  const body = input as Record<string, unknown>;
  const keys = memberKeys();
  const given = body.members && typeof body.members === "object" ? (body.members as Record<string, unknown>) : {};
  const members: FaceBookSummary["members"] = {};
  for (const [key, raw] of Object.entries(given)) {
    if (!keys.has(key) || !raw || typeof raw !== "object") continue;
    const e = raw as Record<string, unknown>;
    members[key] = {
      prints: Math.round(num(e.prints, 1000) ?? 0),
      ready: e.ready === true,
      updated: typeof e.updated === "string" && !Number.isNaN(Date.parse(e.updated)) ? e.updated.slice(0, 40) : null,
    };
  }
  const before = modeNow().key;
  state.forget = state.forget.filter((k) => k in members);
  // Someone still being forgotten shows as gone, whatever this count says.
  for (const k of state.forget) delete members[k];
  state.book = {
    available: body.available !== false,
    readyAt: Math.round(num(body.ready_at, 100) ?? 15) || 15,
    members,
  };
  save(true);
  if (modeNow().key !== before) wake();
  return noContent();
}
