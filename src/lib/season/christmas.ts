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
