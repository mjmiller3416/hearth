import { EMBER_ONLY_TOOLS, TOOLS, type ToolDef } from "@/lib/mcp/tools";
import { hasSpotifyApp } from "@/lib/spotify/config";
import { noteChanged } from "./changes";
import { addHubEvent } from "./hub";

// The Hearth tools Ember may use, and running one for the bridge. SERVER-ONLY.
//
// Ember gets what a person standing at the wall can do by touch, and no more.
// It uses the same registry as the ChatGPT connector (so the same action
// functions and the same allowlists), minus the tools that are parent-only
// there: the connector is behind a password a parent typed, but Ember listens
// to whoever is in the room. Music goes the other way: Ember has it and the
// connector doesn't (EMBER_ONLY_TOOLS).

const NOT_FOR_EMBER = new Set([
  // Money: the connector trusts a signed-in parent; a voice in the living room isn't one.
  "get_allowance",
  "set_allowance_balance",
  // One person's own phone alarms (Maryann's), run as her Google account.
  "get_event_reminders",
  "update_event_reminders",
  "check_appointment_reminders",
]);

/** The tools offered to Ember. */
export function emberTools(): ToolDef[] {
  const shared = TOOLS.filter((t) => !NOT_FOR_EMBER.has(t.name));
  // Music is offered only once the household's Spotify app is on the server,
  // so until then Ember simply has no music tools to reach for.
  return hasSpotifyApp() ? [...shared, ...EMBER_ONLY_TOOLS] : shared;
}

/** The list as the bridge receives it (docs/ember.md). */
export function describeTools() {
  return emberTools().map((t) => ({
    name: t.name,
    title: t.title,
    description: t.description,
    input_schema: t.inputSchema,
    read_only: t.annotations.readOnlyHint,
  }));
}

/** Which part of the screen a route belongs to, for the "changed" event. */
function areaOf(route: string): string | null {
  const path = route.split(" ")[1] ?? "";
  if (path.startsWith("/api/calendar")) return "calendar";
  if (path.startsWith("/api/tasks")) return "chores";
  if (path.startsWith("/api/meals")) return "meals";
  if (path.startsWith("/api/shopping")) return "shopping";
  if (path.startsWith("/api/amazon")) return "amazon";
  if (path.startsWith("/api/ember/timers")) return "timers";
  if (path.startsWith("/api/music")) return "music";
  return null;
}

export type ToolOutcome =
  | { found: false }
  | { found: true; ok: true; status: number; result: unknown }
  | { found: true; ok: false; status: number; error: string };

/**
 * Run one tool for the bridge. A refusal (4xx/5xx from the action) is an
 * answer for Claude to read, not a failure of this call. When a tool that
 * writes succeeded, the turn's screen is told which areas to refresh; with no
 * turn (`turnId` null: a Voice PE puck's), every screen is, a little later.
 */
export async function runTool(name: string, args: unknown, turnId: string | null, speaker: string | null = null): Promise<ToolOutcome> {
  const tool = emberTools().find((t) => t.name === name);
  if (!tool) return { found: false };
  let result;
  try {
    result = await tool.run(args && typeof args === "object" ? (args as Record<string, unknown>) : {}, { speaker });
  } catch (err) {
    console.error(`[ember] tool ${name} threw:`, err);
    return { found: true, ok: false, status: 500, error: "That didn't work. Something went wrong on Hearth's side." };
  }
  if (result.status >= 400) {
    const body = result.body as { error?: unknown } | null;
    const error = typeof body?.error === "string" ? body.error : "That was refused.";
    // A refusal can still carry detail worth reading (which timers are running).
    return { found: true, ok: false, status: result.status, error: body && Object.keys(body).length > 1 ? JSON.stringify(body) : error };
  }
  if (!tool.annotations.readOnlyHint) {
    const areas = [...new Set(tool.routes.map(areaOf).filter((a): a is string => a !== null))];
    if (areas.length > 0) {
      // A screen's turn hears it on its own stream. A turn the hub never saw
      // (a puck's) has none, so every screen picks it up with its next timers
      // poll; so does a turn that was stopped or had already ended when its
      // tool finished (the change still happened, and the page showed the old list).
      if (!turnId || !addHubEvent(turnId, { type: "changed", areas })) noteChanged(areas);
    }
  }
  return { found: true, ok: true, status: result.status, result: result.body };
}
