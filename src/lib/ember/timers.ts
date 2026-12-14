import { randomBytes } from "node:crypto";
import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { zonedFields } from "@/lib/calendar/dates";
import { resolveTimeZone, zonedWallToUtc } from "@/lib/calendar/recurrence";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import { RING_FOR_MS, type EmberTimer, type TimersPayload } from "./types";

// Kitchen timers and alarms: things that ring. SERVER-ONLY.
//
// Set by voice ("Ember, ten minutes for the pasta"), shown on every screen and
// rung by every screen that is on, until someone taps one quiet. They are kept
// in timers.json beside Hearth's other small files, so a deploy in the middle
// of the pasta doesn't lose it. A timer is only a label and a moment: Hearth
// still computes nothing about the household.

const FILE = "timers.json";
const MAX_TIMERS = 12;
const MAX_SECONDS = 24 * 60 * 60;
const LABEL_MAX = 40;
/** A timer nobody dismissed stops being listed this long after it rang. */
const FORGET_AFTER_MS = 10 * 60_000;

interface TimerFile {
  timers: EmberTimer[];
}

function clean(list: unknown): EmberTimer[] {
  if (!Array.isArray(list)) return [];
  const cutoff = Date.now() - FORGET_AFTER_MS;
  return list.filter(
    (t): t is EmberTimer =>
      Boolean(t) &&
      typeof t.id === "string" &&
      typeof t.endsAt === "string" &&
      Number.isFinite(Date.parse(t.endsAt)) &&
      Date.parse(t.endsAt) > cutoff,
  );
}

async function read(forWrite = false): Promise<EmberTimer[]> {
  return clean((await readDataFile<Partial<TimerFile>>(FILE, forWrite))?.timers);
}

// Told after every change to the list (the room's volume follows ringing timers).
const g = globalThis as typeof globalThis & { __hearthTimerListeners?: Set<() => void> };
g.__hearthTimerListeners ??= new Set();
const timerListeners = g.__hearthTimerListeners;

/** Call `listener` after every change to the timers (set, cancelled, quieted). */
export function onTimersChanged(listener: () => void): () => void {
  timerListeners.add(listener);
  return () => timerListeners.delete(listener);
}

/**
 * Whether a timer is ringing at `now` (it ended less than RING_FOR_MS ago and
 * nobody quieted it, the same rule the screens ring by), and the next moment
 * that can change without anyone touching anything (a timer ending, or a ring
 * running out). For the room's volume.
 */
export async function ringingAt(now = Date.now()): Promise<{ ringing: boolean; nextChange: number | null }> {
  let ringing = false;
  let nextChange: number | null = null;
  for (const t of await read()) {
    const end = Date.parse(t.endsAt);
    const stop = end + RING_FOR_MS;
    if (end <= now && now < stop) ringing = true;
    const next = end > now ? end : stop > now ? stop : null;
    if (next !== null && (nextChange === null || next < nextChange)) nextChange = next;
  }
  return { ringing, nextChange };
}

// One read-modify-write at a time (Hearth runs one instance).
let chain: Promise<unknown> = Promise.resolve();
function update<T>(work: (timers: EmberTimer[]) => { timers: EmberTimer[]; result: T }): Promise<T> {
  const apply = async () => {
    const { timers, result } = work(await read(true));
    await writeDataFile(FILE, { timers } satisfies TimerFile);
    for (const listener of [...timerListeners]) listener();
    return result;
  };
  const run = chain.then(apply, apply);
  chain = run.catch(() => {});
  return run;
}

const byEnd = (a: EmberTimer, b: EmberTimer) => Date.parse(a.endsAt) - Date.parse(b.endsAt);

/** GET /api/ember/timers : what is running or ringing. */
export async function listTimers(): Promise<ActionResult> {
  const timers = (await read()).sort(byEnd);
  return ok({ timers, now: new Date().toISOString() } satisfies TimersPayload);
}

