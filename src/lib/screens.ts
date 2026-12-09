import "server-only";
import { headers } from "next/headers";

// Which browsers have Hearth open, said once each in the server's log.
//
// A wall display usually runs Hearth inside a kiosk app's built-in browser (an
// Android WebView), and what that app allows (the microphone, protected music)
// decides what works there. A WebView says which app it belongs to: it adds
// `X-Requested-With: <the app's package name>` to its requests. Railway's
// request log keeps the user agent but not that header, so it is written here,
// once for each distinct browser per process, for whoever is working out why
// something doesn't work on the wall. Nothing is stored and nothing in it
// identifies a person.

const store = globalThis as unknown as { __hearthScreensSeen?: Set<string> };
/** Enough for a household; past this nothing more is noted until a restart. */
const MOST_SCREENS = 50;

/** A header's value made safe to put on one log line. */
function plain(value: string | null, most: number): string {
  return (value ?? "").replace(/[^\x20-\x7e]|"/g, "").slice(0, most);
}

/**
 * Note the browser behind this request, and the app it runs inside when it
 * says, the first time it is seen. Call it after the route's guard. It never
 * fails the request.
 */
export async function noteScreen(): Promise<void> {
  try {
    const h = await headers();
    const browser = plain(h.get("user-agent"), 200);
    const inside = plain(h.get("x-requested-with"), 100);
    const key = `${browser}|${inside}`;
    const seen = (store.__hearthScreensSeen ??= new Set());
    if (seen.has(key) || seen.size >= MOST_SCREENS) return;
    seen.add(key);
    console.log(`[screen] browser="${browser}" inside="${inside || "(not said)"}"`);
  } catch {
    // A note for the log is never worth a failed request.
  }
}
