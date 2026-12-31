import { createHash, timingSafeEqual } from "node:crypto";

// Authentication for the phone that texts the Amazon list to Alexa Shopping
// (POST /api/amazon/outbox, spec D20).
//
// An iPhone shortcut has no Hearth cookie, so it carries its own bearer token,
// good for that one route: it can take the next text and nothing else.
// Accepted tokens are SHA-256 digests in HEARTH_AMAZON_TOKEN_SHA256
// (comma-separated hex, so a token can be rotated). Unset → 404.
// `node scripts/home-base-token.mjs <out-file>` makes one.

const HEX64 = /^[0-9a-f]{64}$/;

function acceptedDigests(): Buffer[] {
  return (process.env.HEARTH_AMAZON_TOKEN_SHA256 ?? "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter((s) => HEX64.test(s))
    .map((s) => Buffer.from(s, "hex"));
}

/** Route gate: a Response to send back (404 when off, 401 for a bad token), or null to proceed. */
export async function requireAmazonToken(req: Request): Promise<Response | null> {
  const digests = acceptedDigests();
  if (digests.length === 0) return new Response("Not Found", { status: 404 });
  const token = /^Bearer\s+(\S+)\s*$/i.exec(req.headers.get("authorization") ?? "")?.[1] ?? "";
  const presented = createHash("sha256").update(token, "utf8").digest();
  // Every digest is compared (no early exit), so timing can't tell which.
  const match = digests.map((d) => timingSafeEqual(presented, d)).includes(true);
  if (token && match) return null;
  return new Response(JSON.stringify({ error: "A valid Amazon list token is required." }), {
    status: 401,
    headers: { "content-type": "application/json", "www-authenticate": 'Bearer realm="hearth-amazon"' },
  });
}
