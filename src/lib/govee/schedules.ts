import { randomUUID } from "node:crypto";
import { fail, ok, type ActionResult } from "@/lib/action";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import { recordServerEvent } from "@/lib/usage/store";
import { runLightAction } from "./actions";
import { isLightAction, type LightSchedule, type LightSchedulesPayload } from "./types";

// The lights' schedules: "Relax at 8 PM every day", "All off at 11 PM on
// weeknights". SERVER-ONLY. Kept in `light-schedules.json` in the data dir and
// run by this server process itself (started from src/instrumentation.ts), so
// they need no screen to be open and nothing on the home server: Govee is a
// cloud API Hearth already calls.
//
// Times are the household's (HOUSEHOLD_TIMEZONE; Railway's clock is UTC). A
// schedule runs once per day it is due, up to CATCH_UP_MS late (a deploy
// restarts the server and costs a few seconds), and what has run is written
// down so a restart in that window doesn't run it twice.

const FILE = "light-schedules.json";
const MAX_SCHEDULES = 40;
const CHECK_EVERY_MS = 20_000;
const CATCH_UP_MS = 5 * 60_000;
const AT = /^([01]\d|2[0-3]):[0-5]\d$/;

interface Stored {
  schedules: LightSchedule[];
  /** schedule id → the household date and time it last ran ("2026-12-13 20:00"). */
  ran: Record<string, string>;
}

function parseOne(value: unknown): LightSchedule | string {
  if (typeof value !== "object" || value === null) return "Each schedule is an object.";
  const v = value as Record<string, unknown>;
  if (typeof v.at !== "string" || !AT.test(v.at)) return 'at is a time like "07:30".';
  if (!Array.isArray(v.days) || v.days.length === 0 || !v.days.every((d) => Number.isInteger(d) && (d as number) >= 0 && (d as number) <= 6)) {
    return "days lists at least one day, 0 (Sunday) to 6.";
  }
  if (!isLightAction(v.action)) return "action is one of on, off, work, relax, bedtime or party.";
  let rooms: string[] | "all" = "all";
  if (v.rooms !== "all") {
    if (!Array.isArray(v.rooms) || v.rooms.length === 0 || v.rooms.length > 30 || !v.rooms.every((r) => typeof r === "string" && r.trim() && r.length <= 80)) {
      return 'rooms is "all" or a list of room names.';
    }
    rooms = (v.rooms as string[]).map((r) => r.trim());
  }
  const id = typeof v.id === "string" && /^[\w-]{1,40}$/.test(v.id) ? v.id : randomUUID().slice(0, 8);
  return {
    id,
    at: v.at,
    days: [...new Set(v.days as number[])].sort(),
    action: v.action,
    rooms,
    enabled: v.enabled !== false,
  };
}

async function readStored(forWrite = false): Promise<Stored> {
  const data = await readDataFile<Partial<Stored>>(FILE, forWrite);
  const schedules: LightSchedule[] = [];
  for (const s of Array.isArray(data?.schedules) ? data.schedules : []) {
    const one = parseOne(s);
    if (typeof one !== "string") schedules.push(one);
  }
  const ran = data?.ran && typeof data.ran === "object" ? (data.ran as Record<string, string>) : {};
  return { schedules, ran };
}

// One read-modify-write at a time (the page saving while a schedule runs). The
// queue is kept on `globalThis`, like the loop below: the build gives the
// instrumentation hook (which runs the schedules) its own copy of this module,
// so a module-level queue was two queues, and a save landing on a due tick
// could lose either the edit or the note that the schedule had run.
const queue = globalThis as unknown as { __hearthLightScheduleWrites?: Promise<unknown> };
function serial<T>(fn: () => Promise<T>): Promise<T> {
  const next = (queue.__hearthLightScheduleWrites ?? Promise.resolve()).then(fn, fn);
  queue.__hearthLightScheduleWrites = next.catch(() => {});
  return next;
}

/** GET /api/lights/schedules */
export async function getLightSchedules(): Promise<ActionResult> {
  const { schedules } = await readStored();
  return ok({ schedules } satisfies LightSchedulesPayload);
}

