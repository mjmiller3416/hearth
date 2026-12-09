// The hours a screen goes dark (Settings → This screen). A per-device
// preference, stored as "HH:MM-HH:MM" (off, then back on) on the household
// clock. Client-safe and pure: the keeper that acts on it is ScreenSleep.

export interface ScreenSchedule {
  /** When the screen goes dark, "HH:MM" (24h). */
  off: string;
  /** When it comes back, "HH:MM" (24h). */
  on: string;
}

/** What turning the schedule on starts with. */
export const DEFAULT_SCREEN_SCHEDULE: ScreenSchedule = { off: "22:00", on: "06:00" };

/** The step the Settings controls move a time by. */
export const SCREEN_SCHEDULE_STEP_MIN = 15;

/** Fired on `window` with `detail: boolean` whenever the screen goes dark or wakes. */
export const SCREEN_SLEEP_EVENT = "hearth:screen-sleep";

/** Fired on `window` to ask a sleeping screen to wake (see `wakeScreen`). */
export const SCREEN_WAKE_EVENT = "hearth:screen-wake";

/**
 * Wake the screen if it is in its off hours, as a touch would: for things that
 * happen without one (a timer ringing, Ember answering to its name). It goes
 * dark again by itself after a couple of quiet minutes.
 */
export function wakeScreen(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SCREEN_WAKE_EVENT));
}

const TIME = /^([01]\d|2[0-3]):([0-5]\d)$/;

/** "HH:MM" → minutes since midnight. */
export function minutesOf(hhmm: string): number {
  const [h, m] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

/** The stored preference as a schedule, or null when there is none (or it's malformed). */
export function parseScreenSchedule(pref: string | null): ScreenSchedule | null {
  if (!pref) return null;
  const [off, on] = pref.split("-");
  if (!off || !on || !TIME.test(off) || !TIME.test(on)) return null;
  return { off, on };
}

export function formatScreenSchedule(schedule: ScreenSchedule): string {
  return `${schedule.off}-${schedule.on}`;
}

/**
 * Is the screen meant to be dark at `at` (minutes since midnight)? The window
 * usually wraps midnight (22:00 to 06:00). Equal times mean never.
 */
export function isScreenOff(schedule: ScreenSchedule, at: number): boolean {
  const off = minutesOf(schedule.off);
  const on = minutesOf(schedule.on);
  if (off === on) return false;
  return off > on ? at >= off || at < on : at >= off && at < on;
}

/** Move a time by `delta` minutes, wrapping round the day. */
export function shiftTime(hhmm: string, delta: number): string {
  const total = (((minutesOf(hhmm) + delta) % 1440) + 1440) % 1440;
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

/** "22:00" → "10:00 PM". */
export function clockLabel(hhmm: string): string {
  const total = minutesOf(hhmm);
  const h = Math.floor(total / 60);
  return `${h % 12 || 12}:${String(total % 60).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}
