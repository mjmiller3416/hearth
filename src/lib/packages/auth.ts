import { createHash, timingSafeEqual } from "node:crypto";

// Authentication for the packages feed (POST /api/packages).
//
// The summary is pushed by the home server (home-server/packages/), not by a
// paired browser, so it has its own bearer token made for that one job: it can
// hand Hearth a new summary and nothing else. Accepted tokens are SHA-256
// digests in HEARTH_PACKAGES_TOKEN_SHA256 (comma-separated hex, so a token can
// be rotated). Unset → the route answers 404 and the tile isn't shown.
// `home-server/packages/packages token` makes one and prints only its digest.

const ENV = "HEARTH_PACKAGES_TOKEN_SHA256";
const HEX64 = /^[0-9a-f]{64}$/;

function acceptedDigests(): Buffer[] {
  return (process.env[ENV] ?? "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter((s) => HEX64.test(s))
    .map((s) => Buffer.from(s, "hex"));
}

/** True when a push key is set, i.e. the home server is meant to send. */
export function packagesFeedConfigured(): boolean {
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
 * Route gate for the packages feed. Returns a Response to send back (404 when
 * the feed is off, 401 for a bad or missing token) or null to proceed. Call as
 * the route handler's first statement.
 */
export async function requirePackagesToken(req: Request): Promise<Response | null> {
  if (!packagesFeedConfigured()) return new Response("Not Found", { status: 404 });
  const match = /^Bearer\s+(\S+)\s*$/i.exec(req.headers.get("authorization") ?? "");
  if (!match || !tokenAccepted(match[1])) {
    return new Response(JSON.stringify({ error: "A valid packages feed token is required." }), {
      status: 401,
      headers: { "content-type": "application/json", "www-authenticate": 'Bearer realm="hearth-packages"' },
    });
  }
  return null;
}
