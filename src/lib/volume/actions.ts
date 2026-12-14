import { randomUUID } from "node:crypto";
import { fail, ok, type ActionResult } from "@/lib/action";
import { noteChanged } from "@/lib/ember/changes";
import { onTimersChanged, ringingAt } from "@/lib/ember/timers";
import { householdClock } from "@/lib/govee/schedules";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import {
  DEFAULT_VOLUME_SETTINGS,
  type ScreenVolume,
  type VolumeLevels,
  type VolumePayload,
  type VolumeSettings,
} from "./types";

// The room's volume: settings, the schedule, and what the bridge reports.
// SERVER-ONLY. See types.ts for the model (master, hardware, the timers' level).
//
// Hearth can't reach the tablet (it is on the home network; Hearth is on
// Railway), so the bridge does the turning: it long-polls
// GET /api/ember/bridge/volume, which answers at once when anything it needs
// changed (the settings, a level asked for in Settings, the schedule's part
// of the day, a timer starting or stopping ringing), and posts back the levels after every change it makes
// (POST /api/ember/bridge/volume). The settings and the last report live in
// `volume.json`; the bridge's waiting and a version number live in memory.

const FILE = "volume.json";
const AT = /^([01]\d|2[0-3]):[0-5]\d$/;
/** The bridge counts as connected while it has asked within this long (it long-polls for 25 s). */
const CONNECTED_MS = 90_000;
const MAX_WAIT_MS = 50_000;
/** The schedule's part of the day is looked at this often while the bridge waits. */
const PERIOD_CHECK_MS = 15_000;
/**
 * A level asked for on a slider is only good this long. The bridge normally
 * does it within a second; one it couldn't do (the tablet away) or couldn't
 * report must not be done hours later, over whatever the dial was turned to
 * since (the bridge forgets which requests it did when it restarts).
 */
const REQUEST_FOR_MS = 2 * 60_000;

interface Stored {
  settings: VolumeSettings;
  levels: VolumeLevels;
  /** A master level asked for on a screen, until the bridge says it is done or it is too old (`at`, ms). */
  request: { id: string; master: number; at: number } | null;
}

interface Live {
  stored: Stored | null;
  version: number;
  bridgeAskedAt: number;
  waiters: Set<() => void>;
  writing: Promise<void>;
  /** The timers' change listener is registered (once per process). */
  hooked?: boolean;
}

const g = globalThis as typeof globalThis & { __hearthVolume?: Live };
g.__hearthVolume ??= { stored: null, version: 1, bridgeAskedAt: 0, waiters: new Set(), writing: Promise.resolve() };
const live = g.__hearthVolume;

// A timer set, quieted or cancelled: the waiting bridge looks again at once
// (a ring that starts or ends by itself is caught by `nextChange` instead).
if (!live.hooked) {
  live.hooked = true;
  onTimersChanged(() => {
    for (const wake of [...live.waiters]) wake();
  });
}

const level = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 100 ? Math.round(v) : null;

/** Settings read from disk or a request, with anything missing or wrong replaced by the default. */
function cleanSettings(raw: unknown, base: VolumeSettings = DEFAULT_VOLUME_SETTINGS): VolumeSettings {
  const v = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const s = v.schedule && typeof v.schedule === "object" ? (v.schedule as Record<string, unknown>) : {};
  // "Timers never quieter than". A file from before 2026-12-13's evening has
  // `fixed.chime` instead; its music and voice levels are dropped (types.ts).
  const oldFixed = v.fixed && typeof v.fixed === "object" ? (v.fixed as Record<string, unknown>) : {};
  const rawAlarm = "alarm" in v ? v.alarm : "chime" in oldFixed ? oldFixed.chime : undefined;
  const alarm = rawAlarm === undefined ? base.alarm : rawAlarm === null ? null : (level(rawAlarm) ?? base.alarm);
  return {
    schedule: {
      enabled: typeof s.enabled === "boolean" ? s.enabled : base.schedule.enabled,
      day: level(s.day) ?? base.schedule.day,
      night: level(s.night) ?? base.schedule.night,
      dayAt: typeof s.dayAt === "string" && AT.test(s.dayAt) ? s.dayAt : base.schedule.dayAt,
      nightAt: typeof s.nightAt === "string" && AT.test(s.nightAt) ? s.nightAt : base.schedule.nightAt,
    },
    alarm,
  };
}

