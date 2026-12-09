import { accountsBase, apiBase, spotifyApp } from "./config";
import { readLink, updateLink } from "./store";

// Spotify's token endpoint and Web API. SERVER-ONLY: tokens stay here.
//
// One account (the household's), signed in once from Settings. The refresh
// token lives in spotify.json; the hour-long access token it buys is held in
// memory and renewed a minute before it runs out. Every call has a time limit,
// like Hearth's other upstreams.

const TIMEOUT_MS = 12_000;
/** Renew this long before Spotify's own expiry, so a call never starts with a dying token. */
const RENEW_EARLY_MS = 60_000;
/** A "slow down" answer is waited out once if Spotify asks for no longer than this. */
const MAX_RETRY_AFTER_S = 2;

/** Spotify refused, or couldn't be asked. `status` is Spotify's own (0 = no answer at all). */
export class SpotifyError extends Error {
  constructor(
    readonly status: number,
    /** Spotify's machine word for it when it sent one: NO_ACTIVE_DEVICE, PREMIUM_REQUIRED, invalid_grant… */
    readonly reason: string | null,
    message: string,
  ) {
    super(message);
    this.name = "SpotifyError";
  }
}

/** There is no account to act as: nobody signed in, or Spotify withdrew the sign-in. */
export class NotConnected extends Error {
  constructor() {
    super("Spotify isn't connected.");
    this.name = "NotConnected";
  }
}

interface Held {
  access: { token: string; expiresAt: number } | null;
  refreshing: Promise<string> | null;
}
const g = globalThis as typeof globalThis & { __hearthSpotifyAccess?: Held };
const held: Held = (g.__hearthSpotifyAccess ??= { access: null, refreshing: null });

interface TokenResponse {
  access_token: string;
  expires_in: number;
  refresh_token?: string;
}

