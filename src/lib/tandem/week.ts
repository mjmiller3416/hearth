import { dateFormat } from "@/lib/intl";
import type { ScheduleActivity } from "./types";

// Date, time, and layout helpers for the Schedule view. Pure and client-safe:
// the route, the mock, and the view all share them. Dates are "YYYY-MM-DD" in the
// local calendar and times are 24h "HH:MM", matching Tandem.

/** Local-calendar "YYYY-MM-DD" (toISOString would shift to UTC). */
export function isoDate(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

/** "YYYY-MM-DD" → local midnight, or null if malformed. */
export function parseIsoDate(iso: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return null;
  const [y, m, d] = iso.split("-").map(Number);
  const date = new Date(y, m - 1, d);
  return date.getMonth() === m - 1 ? date : null;
}

export function addDays(iso: string, days: number): string {
  const date = parseIsoDate(iso) ?? new Date();
  date.setDate(date.getDate() + days);
  return isoDate(date);
}

/** Monday of the week containing `iso` (Tandem's rule: Sat/Sun → the week before). */
export function mondayOf(iso: string): string {
  const date = parseIsoDate(iso) ?? new Date();
  return addDays(isoDate(date), -((date.getDay() + 6) % 7));
}

/**
 * The week the wall should rest on. On a weekday that's this week; on Saturday
 * or Sunday it's the coming week, because nothing in Tandem happens on weekends
 * and the useful glance is "what's Monday look like".
 */
export function restingMonday(today: string): string {
  const day = parseIsoDate(today)?.getDay() ?? 1;
  return day === 0 || day === 6 ? addDays(mondayOf(today), 7) : mondayOf(today);
}

/** The five weekdays starting at `monday`. */
export function weekdays(monday: string): string[] {
  return [0, 1, 2, 3, 4].map((i) => addDays(monday, i));
}

/** "HH:MM" → minutes since midnight. */
export function toMinutes(time: string): number {
  const [h, m] = time.split(":").map(Number);
  return h * 60 + m;
}

/** "13:05" → "1:05". The am/pm is left off; blocks sit on a labeled hour axis. */
export function shortTime(time: string): string {
  const minutes = toMinutes(time);
  const h = Math.floor(minutes / 60) % 12 || 12;
  return `${h}:${String(minutes % 60).padStart(2, "0")}`;
}

/** 13 → "1 PM". */
export function hourLabel(hour: number): string {
  return `${hour % 12 || 12} ${hour < 12 ? "AM" : "PM"}`;
}

/** "Sep 21 – 25", or "Sep 28 – Oct 2" across months. */
export function weekRangeLabel(monday: string): string {
  const start = parseIsoDate(monday) ?? new Date();
  const end = parseIsoDate(addDays(monday, 4)) ?? new Date();
  const fmt = (d: Date) => dateFormat({ month: "short", day: "numeric" }, "en-US").format(d);
  const endLabel = start.getMonth() === end.getMonth() ? String(end.getDate()) : fmt(end);
  return `${fmt(start)} – ${endLabel}`;
}

// ── Visible hours ───────────────────────────────────────────────────────────
// Tandem allows 8 AM – 10 PM, but a school week rarely spans all of it. The grid
// fits the week's earliest start and latest end, padded out to whole hours, so
// the blocks stay large enough to read from across the room. It used to start
// at 8 AM whatever the week held (an empty first hour on a 9 o'clock week,
// UI handoff 2026-12-14). A short week still spans a few hours, so one class
// isn't a screen-tall block.
const DEFAULT_FIRST_HOUR = 8;
const DEFAULT_LAST_HOUR = 15;
const MIN_SPAN_HOURS = 4;
const EARLIEST_HOUR = 0;
const LATEST_HOUR = 24;

/** [firstHour, lastHour] for the grid, both whole hours. */
export function visibleHours(activities: ScheduleActivity[]): [number, number] {
  if (activities.length === 0) return [DEFAULT_FIRST_HOUR, DEFAULT_LAST_HOUR];
  let first = Math.floor(Math.min(...activities.map((a) => toMinutes(a.start))) / 60);
  let last = Math.ceil(Math.max(...activities.map((a) => toMinutes(a.end))) / 60);
  if (last - first < MIN_SPAN_HOURS) {
    last = Math.min(first + MIN_SPAN_HOURS, LATEST_HOUR);
    first = Math.max(EARLIEST_HOUR, Math.min(first, last - MIN_SPAN_HOURS));
  }
  return [first, last];
}

// ── Titles ──────────────────────────────────────────────────────────────────
// Tandem names arrive as typed, often copied from Connexus: "Math LiveLesson -
// Ms. Rivera", "CANCELED: Language Arts LiveLesson". On a narrow block the
// word "LiveLesson" pushed the subject and teacher off the end, and a canceled
// class looked like any other. The view shows the useful words first and draws
// "live" and "canceled" itself (a camera mark; struck through and dimmed).

export interface SchoolTitle {
  /** The name with the "LiveLesson" and "canceled" words taken out. */
  title: string;
  /** Named as canceled ("CANCELED: …", "(cancelled)", "… - canceled"). */
  canceled: boolean;
  /** A live lesson: Tandem's flag, or "LiveLesson"/"live lesson"/"live class" in the name. */
  live: boolean;
}

const CANCELED_WORD = /\(?\s*\bcancell?ed\b\s*\)?/i;
const LIVE_WORDS = /\blive\s*(?:lessons?|class(?:es)?)\b/i;
// Separators left dangling once a word is gone: "Math - " or ": Science".
const EDGE_SEPARATORS = /^[\s:;,|·•\-–—]+|[\s:;,|·•\-–—]+$/g;

/** "CANCELED: Math LiveLesson - Ms. Rivera" → "Math - Ms. Rivera", canceled, live. */
export function schoolTitle(activity: Pick<ScheduleActivity, "name" | "liveLesson">): SchoolTitle {
  let text = activity.name;
  const canceled = CANCELED_WORD.test(text);
  if (canceled) text = text.replace(new RegExp(CANCELED_WORD.source, "gi"), " ");
  const liveWord = LIVE_WORDS.test(text);
  if (liveWord) text = text.replace(new RegExp(LIVE_WORDS.source, "gi"), " ");
  text = text
    .replace(/\s+/g, " ")
    // A separator left doubled where a word was: "Math - - Rivera", "Math : - Rivera".
    .replace(/\s*([:\-–—|·•])\s*(?:[:\-–—|·•]\s*)+/g, " $1 ")
    .replace(/\s+([:,])/g, "$1")
    .replace(/\(\s*\)/g, "")
    .replace(EDGE_SEPARATORS, "")
    .replace(/\s+/g, " ")
    .trim();
  return {
    title: text || activity.name.trim(),
    canceled,
    live: activity.liveLesson === true || liveWord,
  };
}

// ── Overlap layout (mirrors Tandem's layoutLane) ────────────────────────────

export interface PlacedActivity {
  activity: ScheduleActivity;
  /** 0-based column within its overlap group. */
  column: number;
  /** How many columns its overlap group needs. */
  columns: number;
}

/**
 * Lay out one lane (one child, one day) so overlapping blocks sit side by side.
 * Blocks are grouped into clusters of transitively overlapping blocks; each takes
 * the first free column at its start, and the cluster shares one column count.
 * Back-to-back blocks (10:00 end, 10:00 start) don't overlap.
 */
export function layoutLane(activities: ScheduleActivity[]): PlacedActivity[] {
  const sorted = [...activities].sort(
    (a, b) =>
      toMinutes(a.start) - toMinutes(b.start) ||
      toMinutes(b.end) - toMinutes(a.end) ||
      a.id.localeCompare(b.id),
  );

  const placed: PlacedActivity[] = [];
  let cluster: PlacedActivity[] = [];
  let columnEnds: number[] = [];
  let clusterEnd = -1;

  const closeCluster = () => {
    for (const item of cluster) item.columns = columnEnds.length;
    cluster = [];
    columnEnds = [];
  };

  for (const activity of sorted) {
    const start = toMinutes(activity.start);
    const end = toMinutes(activity.end);
    if (start >= clusterEnd) closeCluster();
    clusterEnd = Math.max(clusterEnd, end);

    let column = columnEnds.findIndex((columnEnd) => columnEnd <= start);
    if (column === -1) {
      column = columnEnds.length;
      columnEnds.push(end);
    } else {
      columnEnds[column] = end;
    }

    const item = { activity, column, columns: 1 };
    cluster.push(item);
    placed.push(item);
  }
  closeCluster();
  return placed;
}
