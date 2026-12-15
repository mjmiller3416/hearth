import { NOTIFICATION_LIMITS, type NotificationLevel, type OfficeNotification } from "./types";

// Reading Mission Control's notification list. SERVER-ONLY in use (no secrets
// here, but nothing on a screen should parse a feed).
//
// Like parseGlance, it keeps only the fields Hearth knows, as plain single
// lines within their limits, and drops everything else: an extra field Mission
// Control may add one day never reaches a screen without a change here.

/** The version of Mission Control's notification list this reads. */
export const NOTIFICATIONS_SCHEMA = 1;

const LEVELS: NotificationLevel[] = ["info", "attention", "urgent"];

/** One line of text: no control characters, collapsed spaces, cut to `max`. */
function line(value: unknown, max: number): string | null {
  if (typeof value !== "string") return null;
  const clean = value.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim();
  if (!clean) return null;
  return clean.length > max ? `${clean.slice(0, max - 1).trimEnd()}…` : clean;
}

function iso(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
}

export interface ParsedNotifications {
  generatedAt: string;
  notifications: OfficeNotification[];
}

/**
 * The list Mission Control sent, or null when it isn't one (wrong schema, no
 * time, no list). Entries without an id, title, known level or time are
 * skipped; at most NOTIFICATION_LIMITS.count are kept, newest first.
 * `generated_at` (as the glance sends it) and `generatedAt` are both read.
 */
export function parseNotifications(input: unknown): ParsedNotifications | null {
  if (!input || typeof input !== "object") return null;
  const raw = input as Record<string, unknown>;
  if (raw.schema !== NOTIFICATIONS_SCHEMA) return null;
  const generatedAt = iso(raw.generated_at ?? raw.generatedAt);
  if (!generatedAt || !Array.isArray(raw.notifications)) return null;

  const out: OfficeNotification[] = [];
  const seen = new Set<string>();
  // Read a few more than are kept, so skipped entries don't shorten the list.
  for (const entry of raw.notifications.slice(0, NOTIFICATION_LIMITS.count * 3)) {
    if (!entry || typeof entry !== "object") continue;
    const n = entry as Record<string, unknown>;
    const id = line(n.id, 80);
    const title = line(n.title, NOTIFICATION_LIMITS.title);
    const at = iso(n.at);
    if (!id || !title || !at || seen.has(id)) continue;
    if (!LEVELS.includes(n.level as NotificationLevel)) continue;
    seen.add(id);
    out.push({ id, title, body: line(n.body, NOTIFICATION_LIMITS.body), level: n.level as NotificationLevel, at });
  }
  out.sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  return { generatedAt, notifications: out.slice(0, NOTIFICATION_LIMITS.count) };
}
