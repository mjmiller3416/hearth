import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";

// The household's Spotify link, kept in spotify.json beside Hearth's other
// small files. SERVER-ONLY: it holds the refresh token.
//
// Hearth runs one instance, so the file is read once and held in memory; every
// change goes through `update`, one at a time, and is written before it is
// returned.

const FILE = "spotify.json";

export interface SpotifyLink {
  /** Spotify's long-lived token for the account. Never sent to a browser or a tool. */
  refreshToken: string;
  account: { id: string; name: string };
  connectedAt: string;
  /** The speaker music goes to when nobody names one. */
  speaker: { id: string; name: string } | null;
}

interface Held {
  loaded: boolean;
  link: SpotifyLink | null;
}

const g = globalThis as typeof globalThis & { __hearthSpotifyLink?: Held };
const held: Held = (g.__hearthSpotifyLink ??= { loaded: false, link: null });

function valid(raw: unknown): SpotifyLink | null {
  const v = raw as Partial<SpotifyLink> | null;
  if (!v || typeof v.refreshToken !== "string" || !v.refreshToken) return null;
  const speaker = v.speaker;
  return {
    refreshToken: v.refreshToken,
    account: {
      id: typeof v.account?.id === "string" ? v.account.id : "",
      name: typeof v.account?.name === "string" && v.account.name ? v.account.name : "Spotify",
    },
    connectedAt: typeof v.connectedAt === "string" ? v.connectedAt : new Date(0).toISOString(),
    speaker:
      speaker && typeof speaker.id === "string" && typeof speaker.name === "string"
        ? { id: speaker.id, name: speaker.name }
        : null,
  };
}

/**
 * The link, or null when no account is signed in. The file is read once and
 * held, so the one read must not mistake a disk error for "nobody is signed
 * in": that answer used to be held until the next restart, with music shown
 * as not connected the whole time. A failed read answers null this once and
 * is tried again on the next call.
 */
export async function readLink(): Promise<SpotifyLink | null> {
  if (!held.loaded) {
    try {
      held.link = valid(await readDataFile<unknown>(FILE, true));
      held.loaded = true;
    } catch (err) {
      console.error("[music] couldn't read the Spotify sign-in; trying again next time:", err instanceof Error ? err.message : err);
      return null;
    }
  }
  return held.link;
}

// One read-modify-write at a time.
let chain: Promise<unknown> = Promise.resolve();

/**
 * Change the link (return null to remove it). The file is re-read first with
 * `forWrite`, so a disk error stops the change instead of replacing a good
 * link with an empty one.
 */
export function updateLink(change: (current: SpotifyLink | null) => SpotifyLink | null): Promise<SpotifyLink | null> {
  const apply = async () => {
    const current = valid(await readDataFile<unknown>(FILE, true));
    const next = change(current);
    await writeDataFile(FILE, next ?? {});
    held.link = next;
    held.loaded = true;
    return next;
  };
  const run = chain.then(apply, apply);
  chain = run.catch(() => {});
  return run;
}
