import { randomBytes, timingSafeEqual } from "node:crypto";
import { getPublicOrigin } from "@/lib/mcp/config";
import { exchangeCode, getProfile, holdAccess } from "./client";
import { accountsBase, redirectUri, spotifyApp, SPOTIFY_SCOPES } from "./config";
import { updateLink } from "./store";

// Signing the household's Spotify account in (OAuth authorization code flow).
// SERVER-ONLY.
//
// Settings → Music → "Connect Spotify" opens /api/music/connect in the paired
// browser. Hearth sends it to Spotify with a one-time `state`, kept in a
// short-lived cookie; Spotify sends it back to /api/music/callback with a
// code, which Hearth trades for the account's tokens. Both routes need the
// device cookie, so only a paired browser can start or finish a sign-in, and
// the state cookie ties the finish to the browser that started it.

const STATE_COOKIE = "hearth_spotify_state";
const STATE_TTL_S = 600;

/** Where the browser lands afterwards; Settings reads `music` and says what happened. */
export type ConnectOutcome = "connected" | "setup" | "declined" | "expired" | "failed";

function stateCookie(value: string, maxAge: number, secure: boolean): string {
  return `${STATE_COOKIE}=${value}; Path=/api/music; Max-Age=${maxAge}; HttpOnly; SameSite=Lax${secure ? "; Secure" : ""}`;
}

/** Back to Settings with the outcome, dropping the state cookie. */
function back(outcome: ConnectOutcome, secure: boolean): Response {
  return new Response(null, {
    status: 303,
    headers: {
      location: `/settings?music=${outcome}`,
      "set-cookie": stateCookie("", 0, secure),
      "cache-control": "no-store",
    },
  });
}

function readCookie(req: Request, name: string): string | null {
  for (const part of (req.headers.get("cookie") ?? "").split(";")) {
    const at = part.indexOf("=");
    if (at > 0 && part.slice(0, at).trim() === name) return part.slice(at + 1).trim();
  }
  return null;
}

function same(a: string, b: string): boolean {
  const x = Buffer.from(a, "utf8");
  const y = Buffer.from(b, "utf8");
  return x.length === y.length && timingSafeEqual(x, y);
}

/** GET /api/music/connect : send the browser to Spotify to sign in. */
export function beginConnect(req: Request): Response {
  const app = spotifyApp();
  const origin = getPublicOrigin(req);
  const secure = origin?.startsWith("https://") ?? false;
  if (!app || !origin) return back("setup", secure);
  const state = randomBytes(24).toString("base64url");
  const query = new URLSearchParams({
    response_type: "code",
    client_id: app.id,
    scope: SPOTIFY_SCOPES.join(" "),
    redirect_uri: redirectUri(origin),
    state,
  });
  return new Response(null, {
    status: 302,
    headers: {
      location: `${accountsBase()}/authorize?${query}`,
      "set-cookie": stateCookie(state, STATE_TTL_S, secure),
      "cache-control": "no-store",
    },
  });
}

/** GET /api/music/callback : Spotify sent the browser back; finish the sign-in and return to Settings. */
export async function finishConnect(req: Request): Promise<Response> {
  const origin = getPublicOrigin(req);
  const secure = origin?.startsWith("https://") ?? false;
  if (!spotifyApp() || !origin) return back("setup", secure);
  const params = new URL(req.url).searchParams;
  const state = params.get("state") ?? "";
  const sent = readCookie(req, STATE_COOKIE) ?? "";
  // No cookie, or a state that isn't this browser's: the ten minutes ran out,
  // or the address was opened somewhere else.
  if (!state || !sent || !same(state, sent)) return back("expired", secure);
  if (params.get("error")) return back("declined", secure);
  const code = params.get("code");
  if (!code) return back("expired", secure);

  try {
    const tokens = await exchangeCode(code, redirectUri(origin));
    if (!tokens.refreshToken) throw new Error("Spotify sent no refresh token.");
    const refreshToken = tokens.refreshToken;
    const profile = await getProfile(tokens.accessToken);
    await updateLink((current) => ({
      refreshToken,
      account: { id: profile.id, name: profile.display_name?.trim() || profile.id },
      connectedAt: new Date().toISOString(),
      // The chosen speaker survives signing the same account in again.
      speaker: current?.account.id === profile.id ? current.speaker : null,
    }));
    // Only now is this the connected account: from here its token is the one to use.
    holdAccess(tokens.accessToken, tokens.expiresIn);
    return back("connected", secure);
  } catch (err) {
    // Never the tokens or the code: only what kind of failure it was.
    console.error("[music] Spotify sign-in failed:", err instanceof Error ? `${err.name}: ${err.message}` : "unknown error");
    return back("failed", secure);
  }
}
