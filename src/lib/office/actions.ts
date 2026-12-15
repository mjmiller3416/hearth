import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { officeFeedConfigured } from "./auth";
import { parseNotifications } from "./notifications";
import {
  OFFICE_STALE_MS,
  type NotificationsPayload,
  type OfficeNotification,
  type OfficeGlance,
  type OfficePayload,
  type OfficePerson,
  type OfficePresence,
} from "./types";

// The Office summary: taking one in from Mission Control and handing the latest
// to a screen. SERVER-ONLY.
//
// Nothing is written to disk. The summary is a minute old at most and Mission
// Control sends the next one regardless, so after a restart the tile simply
// waits for it. It is held on globalThis so every route in this process sees
// the same copy.

interface Held {
  glance: OfficeGlance;
  receivedAt: number;
}

/** Mission Control's current notifications (the only text it sends; see types). */
interface HeldNotifications {
  notifications: OfficeNotification[];
  receivedAt: number;
}

const store = globalThis as typeof globalThis & {
  __hearthOffice?: { latest: Held | null; notifications?: HeldNotifications | null };
};
store.__hearthOffice ??= { latest: null };
store.__hearthOffice.notifications ??= null;

const PRESENCE: OfficePresence[] = ["working", "away", "unavailable"];
/** The version of Mission Control's summary this reads (`SCHEMA` in its office/glance.py). */
const OFFICE_SCHEMA = 1;
const MAX_STAFF = 24;

/** True in development when HEARTH_OFFICE_MOCK=1: a canned summary, no feed. */
function officeMockOn(): boolean {
  return process.env.NODE_ENV !== "production" && process.env.HEARTH_OFFICE_MOCK === "1";
}

/** Where the Office opens for Mitchell (a tailnet address), when one is set. */
function openUrl(): string | null {
  const url = process.env.HEARTH_OFFICE_URL?.trim();
  return url && /^https:\/\//.test(url) ? url : null;
}

/** A short single-line label: no control characters, no surprises. */
function label(value: unknown, max: number): string | null {
  if (typeof value !== "string") return null;
  const clean = value.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim();
  return clean ? clean.slice(0, max) : null;
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? Math.max(0, Math.min(999, Math.floor(value))) : 0;
}

function isoOrNull(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
}

/**
 * Read Mission Control's summary (snake_case on the wire) into the shape the
 * screens use, keeping only the fields Hearth knows and dropping anything
 * else. Returns null when it isn't a summary at all.
 */
function parseGlance(input: unknown): OfficeGlance | null {
  if (!input || typeof input !== "object") return null;
  const raw = input as Record<string, unknown>;
  // Mission Control numbers the shape (`schema`, sent since its first push);
  // one Hearth doesn't know, or none at all, is refused, not guessed at.
  if (raw.schema !== OFFICE_SCHEMA) return null;
  const generatedAt = isoOrNull(raw.generated_at);
  if (!generatedAt || !Array.isArray(raw.staff)) return null;
  const needs = (raw.needs_you && typeof raw.needs_you === "object" ? raw.needs_you : {}) as Record<string, unknown>;

  const staff: OfficePerson[] = [];
  for (const entry of raw.staff.slice(0, MAX_STAFF)) {
    if (!entry || typeof entry !== "object") continue;
    const p = entry as Record<string, unknown>;
    const id = label(p.id, 40);
    // First name only, whatever was sent.
    const name = label(p.name, 40)?.split(" ")[0] ?? null;
    if (!id || !name) continue;
    staff.push({
      id,
      name,
      title: label(p.title, 60) ?? "",
      presence: PRESENCE.includes(p.presence as OfficePresence) ? (p.presence as OfficePresence) : "unavailable",
      lead: p.lead === true,
    });
  }

  return {
    generatedAt,
    paused: raw.paused === true,
    held: raw.held === true,
    openNow: raw.open_now !== false,
    backAt: isoOrNull(raw.back_at),
    working: count(raw.working),
    questions: count(needs.questions),
    approvals: count(needs.approvals),
    staff,
  };
}