async function load(): Promise<Stored> {
  if (live.stored) return live.stored;
  const data = await readDataFile<Partial<Stored>>(FILE);
  const levels = data?.levels;
  live.stored = {
    settings: cleanSettings(data?.settings),
    levels: {
      master: level(levels?.master),
      hardware: level(levels?.hardware),
      at: typeof levels?.at === "string" ? levels.at : null,
    },
    request: null,
  };
  return live.stored;
}

/** Write the current state down, one write at a time. */
function save(): Promise<void> {
  const write = live.writing.then(async () => {
    if (live.stored) await writeDataFile(FILE, { settings: live.stored.settings, levels: live.stored.levels });
  });
  live.writing = write.catch(() => {});
  return write;
}

/** Something the bridge needs changed: wake it. */
function bump(): void {
  live.version += 1;
  for (const wake of [...live.waiters]) wake();
}

function minutesOf(at: string): number {
  return Number(at.slice(0, 2)) * 60 + Number(at.slice(3, 5));
}

/**
 * The schedule's part of the day at `now`: its period, its master level, and
 * a key that changes when the period starts or its level is changed (the
 * bridge sets the master once per key, so the dial still works in between).
 * Null when the schedule is off. Pure, for tests.
 */
export function scheduledNow(
  settings: VolumeSettings,
  now: Date,
  timeZone?: string,
): { period: "day" | "night"; level: number; key: string } | null {
  const s = settings.schedule;
  if (!s.enabled || s.dayAt === s.nightAt) return null;
  const clock = householdClock(now, timeZone);
  const day = minutesOf(s.dayAt);
  const night = minutesOf(s.nightAt);
  const inDay = day < night ? clock.minutes >= day && clock.minutes < night : clock.minutes >= day || clock.minutes < night;
  const period = inDay ? "day" : "night";
  const start = inDay ? day : night;
  // A period that began before midnight is keyed by the day it began.
  const date = clock.minutes >= start ? clock.date : householdClock(new Date(now.getTime() - 86_400_000), timeZone).date;
  const lvl = inDay ? s.day : s.night;
  return { period, level: lvl, key: `${date} ${period} ${lvl}` };
}

function connected(): boolean {
  return Date.now() - live.bridgeAskedAt < CONNECTED_MS;
}

function payload(stored: Stored): VolumePayload {
  return {
    connected: connected(),
    settings: stored.settings,
    levels: stored.levels,
    period: scheduledNow(stored.settings, new Date())?.period ?? null,
  };
}

/** GET /api/volume */
export async function getVolume(): Promise<ActionResult> {
  return ok(payload(await load()));
}

/** PUT /api/volume : `{schedule?, alarm?}`, merged into the settings. */
export async function saveVolumeSettings(body: unknown): Promise<ActionResult> {
  if (!body || typeof body !== "object") return fail("Send the settings as an object.", 400);
  const stored = await load();
  const b = body as Record<string, unknown>;
  const schedule = b.schedule && typeof b.schedule === "object" ? (b.schedule as Record<string, unknown>) : null;
  if (schedule?.dayAt !== undefined && (typeof schedule.dayAt !== "string" || !AT.test(schedule.dayAt))) return fail('dayAt is a time like "07:00".', 400);
  if (schedule?.nightAt !== undefined && (typeof schedule.nightAt !== "string" || !AT.test(schedule.nightAt))) return fail('nightAt is a time like "21:00".', 400);
  // Whichever of the two is sent, against the other as it will be afterwards
  // (only `dayAt` used to be checked: moving night onto day's time saved, and
  // the schedule then did nothing while still shown as on).
  if (
    schedule &&
    (schedule.dayAt !== undefined || schedule.nightAt !== undefined) &&
    (schedule.dayAt ?? stored.settings.schedule.dayAt) === (schedule.nightAt ?? stored.settings.schedule.nightAt)
  ) {
    return fail("Day and night can't start at the same time.", 400);
  }
  for (const key of ["day", "night"] as const) {
    if (schedule && schedule[key] !== undefined && level(schedule[key]) === null) return fail(`${key} is a level from 0 to 100.`, 400);
  }
  if (b.alarm !== undefined && b.alarm !== null && level(b.alarm) === null) return fail("alarm is a level from 0 to 100, or null.", 400);
  stored.settings = cleanSettings(body, stored.settings);
  await save();
  bump();
  noteChanged(["volume"]);
  console.log(`[volume] settings: schedule ${stored.settings.schedule.enabled ? "on" : "off"}, timers at least ${stored.settings.alarm ?? "the master"}`);
  return ok(payload(stored));
}

