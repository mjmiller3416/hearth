// Spotify configuration. SERVER-ONLY: the secret never reaches the browser.
//
//   SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET
//       The household's own Spotify developer app (developer.spotify.com →
//       Dashboard). Unset: every music route answers "isn't set up" and no
//       screen shows a music control.
//   HEARTH_PUBLIC_URL
//       Already used by the connector. The address Spotify sends the browser
//       back to is <that>/api/music/callback, and it must be listed, exactly,
//       among the app's Redirect URIs.
//   HEARTH_MUSIC_EXPLICIT=1
//       Let a song Spotify marks explicit be picked by name for everyone.
//       Off by default: this is a family screen, and then only a parent
//       Penelope recognised by voice gets one. (Albums, artists and playlists are played as
//       Spotify has them; the account's own "Allow explicit content" switch is
//       the complete control.)
//   SPOTIFY_API_URL / SPOTIFY_ACCOUNTS_URL
//       Development and tests only (ignored in production): point Hearth at
//       scripts/fake-spotify.mjs.

import { getHousehold } from "@/lib/household";

const PROD = process.env.NODE_ENV === "production";

/** The Spotify app's credentials, or null when either is missing. */
export function spotifyApp(): { id: string; secret: string } | null {
  const id = process.env.SPOTIFY_CLIENT_ID?.trim();
  const secret = process.env.SPOTIFY_CLIENT_SECRET?.trim();
  return id && secret ? { id, secret } : null;
}

export function hasSpotifyApp(): boolean {
  return spotifyApp() !== null;
}

function override(name: string, fallback: string): string {
  const value = PROD ? "" : (process.env[name]?.trim() ?? "");
  return (value || fallback).replace(/\/+$/, "");
}

/** The Web API's base, with `/v1`. */
export function apiBase(): string {
  return override("SPOTIFY_API_URL", "https://api.spotify.com/v1");
}

/** Where people sign in and tokens are issued. */
export function accountsBase(): string {
  return override("SPOTIFY_ACCOUNTS_URL", "https://accounts.spotify.com");
}

/**
 * True when a song marked explicit may be played: for everyone with
 * HEARTH_MUSIC_EXPLICIT=1, otherwise only for `speaker` (a household member
 * key) when that member is an adult. `speaker` is only ever who the bridge
 * recognised by VOICE (Mitchell, 2026-12-15: parents get the explicit
 * version; a kid, or anyone Penelope isn't sure of, the clean one). A screen
 * tapped by hand has no speaker, so it gets clean songs.
 */
export function explicitAllowed(speaker: string | null = null): boolean {
  if (process.env.HEARTH_MUSIC_EXPLICIT?.trim() === "1") return true;
  if (!speaker) return false;
  return getHousehold().members.some((m) => m.key === speaker && m.role === "adult");
}

/**
 * What Hearth asks the account for: see what is playing and where, control it,
 * and (`streaming`) let a Hearth screen be a speaker itself. Nothing about the
 * library, playlists or listening history. Adding a scope later means signing
 * in again, which is why `streaming` is asked for up front.
 */
export const SPOTIFY_SCOPES = [
  "user-read-playback-state",
  "user-modify-playback-state",
  "user-read-currently-playing",
  "streaming",
] as const;

/**
 * Spotify ends a sign-in this long after it was made, whatever happens in
 * between (its rule since mid-2026; the exact figure is on the app's page in
 * Spotify's dashboard). Settings shows the date so reconnecting isn't a surprise.
 */
export const SIGN_IN_LASTS_MS = 180 * 24 * 60 * 60 * 1000;

/** The address Spotify sends the browser back to after sign-in. */
export function redirectUri(origin: string): string {
  return `${origin}/api/music/callback`;
}