/** POST /api/office/glance: Mission Control hands over the latest summary. */
export async function receiveGlance(input: unknown): Promise<ActionResult> {
  const glance = parseGlance(input);
  if (!glance) return fail("That isn't an Office summary.", 400);
  store.__hearthOffice!.latest = { glance, receivedAt: Date.now() };
  return noContent();
}

function mockGlance(): OfficeGlance {
  return {
    generatedAt: new Date().toISOString(),
    paused: false,
    held: false,
    openNow: true,
    backAt: null,
    working: 2,
    questions: 1,
    approvals: 2,
    staff: [
      { id: "chief", name: "Dana", title: "Chief of Staff", presence: "working", lead: true },
      { id: "admin", name: "Rosa", title: "Office Administrator", presence: "away", lead: false },
      { id: "estimator", name: "Gus", title: "Estimator", presence: "working", lead: false },
      { id: "billing", name: "Owen", title: "Accounts & Billing", presence: "away", lead: false },
      { id: "marketing", name: "Jade", title: "Marketing", presence: "unavailable", lead: false },
    ],
  };
}

/** GET /api/office: the latest summary, for Mitchell's page. */
export async function officeGlance(): Promise<ActionResult> {
  if (officeMockOn()) {
    const payload: OfficePayload = {
      configured: true,
      glance: mockGlance(),
      receivedAt: new Date().toISOString(),
      stale: false,
      openUrl: openUrl(),
    };
    return ok(payload);
  }
  const latest = store.__hearthOffice!.latest;
  const payload: OfficePayload = {
    configured: officeFeedConfigured(),
    glance: latest?.glance ?? null,
    receivedAt: latest ? new Date(latest.receivedAt).toISOString() : null,
    stale: latest ? Date.now() - latest.receivedAt > OFFICE_STALE_MS : false,
    openUrl: openUrl(),
  };
  return ok(payload);
}

// ── Notifications ───────────────────────────────────────────────────────────

/**
 * POST /api/office/notifications: Mission Control hands over its whole current
 * list, which replaces the last. Held in memory only; logged as a count, never
 * as text.
 */
export async function receiveNotifications(input: unknown): Promise<ActionResult> {
  const parsed = parseNotifications(input);
  if (!parsed) return fail("That isn't a notification list.", 400);
  const before = store.__hearthOffice!.notifications?.notifications.length ?? null;
  store.__hearthOffice!.notifications = { notifications: parsed.notifications, receivedAt: Date.now() };
  if (before !== parsed.notifications.length) {
    console.log(`[office] notifications: ${parsed.notifications.length} held (was ${before ?? "none"})`);
  }
  return noContent();
}

function mockNotifications(): OfficeNotification[] {
  const ago = (min: number) => new Date(Date.now() - min * 60_000).toISOString();
  return [
    { id: "mock-1", title: "Approve the Smith change order", body: "Dana drafted it from this morning's call.", level: "urgent", at: ago(4) },
    { id: "mock-2", title: "Two questions from Gus", body: "About the Lee deck's stair count.", level: "attention", at: ago(38) },
    { id: "mock-3", title: "Bank sync finished", body: null, level: "info", at: ago(95) },
    { id: "mock-4", title: "Rosa sent the weekly schedule", body: "Five days booked, one open.", level: "info", at: ago(60 * 5) },
    { id: "mock-5", title: "Server backup done", body: "Nightly backup took 6 minutes.", level: "info", at: ago(60 * 9) },
  ];
}

/** GET /api/office/notifications: the latest list, for the tile on Mitchell's page. */
export async function officeNotifications(): Promise<ActionResult> {
  if (officeMockOn()) {
    const payload: NotificationsPayload = {
      configured: true,
      notifications: mockNotifications(),
      receivedAt: new Date().toISOString(),
      stale: false,
      openUrl: openUrl(),
    };
    return ok(payload);
  }
  const held = store.__hearthOffice!.notifications ?? null;
  const payload: NotificationsPayload = {
    configured: officeFeedConfigured(),
    notifications: held?.notifications ?? [],
    receivedAt: held ? new Date(held.receivedAt).toISOString() : null,
    stale: held ? Date.now() - held.receivedAt > OFFICE_STALE_MS : false,
    openUrl: openUrl(),
  };
  return ok(payload);
}
