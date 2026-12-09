import { createHash, timingSafeEqual } from "node:crypto";

// Authentication for Ember's bridge (every /api/ember/bridge/* route).
//
// The bridge is the half of Ember that runs on the home server: it takes each
// turn from here, does the listening, thinking and speaking, and posts the
// pieces back (docs/ember.md). It has its own bearer token. Accepted tokens are
// SHA-256 digests in HEARTH_EMBER_BRIDGE_SHA256 (comma-separated hex, so one can
// be rotated). Unset → Ember is off: every Ember route answers 404 and no screen
// shows the microphone. The token opens nothing else in Hearth. Make one with
// `python -m ember_bridge token` (it prints only the digest).

const ENV = "HEARTH_EMBER_BRIDGE_SHA256";
const HEX64 = /^[0-9a-f]{64}$/;

function acceptedDigests(): Buffer[] {
  return (process.env[ENV] ?? "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter((s) => HEX64.test(s))
    .map((s) => Buffer.from(s, "hex"));
}

/** True when a bridge token is set, i.e. Ember is meant to be on. */
export function emberConfigured(): boolean {
  return acceptedDigests().length > 0;
}

function tokenAccepted(token: string): boolean {
  const presented = createHash("sha256").update(token, "utf8").digest();
  let match = false;
  // Compare against every digest (no early exit) so timing can't tell which.
  for (const digest of acceptedDigests()) {
    if (timingSafeEqual(presented, digest)) match = true;
  }
  return match;
}

/**
 * Route gate for the bridge. Returns a Response to send back (404 when Ember is
 * off, 401 for a bad or missing token) or null to proceed. Call as the route
 * handler's first statement.
 */
export async function requireEmberBridge(req: Request): Promise<Response | null> {
  if (!emberConfigured()) return new Response("Not Found", { status: 404 });
  const match = /^Bearer\s+(\S+)\s*$/i.exec(req.headers.get("authorization") ?? "");
  if (!match || !tokenAccepted(match[1])) {
    return new Response(JSON.stringify({ error: "A valid Ember bridge token is required." }), {
      status: 401,
      headers: { "content-type": "application/json", "www-authenticate": 'Bearer realm="hearth-ember"' },
    });
  }
  return null;
}