/** POST /api/volume : `{master}` from the slider in Settings; the bridge sets it. */
export async function setMasterVolume(body: unknown): Promise<ActionResult> {
  const master = level(body && typeof body === "object" ? (body as Record<string, unknown>).master : undefined);
  if (master === null) return fail("master is a level from 0 to 100.", 400);
  if (!connected()) return fail("The home server isn't connected to the wall's volume right now.", 503);
  const stored = await load();
  stored.request = { id: randomUUID().slice(0, 8), master, at: Date.now() };
  bump();
  return ok(payload(stored));
}

/**
 * The level a ringing timer wants the tablet held at (null: none is ringing,
 * or no timer level is set), and when that can next change by itself.
 */
async function alarmNow(settings: VolumeSettings): Promise<{ alarm: number | null; nextChange: number | null }> {
  if (settings.alarm === null) return { alarm: null, nextChange: null };
  const { ringing, nextChange } = await ringingAt();
  return { alarm: ringing ? settings.alarm : null, nextChange };
}

/** What the bridge gets: everything it needs to act on. */
async function forBridge() {
  const stored = await load();
  const { alarm, nextChange } = await alarmNow(stored.settings);
  if (stored.request && Date.now() - stored.request.at > REQUEST_FOR_MS) stored.request = null;
  return {
    version: live.version,
    settings: stored.settings,
    scheduled: scheduledNow(stored.settings, new Date()),
    request: stored.request ? { id: stored.request.id, master: stored.request.master } : null,
    levels: stored.levels,
    alarm,
    nextChange,
  };
}

/**
 * GET /api/ember/bridge/volume?known=<version>&period=<key>&alarm=<level>&wait=25 :
 * answers at once when the version, the schedule's key or the ringing timer's
 * level (0 for none) differs from what the bridge knows, otherwise when any
 * changes or after `wait` seconds.
 */
export async function waitForVolume(
  known: number,
  knownKey: string,
  knownAlarm: number,
  waitSeconds: number,
  signal: AbortSignal,
): Promise<ActionResult> {
  live.bridgeAskedAt = Date.now();
  let nextChange: number | null = null;
  const changed = async () => {
    const now = await forBridge();
    nextChange = now.nextChange;
    const differs = now.version !== known || (now.scheduled?.key ?? "") !== knownKey || (now.alarm ?? 0) !== knownAlarm;
    return differs ? now : null;
  };
  const first = await changed();
  if (first) return ok(first);
  const until = Date.now() + Math.min(MAX_WAIT_MS, Math.max(1000, waitSeconds * 1000));
  while (Date.now() < until && !signal.aborted) {
    await new Promise<void>((resolve) => {
      const wake = () => {
        clearTimeout(timer);
        live.waiters.delete(wake);
        signal.removeEventListener("abort", wake);
        resolve();
      };
      // A timer about to ring (or a ring about to run out) is looked at on the dot.
      const ringChange: number | null = nextChange;
      const toRing = ringChange === null ? PERIOD_CHECK_MS : Math.max(50, ringChange - Date.now() + 50);
      const timer = setTimeout(wake, Math.min(PERIOD_CHECK_MS, toRing, Math.max(0, until - Date.now())));
      live.waiters.add(wake);
      signal.addEventListener("abort", wake);
    });
    live.bridgeAskedAt = Date.now();
    const now = await changed();
    if (now) return ok(now);
  }
  return ok(await forBridge());
}

/** POST /api/ember/bridge/volume : `{master, hardware, done?}` after the bridge changed or read the tablet. */
export async function receiveVolumeReport(body: unknown): Promise<ActionResult> {
  const b = body && typeof body === "object" ? (body as Record<string, unknown>) : {};
  const master = level(b.master);
  const hardware = level(b.hardware);
  if (master === null || hardware === null) return fail("master and hardware are levels from 0 to 100.", 400);
  live.bridgeAskedAt = Date.now();
  const stored = await load();
  const moved = stored.levels.master !== master || stored.levels.hardware !== hardware;
  stored.levels = { master, hardware, at: new Date().toISOString() };
  if (stored.request && b.done === stored.request.id) stored.request = null;
  if (moved) {
    noteChanged(["volume"]);
    await save();
  }
  return ok({ version: live.version });
}

/** For every screen's timers poll: what it needs to play each sound at its level. */
export async function screenVolume(): Promise<ScreenVolume> {
  const stored = await load();
  return { master: stored.levels.master, hardware: stored.levels.hardware, alarm: stored.settings.alarm };
}