/** One request to the token endpoint, authenticated as the app. */
async function tokenRequest(params: Record<string, string>): Promise<TokenResponse> {
  const app = spotifyApp();
  if (!app) throw new NotConnected();
  let res: Response;
  try {
    res = await fetch(`${accountsBase()}/api/token`, {
      method: "POST",
      headers: {
        authorization: `Basic ${Buffer.from(`${app.id}:${app.secret}`, "utf8").toString("base64")}`,
        "content-type": "application/x-www-form-urlencoded",
      },
      body: new URLSearchParams(params).toString(),
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (err) {
    throw new SpotifyError(0, "UNREACHABLE", `Spotify's sign-in service didn't answer (${(err as Error).name}).`);
  }
  const body = (await res.json().catch(() => null)) as (Partial<TokenResponse> & { error?: string; error_description?: string }) | null;
  if (!res.ok || !body || typeof body.access_token !== "string") {
    throw new SpotifyError(res.status, typeof body?.error === "string" ? body.error : null, body?.error_description ?? "Spotify refused the sign-in.");
  }
  return {
    access_token: body.access_token,
    expires_in: Number(body.expires_in) > 0 ? Number(body.expires_in) : 3600,
    refresh_token: typeof body.refresh_token === "string" && body.refresh_token ? body.refresh_token : undefined,
  };
}

/** Hold an access token for the account whose sign-in is stored. */
export function holdAccess(token: string, expiresIn: number): void {
  held.access = { token, expiresAt: Date.now() + expiresIn * 1000 };
}

/** Forget the access token (after a disconnect, or when Spotify says it is no good). */
export function forgetAccess(): void {
  held.access = null;
}

/**
 * Trade the code Spotify sent the browser back with for the account's tokens.
 * The access token is NOT held here: the sign-in isn't stored yet and can
 * still fail, and until it is stored these tokens may belong to a different
 * account than the one Hearth is connected to. The caller holds it once the
 * sign-in is saved (`holdAccess`).
 */
export async function exchangeCode(code: string, redirect: string): Promise<{ accessToken: string; refreshToken: string | null; expiresIn: number }> {
  const tokens = await tokenRequest({ grant_type: "authorization_code", code, redirect_uri: redirect });
  return { accessToken: tokens.access_token, refreshToken: tokens.refresh_token ?? null, expiresIn: tokens.expires_in };
}

/** A fresh access token from the stored refresh token. One renewal at a time. */
function renew(): Promise<string> {
  held.refreshing ??= (async () => {
    try {
      const link = await readLink();
      if (!link) throw new NotConnected();
      let tokens: TokenResponse;
      try {
        tokens = await tokenRequest({ grant_type: "refresh_token", refresh_token: link.refreshToken });
      } catch (err) {
        // Spotify withdrew the sign-in (the person removed Hearth from their
        // account, or changed their password): forget it, so Settings says so.
        if (err instanceof SpotifyError && err.reason === "invalid_grant") {
          await updateLink(() => null);
          forgetAccess();
          throw new NotConnected();
        }
        throw err;
      }
      // Spotify sometimes hands out a new refresh token; the old one then stops working.
      // Only for the sign-in this renewal was made with: if someone connected
      // again meanwhile, their new token must not be overwritten by this one.
      const rotated = tokens.refresh_token;
      if (rotated && rotated !== link.refreshToken) {
        await updateLink((current) => (current && current.refreshToken === link.refreshToken ? { ...current, refreshToken: rotated } : current));
      }
      holdAccess(tokens.access_token, tokens.expires_in);
      return tokens.access_token;
    } finally {
      held.refreshing = null;
    }
  })();
  return held.refreshing;
}

/** An access token good for at least the next minute. Throws NotConnected. */
export async function accessToken(): Promise<string> {
  if (held.access && held.access.expiresAt - RENEW_EARLY_MS > Date.now()) return held.access.token;
  return renew();
}

type Query = Record<string, string | number | boolean | undefined>;

interface CallOptions {
  query?: Query;
  body?: unknown;
  /** Use this token instead of the stored account's (the sign-in's first call). */
  token?: string;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/**
 * One Web API call. Answers Spotify's parsed JSON, or null for an empty
 * success. An expired token is renewed and the call tried once more; a brief
 * "slow down" is waited out once. Anything else that isn't a success throws
 * SpotifyError with Spotify's status and reason.
 */
export async function spotify<T = unknown>(method: string, path: string, options: CallOptions = {}): Promise<T | null> {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined) qs.set(key, String(value));
  }
  const url = `${apiBase()}${path}${qs.size ? `?${qs}` : ""}`;

  for (let attempt = 0; ; attempt++) {
    const token = options.token ?? (await accessToken());
    let res: Response;
    try {
      res = await fetch(url, {
        method,
        headers: {
          authorization: `Bearer ${token}`,
          ...(options.body !== undefined ? { "content-type": "application/json" } : {}),
        },
        body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
        cache: "no-store",
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
    } catch (err) {
      throw new SpotifyError(0, "UNREACHABLE", `Spotify didn't answer (${(err as Error).name}).`);
    }

    if (res.status === 401 && !options.token && attempt === 0) {
      forgetAccess();
      continue;
    }
    if (res.status === 429 && attempt === 0) {
      const wait = Number(res.headers.get("retry-after") ?? "");
      if (Number.isFinite(wait) && wait >= 0 && wait <= MAX_RETRY_AFTER_S) {
        await sleep(Math.max(250, wait * 1000));
        continue;
      }
    }

    const text = await res.text();
    let parsed: unknown = null;
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = null;
      }
    }
    if (!res.ok) {
      const error = (parsed as { error?: { message?: unknown; reason?: unknown } } | null)?.error;
      throw new SpotifyError(
        res.status,
        typeof error?.reason === "string" ? error.reason : res.status === 429 ? "RATE_LIMITED" : null,
        typeof error?.message === "string" ? error.message : `Spotify answered ${res.status}.`,
      );
    }
    return parsed as T | null;
  }
}

// ── The shapes Hearth reads (only the fields it uses) ──

export interface RawDevice {
  id: string | null;
  name: string;
  type: string;
  is_active: boolean;
  is_restricted: boolean;
  volume_percent: number | null;
  supports_volume?: boolean;
}

interface RawImage {
  url: string;
  width: number | null;
}

export interface RawItem {
  type: string;
  uri: string;
  name: string;
  explicit?: boolean;
  artists?: { name: string }[];
  album?: { name: string; images?: RawImage[] };
  show?: { name: string };
  images?: RawImage[];
  external_urls?: { spotify?: string };
  owner?: { display_name?: string | null };
}

export interface RawPlayer {
  device: RawDevice | null;
  is_playing: boolean;
  shuffle_state?: boolean;
  item: RawItem | null;
}

export interface RawProfile {
  id: string;
  display_name: string | null;
}

// ── Calls ──

/** The account behind a token. */
export async function getProfile(token?: string): Promise<RawProfile> {
  const me = await spotify<RawProfile>("GET", "/me", { token });
  if (!me || typeof me.id !== "string") throw new SpotifyError(502, null, "Spotify didn't say whose account this is.");
  return me;
}

/** Every speaker the account can see right now. */
export async function getDevices(): Promise<RawDevice[]> {
  const body = await spotify<{ devices?: RawDevice[] }>("GET", "/me/player/devices");
  return Array.isArray(body?.devices) ? body.devices.filter((d) => d && typeof d.name === "string") : [];
}

/** What is playing and where, or null when nothing is active. */
export async function getPlayer(): Promise<RawPlayer | null> {
  const body = await spotify<RawPlayer>("GET", "/me/player", { query: { additional_types: "track,episode" } });
  return body && typeof body === "object" && "device" in body ? body : null;
}

/** The catalog's best matches of one kind, best first. */
export async function search(query: string, kind: string, limit: number, offset = 0): Promise<RawItem[]> {
  const body = await spotify<Record<string, { items?: (RawItem | null)[] }>>("GET", "/search", {
    query: { q: query, type: kind, limit, ...(offset ? { offset } : {}) },
  });
  const items = body?.[`${kind}s`]?.items;
  // A playlist the account can't see comes back as null.
  return Array.isArray(items) ? items.filter((i): i is RawItem => Boolean(i) && typeof i?.uri === "string") : [];
}

/** Start something on a speaker: a whole album, artist or playlist (`contextUri`) or songs (`uris`). */
export async function startPlayback(deviceId: string, what: { contextUri: string } | { uris: string[] }): Promise<void> {
  await spotify("PUT", "/me/player/play", {
    query: { device_id: deviceId },
    body: "contextUri" in what ? { context_uri: what.contextUri } : { uris: what.uris },
  });
}

/** Carry on with whatever was paused (on `deviceId`, or wherever it was). */
export async function resumePlayback(deviceId?: string): Promise<void> {
  await spotify("PUT", "/me/player/play", { query: { device_id: deviceId } });
}

export async function pausePlayback(): Promise<void> {
  await spotify("PUT", "/me/player/pause");
}

export async function skip(direction: "next" | "previous"): Promise<void> {
  await spotify("POST", `/me/player/${direction}`);
}

export async function setVolume(percent: number, deviceId?: string): Promise<void> {
  await spotify("PUT", "/me/player/volume", { query: { volume_percent: percent, device_id: deviceId } });
}

export async function setShuffle(on: boolean): Promise<void> {
  await spotify("PUT", "/me/player/shuffle", { query: { state: on } });
}

/** Put a song after the one that is playing. */
export async function addToQueue(uri: string): Promise<void> {
  await spotify("POST", "/me/player/queue", { query: { uri } });
}

/** Move the music to another speaker. */
export async function transferPlayback(deviceId: string, play: boolean): Promise<void> {
  await spotify("PUT", "/me/player", { body: { device_ids: [deviceId], play } });
}
