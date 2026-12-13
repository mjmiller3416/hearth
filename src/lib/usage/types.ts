// The record of how the screens are used (the family's ask, 2026-12-13:
// "Full usage needs tracked... we can use this data to help improve the app").
// Client-safe. Voice is recorded by the bridge (ember_bridge/usage.py); this is
// the screens' half: pages, taps and page errors.
//
// What a tap records is the control's own label (its aria-label or visible
// text), never what was typed: the on-screen keyboard, the PIN keypad and text
// fields are left out (`data-no-usage`).

export type UsageKind = "page" | "tap" | "error";

export const USAGE_KINDS: readonly UsageKind[] = ["page", "tap", "error"];

/** One thing a screen saw. */
export interface UsageEvent {
  /** When (ISO). */
  at: string;
  kind: UsageKind;
  /** The page it happened on ("/kitchen"). */
  path: string;
  /** A tap: the control's label. An error: its message. */
  label?: string;
  /** A page: how long the screen was on the page before this one, in ms. */
  ms?: number;
  /** A page: the page before. */
  from?: string;
}

/** POST /api/usage */
export interface UsageBatch {
  /** A random id per browser, so one screen's events can be followed. */
  screen: string;
  /** wall, phone or personal. */
  device: string;
  events: UsageEvent[];
}

export const MAX_EVENTS_PER_BATCH = 200;
export const MAX_LABEL = 80;