/** PUT /api/lights/schedules : `{schedules: [...]}`, the whole list (the page edits it as one). */
export async function saveLightSchedules(body: unknown): Promise<ActionResult> {
  const list = (body as { schedules?: unknown } | null)?.schedules;
  if (!Array.isArray(list)) return fail("Send { schedules: [...] }.");
  if (list.length > MAX_SCHEDULES) return fail(`At most ${MAX_SCHEDULES} schedules.`);
  const schedules: LightSchedule[] = [];
  for (const item of list) {
    const one = parseOne(item);
    if (typeof one === "string") return fail(one);
    if (schedules.some((s) => s.id === one.id)) one.id = randomUUID().slice(0, 8);
    schedules.push(one);
  }
  return serial(async () => {
    const stored = await readStored(true);
    const keep = new Set(schedules.map((s) => s.id));
    const ran = Object.fromEntries(Object.entries(stored.ran).filter(([id]) => keep.has(id)));
    // The catch-up window is for a restart, not for a save: "All off at 10:00
    // PM" made or changed at 10:03 would otherwise switch the house off twenty
    // seconds later. A schedule made or changed after its minute has passed
    // waits for its next day. (Made in its own minute, it still runs.)
    const before = new Map(stored.schedules.map((s) => [s.id, JSON.stringify(s)]));
    const clock = householdClock(new Date());
    for (const { schedule, key } of dueSchedules({ schedules, ran }, new Date())) {
      const [h, m] = schedule.at.split(":").map(Number);
      if (clock.minutes - (h * 60 + m) >= 1 && before.get(schedule.id) !== JSON.stringify(schedule)) ran[schedule.id] = key;
    }
    await writeDataFile(FILE, { schedules, ran } satisfies Stored);
    return ok({ schedules } satisfies LightSchedulesPayload);
  });
}

/** The household's date, weekday and minutes past midnight for an instant. */
export function householdClock(instant: Date, timeZone = process.env.HOUSEHOLD_TIMEZONE?.trim() || undefined) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    weekday: "short",
    hourCycle: "h23",
  }).formatToParts(instant);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  const weekday = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(get("weekday"));
  return {
    date: `${get("year")}-${get("month")}-${get("day")}`,
    weekday,
    minutes: Number(get("hour")) * 60 + Number(get("minute")),
  };
}

/** The schedules due at `now` that haven't run for this day yet. Pure, for tests and the loop. */
export function dueSchedules(stored: Stored, now: Date, timeZone?: string): { schedule: LightSchedule; key: string }[] {
  const clock = householdClock(now, timeZone);
  const late = Math.floor(CATCH_UP_MS / 60_000);
  const out: { schedule: LightSchedule; key: string }[] = [];
  for (const s of stored.schedules) {
    if (!s.enabled || !s.days.includes(clock.weekday)) continue;
    const [h, m] = s.at.split(":").map(Number);
    const since = clock.minutes - (h * 60 + m);
    if (since < 0 || since > late) continue;
    const key = `${clock.date} ${s.at}`;
    if (stored.ran[s.id] !== key) out.push({ schedule: s, key });
  }
  return out;
}

/** Run whatever is due now. Each schedule is written down as run before it runs, so a crash never repeats it. */
export async function runDueLightSchedules(now = new Date()): Promise<void> {
  const due = await serial(async () => {
    const stored = await readStored(true);
    const list = dueSchedules(stored, now);
    if (list.length === 0) return list;
    for (const d of list) stored.ran[d.schedule.id] = d.key;
    await writeDataFile(FILE, stored);
    return list;
  });
  for (const { schedule } of due) {
    const result = await runLightAction(schedule.action, schedule.rooms);
    const error = result.status >= 400 ? (result.body as { error?: string } | null)?.error : null;
    console.log(`[lights] schedule ${schedule.id} (${schedule.at} ${schedule.action}) ${error ? `failed: ${error}` : "ran"}`);
    await recordServerEvent("schedule", `lights ${schedule.action} ${schedule.rooms === "all" ? "everywhere" : schedule.rooms.join(", ")}${error ? ` failed: ${error}` : ""}`);
  }
}

const loop = globalThis as unknown as { __hearthLightSchedules?: ReturnType<typeof setInterval> };

/** Start checking the schedules (once per server process). */
export function startLightScheduler(): void {
  if (loop.__hearthLightSchedules) return;
  const tick = () => {
    runDueLightSchedules().catch((e) => console.error("[lights] schedules check failed:", e instanceof Error ? e.message : e));
  };
  loop.__hearthLightSchedules = setInterval(tick, CHECK_EVERY_MS);
  // Don't keep a process alive (a script, a test) for this alone.
  loop.__hearthLightSchedules.unref?.();
  setTimeout(tick, 5_000).unref?.();
}
