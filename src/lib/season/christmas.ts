// The Christmas theme's calendar. Pure functions, shared by the server (which
// decides whether the theme is on) and the screens (the countdown).
//
// The theme is on by itself from December 1 to January 6 (household dates).
// Settings → Setup → Christmas can turn it on or off by hand; that choice holds
// for the season it was made in only, so turning it off after Christmas doesn't
// keep it off next December, and turning it on in November doesn't leave it on
// in February.

/** What Settings stored: on or off, for one season (the year its December falls in). */
export interface ChristmasChoice {
  on: boolean;
  season: number;
}

/** What a screen needs to know. */
export interface SeasonState {
  /** The theme is showing. */
  christmas: boolean;
  /** Whether that is someone's choice in Settings (true) or the dates (false). */
  chosen: boolean;
}

/** Dates are household wall-clock dates: pass a `zonedNow()` Date (its LOCAL fields are the household's). */
export function seasonOf(now: Date): number {
  // January and the rest of winter belong to the December before.
  return now.getMonth() >= 6 ? now.getFullYear() : now.getFullYear() - 1;
}

/** December 1 to January 6, inclusive. */
export function inChristmasWindow(now: Date): boolean {
  const month = now.getMonth();
  return month === 11 || (month === 0 && now.getDate() <= 6);
}

/** Is the theme on: this season's choice in Settings if there is one, else the dates. */
export function christmasState(now: Date, choice: ChristmasChoice | null): SeasonState {
  if (choice && choice.season === seasonOf(now)) return { christmas: choice.on, chosen: true };
  return { christmas: inChristmasWindow(now), chosen: false };
}

/**
 * Whole days from `now`'s date to the next December 25 (0 on Christmas Day).
 * Counted on calendar dates, so the number changes at midnight, not at the
 * hour Christmas Eve began.
 */
export function daysToChristmas(now: Date): number {
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  let christmas = Date.UTC(now.getFullYear(), 11, 25);
  if (christmas < today) christmas = Date.UTC(now.getFullYear() + 1, 11, 25);
  return Math.round((christmas - today) / 86_400_000);
}

/** Is it December 25 (household date)? The day everything goes over the top. */
export function isChristmasDay(now: Date): boolean {
  return now.getMonth() === 11 && now.getDate() === 25;
}

/** The hour on Christmas morning the big present wraps itself up again, and before which it is silent. */
export const PRESENT_MORNING_HOUR = 5;

/**
 * Which present is on the screens now. There are two: one from midnight and a
 * fresh one from 5 AM, so whoever is still up at midnight can open theirs
 * without spoiling the one the kids find in the morning. A screen stores the
 * name of the last one it opened.
 */
export function presentId(now: Date): string {
  return `${now.getFullYear()}-${now.getHours() < PRESENT_MORNING_HOUR ? "midnight" : "morning"}`;
}

/** Seconds left to Christmas during its last ten seconds (10..1), else null. */
export function lastSeconds(now: Date): number | null {
  if (now.getMonth() !== 11 || now.getDate() !== 24 || now.getHours() !== 23 || now.getMinutes() !== 59) return null;
  const left = 60 - now.getSeconds();
  return left <= 10 ? left : null;
}

/** The countdown line for the screens, or null when there is nothing to count (after Christmas). */
export function christmasLine(now: Date): string | null {
  const days = daysToChristmas(now);
  if (days === 0) return "Merry Christmas!";
  if (days === 1) return "Christmas Eve! 1 more sleep";
  if (days <= 40) return `${days} sleeps till Christmas`;
  // After the 25th the next one is a year away: no countdown, just the season.
  if (now.getMonth() === 11) return "Happy holidays!";
  if (now.getMonth() === 0 && now.getDate() <= 6) return "Happy New Year!";
  return null;
}
