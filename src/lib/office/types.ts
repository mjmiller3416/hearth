// The Office at a glance: Mission Control's AI staff, as Mitchell's own page on
// Home shows them. Client-safe. Mission Control runs on the home server and is
// not reachable from here, so it PUSHES this summary to Hearth about once a
// minute (POST /api/office/glance); Hearth only ever holds the latest one.
//
// It is deliberately small and free of anything anyone wrote: first names,
// job titles, who is working, and how many things wait on Mitchell. No task
// titles, no messages, no client names. It is shown on a family screen.

export type OfficePresence = "working" | "away" | "unavailable";

export interface OfficePerson {
  id: string;
  /** First name only. */
  name: string;
  title: string;
  presence: OfficePresence;
  /** The lead (Chief of Staff): listed first. */
  lead: boolean;
}

export interface OfficeGlance {
  /** When Mission Control built this, ISO. */
  generatedAt: string;
  /** "Pause everyone" is on. */
  paused: boolean;
  /** Work is held for a reason outside the Office (sign-in or plan limit). */
  held: boolean;
  /** Inside the Office's hours of operation. */
  openNow: boolean;
  /** When the staff are next in, ISO, while closed. */
  backAt: string | null;
  /** How many people have work in progress. */
  working: number;
  /** Questions waiting on Mitchell. */
  questions: number;
  /** Approvals waiting on Mitchell. */
  approvals: number;
  staff: OfficePerson[];
}

export interface OfficePayload {
  /** False until the feed's token is set (the tile says "isn't connected"). */
  configured: boolean;
  /** The latest summary, or null when Mission Control hasn't sent one yet. */
  glance: OfficeGlance | null;
  /** When Hearth last heard from Mission Control, ISO. */
  receivedAt: string | null;
  /** True when the latest summary is too old to trust as "right now". */
  stale: boolean;
  /** Where the Office opens (a tailnet address: only Mitchell's own devices reach it). */
  openUrl: string | null;
}

/** A summary older than this is shown as "last heard from at…", not as now. */
export const OFFICE_STALE_MS = 5 * 60_000;
