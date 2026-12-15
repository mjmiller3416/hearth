import { getHousehold } from "@/lib/household";
import { resolveEventColorsFor } from "./config";
import type { CalendarEvent } from "./types";

// Who an UNTAGGED event is about, when its title says so. SERVER-ONLY (reads the
// household through env-backed config).
//
// Most events are made on a phone, in the maker's own Google calendar, with no
// Hearth tags: "Ollie dentist" typed by Maryann lands on her calendar and used
// to paint in HER color, so the wall said it was hers. A kid's item should wear
// the kid's color (UI handoff, 2026-12-14). So an untagged event on a grown-up's
// own calendar whose title names one or more of the kids is treated as about
// those kids: their colors, their faces, and their lens shows it (the owner's
// lens still does too). It is presentation only: the event stays where it is,
// nothing is written, and editing it still starts from its owner.
//
// Only kids, and only on a grown-up's calendar: a kid's own calendar is already
// theirs, a family-calendar event stays the family's, and naming a grown-up
// ("call Mitchell") is too often not about them.

interface Kid {
  key: string;
  /** Whole-word, case-insensitive match on the first name, "Ollie's" included. */
  pattern: RegExp;
}

let kidsCache: { kids: Kid[]; kidKeys: Set<string> } | null = null;

/** Escape a name for use inside a RegExp. */
function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** The kids and how to spot each one's name. Env-derived, so built once per process. */
function kids(): { kids: Kid[]; kidKeys: Set<string> } {
  if (kidsCache) return kidsCache;
  const list = getHousehold()
    .members.filter((m) => m.role === "kid")
    .map((m) => {
      const first = m.name.trim().split(/\s+/)[0] ?? "";
      return first
        ? { key: m.key, pattern: new RegExp(`(?<![\\p{L}\\p{N}])${escapeRegExp(first)}(?![\\p{L}\\p{N}])`, "iu") }
        : null;
    })
    .filter((k): k is Kid => k !== null);
  kidsCache = { kids: list, kidKeys: new Set(list.map((k) => k.key)) };
  return kidsCache;
}

/**
 * The kids an untagged event on `ownerKey`'s calendar is about, by its title,
 * in household order. Empty when the owner is a kid or there is no owner (the
 * family calendar), or when the title names no kid.
 */
export function kidsNamedIn(title: string, ownerKey: string | null): string[] {
  if (!ownerKey) return [];
  const { kids: list, kidKeys } = kids();
  if (kidKeys.has(ownerKey)) return [];
  return list.filter((k) => k.pattern.test(title)).map((k) => k.key);
}

/**
 * The people-and-color fields every normalized event carries: `colors` from
 * the tags, else the kids its title names, else the owning calendar (see
 * `resolveEventColorsFor`), plus `aboutKeys` when the kids were what decided.
 */
export function eventColoring(
  title: string,
  memberKeys: string[],
  calendarId: string,
  defaultMemberKey: string | null,
): Pick<CalendarEvent, "colors" | "aboutKeys"> {
  const about = memberKeys.length === 0 ? kidsNamedIn(title, defaultMemberKey) : [];
  if (about.length > 0) {
    return { colors: resolveEventColorsFor(about, calendarId, defaultMemberKey), aboutKeys: about };
  }
  return { colors: resolveEventColorsFor(memberKeys, calendarId, defaultMemberKey) };
}
