import { createHash, timingSafeEqual } from "node:crypto";

// Authentication for the Office feed (POST /api/office/glance).
//
// The summary is pushed by Mission Control on the home server, not by a paired
// browser, so it has its own bearer token made for that one job: it can hand
// Hearth a new summary and nothing else (it cannot read anything back).
// Accepted tokens are SHA-256 digests in HEARTH_OFFICE_TOKEN_SHA256
// (comma-separated hex, so a token can be rotated). Unset → the route answers
// 404. Mission Control makes the token and prints only its digest
// (`mission-control hearth-glance-token`).

const ENV = "HEARTH_OFFICE_TOKEN_SHA256";
const HEX64 = /^[0-9a-f]{64}$/;

function acceptedDigests(): Buffer[] {
  return (process.env[ENV] ?? "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter((s) => HEX64.test(s))
    .map((s) => Buffer.from(s, "hex"));
}

/** True when a feed token is set, i.e. the Office is meant to be connected. */
export function officeFeedConfigured(): boolean {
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
 * Route gate for the Office feed. Returns a Response to send back (404 when the
 * feed is off, 401 for a bad or missing token) or null to proceed. Call as the
 * route handler's first statement.
 */
export async function requireOfficeToken(req: Request): Promise<Response | null> {
  if (!officeFeedConfigured()) return new Response("Not Found", { status: 404 });
  const match = /^Bearer\s+(\S+)\s*$/i.exec(req.headers.get("authorization") ?? "");
  if (!match || !tokenAccepted(match[1])) {
    return new Response(JSON.stringify({ error: "A valid Office feed token is required." }), {
      status: 401,
      headers: { "content-type": "application/json", "www-authenticate": 'Bearer realm="hearth-office"' },
    });
  }
  return null;
}
