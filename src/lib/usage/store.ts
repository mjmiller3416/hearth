import { appendFile, mkdir, readdir, readFile, stat, unlink } from "node:fs/promises";
import path from "node:path";
import { fail, ok, type ActionResult } from "@/lib/action";
import { householdClock } from "@/lib/govee/schedules";
import { dataDir } from "@/lib/settings/dataDir";
import { MAX_EVENTS_PER_BATCH, MAX_LABEL, USAGE_KINDS, type UsageEvent, type UsageKind } from "./types";

// The screens' record of use. SERVER-ONLY. One JSON line per event in
// `<data dir>/usage/<household date>.jsonl`, kept KEEP_DAYS days. Nothing
// leaves Hearth except to the bridge (GET /api/ember/bridge/usage), which keeps
// it beside its own record of voice use on the home server.

const FOLDER = "usage";
const KEEP_DAYS = 60;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const MAX_LINES_READ = 50_000;
/**
 * A screen's clock may be this far from the server's before the server's time
 * is used instead. The event's time names its file: a tablet whose clock had
 * reset wrote days that were pruned at once, and one set ahead wrote days the
 * pruning never reaches.
 */
const CLOCK_SLACK_MS = 86_400_000;
/**
 * One day's file stops growing here (an ordinary day is well under 1 MB). The
 * record shares the volume with the photos and the settings: a page stuck
 * repeating an error must not be able to fill it.
 */
const MAX_DAY_BYTES = 20 * 1024 * 1024;

const g = globalThis as typeof globalThis & {
  __hearthUsagePruned?: string;
  __hearthUsageWrite?: Promise<void>;
  /** Each day file's size, as far as this process knows. */
  __hearthUsageSizes?: Map<string, number>;
};

async function folder(): Promise<string> {
  const dir = path.join(await dataDir(), FOLDER);
  await mkdir(dir, { recursive: true });
  return dir;
}

const text = (v: unknown, max: number): string | undefined =>
  typeof v === "string" && v.trim() ? v.replace(/\s+/g, " ").trim().slice(0, max) : undefined;

/** One event from a screen, cleaned; null when it isn't one. */
function cleanEvent(raw: unknown): UsageEvent | null {
  if (!raw || typeof raw !== "object") return null;
  const v = raw as Record<string, unknown>;
  if (!USAGE_KINDS.includes(v.kind as UsageKind)) return null;
  const now = Date.now();
  const told = typeof v.at === "string" ? Date.parse(v.at) : NaN;
  const at = new Date(Number.isFinite(told) && Math.abs(told - now) <= CLOCK_SLACK_MS ? told : now).toISOString();
  const pathname = text(v.path, 120);
  if (!pathname || !pathname.startsWith("/")) return null;
  const event: UsageEvent = { at, kind: v.kind as UsageKind, path: pathname };
  const label = text(v.label, v.kind === "error" ? 160 : MAX_LABEL);
  if (label) event.label = label;
  if (typeof v.ms === "number" && Number.isFinite(v.ms) && v.ms >= 0) event.ms = Math.min(Math.round(v.ms), 7 * 86_400_000);
  const from = text(v.from, 120);
  if (from) event.from = from;
  return event;
}

/** Delete the days older than KEEP_DAYS, once a day. */
async function prune(dir: string, today: string): Promise<void> {
  if (g.__hearthUsagePruned === today) return;
  g.__hearthUsagePruned = today;
  const oldest = householdClock(new Date(Date.now() - KEEP_DAYS * 86_400_000)).date;
  for (const name of await readdir(dir).catch(() => [] as string[])) {
    const day = name.replace(/\.jsonl$/, "");
    if (DAY.test(day) && day < oldest) await unlink(path.join(dir, name)).catch(() => {});
  }
}

/** POST /api/usage : `{screen, device, events}` from a screen. */
export async function recordUsage(body: unknown): Promise<ActionResult> {
  if (!body || typeof body !== "object") return fail("Send the events as an object.", 400);
  const b = body as Record<string, unknown>;
  const screen = text(b.screen, 40) ?? "unknown";
  const device = text(b.device, 20) ?? "unknown";
  const raw = Array.isArray(b.events) ? b.events.slice(0, MAX_EVENTS_PER_BATCH) : [];
  const events = raw.map(cleanEvent).filter((e): e is UsageEvent => e !== null);
  if (events.length === 0) return ok({ kept: 0 });
  await recordLines(events.map((e) => ({ ...e, screen, device })));
  return ok({ kept: events.length });
}

/** Something Hearth did by itself (a light schedule ran): recorded beside the screens' events. */
export async function recordServerEvent(kind: string, label: string): Promise<void> {
  await recordLines([{ at: new Date().toISOString(), kind, label: label.slice(0, 160), screen: "server", device: "server", path: "/" }]).catch(() => {});
}

async function recordLines(lines: Record<string, unknown>[]): Promise<void> {
  const dir = await folder();
  // Grouped by the household day each happened on, one append at a time.
  const byDay = new Map<string, string[]>();
  for (const line of lines) {
    const day = householdClock(new Date(String(line.at))).date;
    byDay.set(day, [...(byDay.get(day) ?? []), JSON.stringify(line)]);
  }
  const sizes = (g.__hearthUsageSizes ??= new Map<string, number>());
  const write = (g.__hearthUsageWrite ?? Promise.resolve()).then(async () => {
    for (const [day, entries] of byDay) {
      const file = path.join(dir, `${day}.jsonl`);
      let size = sizes.get(day);
      if (size === undefined) size = await stat(file).then((s) => s.size, () => 0);
      if (size >= MAX_DAY_BYTES) {
        sizes.set(day, size);
        continue;
      }
      const chunk = entries.join("\n") + "\n";
      await appendFile(file, chunk, "utf8");
      size += Buffer.byteLength(chunk);
      if (size >= MAX_DAY_BYTES) console.error(`[usage] ${day} is full (${MAX_DAY_BYTES} bytes); the rest of the day isn't recorded.`);
      sizes.set(day, size);
    }
    // Only today and yesterday can still be written to.
    for (const day of sizes.keys()) if (!byDay.has(day) && sizes.size > 4) sizes.delete(day);
    await prune(dir, householdClock(new Date()).date);
  });
  g.__hearthUsageWrite = write.catch(() => {});
  await write;
}

/** GET /api/ember/bridge/usage?day= : one day's events, and which days there are. */
export async function readUsage(day: string | null): Promise<ActionResult> {
  const dir = await folder();
  const days = (await readdir(dir).catch(() => [] as string[]))
    .map((n) => n.replace(/\.jsonl$/, ""))
    .filter((d) => DAY.test(d))
    .sort();
  const wanted = day ?? householdClock(new Date()).date;
  if (!DAY.test(wanted)) return fail("day is YYYY-MM-DD.", 400);
  const raw = await readFile(path.join(dir, `${wanted}.jsonl`), "utf8").catch(() => "");
  const events = raw
    .split("\n")
    .filter(Boolean)
    .slice(0, MAX_LINES_READ)
    .map((line) => {
      try {
        return JSON.parse(line) as unknown;
      } catch {
        return null;
      }
    })
    .filter(Boolean);
  return ok({ day: wanted, days, events });
}