/** The next time the household's clock reads HH:MM (today if still ahead, else tomorrow). */
function nextClockTime(hhmm: string, tz: string): Date | null {
  const m = /^([01]?\d|2[0-3]):([0-5]\d)$/.exec(hhmm.trim());
  if (!m) return null;
  const now = new Date();
  const f = zonedFields(now, tz);
  let at = zonedWallToUtc(f.y, f.m - 1, f.d, Number(m[1]), Number(m[2]), 0, tz);
  if (at.getTime() <= now.getTime() + 30_000) {
    at = zonedWallToUtc(f.y, f.m - 1, f.d + 1, Number(m[1]), Number(m[2]), 0, tz);
  }
  return at;
}

/**
 * POST /api/ember/timers : start a timer (`seconds`) or set an alarm (`at`, a
 * time of day "HH:MM" on the household's clock), with an optional label.
 */
export async function setTimer(input: unknown): Promise<ActionResult> {
  const body = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
  const label = typeof body.label === "string" ? body.label.replace(/\s+/g, " ").trim().slice(0, LABEL_MAX) : "";
  const hasSeconds = body.seconds !== undefined && body.seconds !== null;
  const hasAt = typeof body.at === "string" && body.at.trim() !== "";
  if (hasSeconds === hasAt) return fail("Give either how long (seconds) or what time (at), not both.");

  let endsAt: Date;
  let seconds: number;
  let kind: EmberTimer["kind"];
  if (hasSeconds) {
    seconds = typeof body.seconds === "number" ? Math.round(body.seconds) : Number.NaN;
    if (!Number.isFinite(seconds) || seconds < 1) return fail("A timer needs at least one second.");
    if (seconds > MAX_SECONDS) return fail("A timer can run for a day at most.");
    endsAt = new Date(Date.now() + seconds * 1000);
    kind = "timer";
  } else {
    const at = nextClockTime(body.at as string, resolveTimeZone());
    if (!at) return fail('Give the time as "HH:MM" on a 24-hour clock, like "06:30" or "18:05".');
    endsAt = at;
    seconds = Math.round((at.getTime() - Date.now()) / 1000);
    kind = "alarm";
  }

  const made = await update<EmberTimer | null>((timers) => {
    if (timers.filter((t) => Date.parse(t.endsAt) > Date.now()).length >= MAX_TIMERS) {
      return { timers, result: null };
    }
    const timer: EmberTimer = {
      id: `tm_${randomBytes(6).toString("hex")}`,
      label,
      endsAt: endsAt.toISOString(),
      seconds,
      kind,
    };
    return { timers: [...timers, timer], result: timer };
  });
  if (!made) return fail(`That's a lot of timers. Cancel one first (${MAX_TIMERS} at most).`, 409);
  return ok({ timer: made, now: new Date().toISOString() }, 201);
}

/** DELETE /api/ember/timers/<id> : cancel a running timer, or quiet a ringing one. */
export async function cancelTimer(id: string): Promise<ActionResult> {
  const found = await update<boolean>((timers) => ({
    timers: timers.filter((t) => t.id !== id),
    result: timers.some((t) => t.id === id),
  }));
  return found ? noContent() : fail("That timer isn't running any more.", 404);
}

/**
 * Cancel by what a person would say: an id, or a label ("the pasta one"), or
 * nothing at all when only one is running. Answers with what was cancelled, or
 * with the running timers when it can't tell which one was meant.
 */
export async function cancelTimerByWords(input: unknown): Promise<ActionResult> {
  const body = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
  const id = typeof body.id === "string" ? body.id.trim() : "";
  const label = typeof body.label === "string" ? body.label.trim().toLowerCase() : "";
  const timers = (await read()).sort(byEnd);
  if (timers.length === 0) return fail("No timers are running.", 404);

  let target: EmberTimer | undefined;
  if (id) target = timers.find((t) => t.id === id);
  else if (label) {
    const matches = timers.filter((t) => t.label.toLowerCase().includes(label));
    if (matches.length === 1) target = matches[0];
  } else if (timers.length === 1) target = timers[0];

  if (!target) {
    return ok(
      { cancelled: null, timers, hint: "More than one could be meant. Ask which, then pass its id." },
      409,
    );
  }
  const gone = await cancelTimer(target.id);
  return gone.status === 204 ? ok({ cancelled: target }) : gone;
}
