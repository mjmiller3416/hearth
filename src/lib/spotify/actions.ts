import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { explicitAllowed, hasSpotifyApp, SIGN_IN_LASTS_MS } from "./config";
import {
  accessToken,
  addToQueue,
  forgetAccess,
  getDevices,
  getPlayer,
  NotConnected,
  pausePlayback,
  resumePlayback,
  search,
  setShuffle,
  setVolume,
  skip,
  SpotifyError,
  startPlayback,
  transferPlayback,
  type RawDevice,
  type RawItem,
  type RawPlayer,
} from "./client";
import { noteChanged } from "@/lib/ember/changes";
import { readLink, updateLink } from "./store";
import { isScreenSpeaker, MUSIC_KINDS, type MusicKind, type MusicPayload, type NowPlaying, type Speaker, type SpeakersPayload } from "./types";

// Music: what the screens, Ember and the connector can do with the household's
// Spotify account. SERVER-ONLY. Each function is one wall action
// (src/lib/action.ts): the route and the tool run the same one.
//
// Hearth plays nothing itself. It asks Spotify to play on a SPEAKER: any
// Spotify Connect device the account can see at that moment (a smart speaker,
// a TV, a phone or computer with Spotify open, or a Hearth screen that has
// "Play music on this screen" on).

const NOT_SET_UP = "Music isn't set up on Hearth yet.";
const NOT_CONNECTED = "Spotify isn't connected. Someone needs to connect it in Hearth's Settings, under Music.";
const NO_SPEAKERS =
  "I can't see a speaker to play on. Open Spotify on the speaker you want (or turn on \"Play music on this screen\" in Settings), then ask again.";
const NOTHING_PLAYING = "Nothing is playing right now.";

/** How far "louder" and "quieter" move the volume. */
const VOLUME_STEP = 15;
/** Screens ask what is playing every few seconds; Spotify is asked at most this often. */
const NOW_TTL_MS = 4_000;
/**
 * Spotify takes a moment to act on a command, and a read straight after one
 * can still show the song before. For this long after a command the answer is
 * kept only briefly, so the screens' follow-up reads see the change.
 */
const SETTLE_MS = 6_000;
const SETTLE_TTL_MS = 900;
/**
 * How long a request waits for a Hearth screen that has dropped off Spotify's
 * list to register again. Screens hear the request with their timers poll
 * (every 20 seconds) and take a few seconds to register; the bridge gives a
 * tool 45.
 */
const SCREEN_RETURN_MS = 25_000;
const SCREEN_LOOK_EVERY_MS = 2_500;

// ── Shared pieces ──

/** The refusal for a call that can't be made at all, or null when music is ready. */
async function gate(): Promise<ActionResult | null> {
  if (!hasSpotifyApp()) return fail(NOT_SET_UP, 503);
  if (!(await readLink())) return fail(NOT_CONNECTED, 409);
  return null;
}

/** What went wrong, as a sentence a person can act on. `during` says what kind of call it was. */
function refusal(err: unknown, during: "play" | "control" | "read"): ActionResult {
  if (err instanceof NotConnected) return fail(NOT_CONNECTED, 409);
  if (err instanceof SpotifyError) {
    if (err.reason === "PREMIUM_REQUIRED") return fail("Spotify only lets Premium accounts be controlled from outside its own app.", 403);
    if (err.reason === "NO_ACTIVE_DEVICE") return fail(NOTHING_PLAYING, 409);
    if (err.status === 404) {
      // On a player command, "not found" is the speaker: none active, or the one named has gone.
      return fail(during === "play" ? "That speaker isn't available any more. Ask again and I'll look for it." : NOTHING_PLAYING, 409);
    }
    if (err.status === 403) {
      return fail(
        "Spotify refused that. Either the speaker doesn't take commands from outside, or the account isn't Premium, or it isn't on the Spotify app's list of allowed users.",
        403,
      );
    }
    if (err.status === 429) return fail("Spotify is busy right now. Try again in a minute.", 503);
    if (err.status === 0 || err.status >= 500) return fail("Spotify can't be reached right now.", 502);
    console.error(`[music] Spotify refused (${err.status}${err.reason ? ` ${err.reason}` : ""}): ${err.message}`);
    return fail("Spotify didn't accept that.", 502);
  }
  console.error("[music] unexpected failure:", err);
  return fail("That didn't work. Something went wrong on Hearth's side.", 500);
}

const tidy = (v: unknown, max: number) => (typeof v === "string" ? v.replace(/\s+/g, " ").trim().slice(0, max) : "");
/** A name reduced to what matters for matching: lower case, letters and digits only. */
const plain = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

/** "A", "A and B", "A, B and C". */
function listWords(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

type Usable = RawDevice & { id: string };

/** The speakers that will take a command right now. */
async function usableSpeakers(): Promise<Usable[]> {
  return (await getDevices()).filter((d): d is Usable => typeof d.id === "string" && d.id !== "" && !d.is_restricted);
}

/** The speaker a spoken name means: an exact name first, then a name that contains it, then the other way round. */
function byName(devices: Usable[], asked: string): Usable | null {
  const want = plain(asked).replace(/\b(the|speaker|speakers)\b/g, " ").replace(/\s+/g, " ").trim() || plain(asked);
  if (!want) return null;
  return (
    devices.find((d) => plain(d.name) === want) ??
    devices.find((d) => plain(d.name).includes(want)) ??
    devices.find((d) => plain(d.name) !== "" && want.includes(plain(d.name))) ??
    null
  );
}

function isDefault(device: RawDevice, chosen: { id: string; name: string } | null): boolean {
  // A speaker's id can change (Spotify says so), so its name counts too.
  return Boolean(chosen) && (device.id === chosen!.id || plain(device.name) === plain(chosen!.name));
}

type Picked = { ok: true; speaker: Usable } | { ok: false; result: ActionResult };

const gs = globalThis as typeof globalThis & { __hearthScreenReturn?: Promise<Usable | null> | null };

/**
 * Ask the Hearth screens to make sure Spotify still has them (the "speakers"
 * stamp; see `checkScreenSpeaker` in screenSpeaker.ts), then wait for
 * `screen` to show up again. A screen's in-page player can drop off Spotify's
 * list without the page knowing. One wait at a time: a second request shares it.
 */
function awaitScreen(screen: { id: string; name: string }): Promise<Usable | null> {
  gs.__hearthScreenReturn ??= (async () => {
    try {
      noteChanged(["speakers"]);
      const until = Date.now() + SCREEN_RETURN_MS;
      while (Date.now() < until) {
        await new Promise((r) => setTimeout(r, SCREEN_LOOK_EVERY_MS));
        const back = (await usableSpeakers()).find((d) => isDefault(d, screen));
        if (back) return back;
      }
      return null;
    } finally {
      gs.__hearthScreenReturn = null;
    }
  })();
  return gs.__hearthScreenReturn;
}

/**
 * Where to play: the speaker that was named; else the household's usual one
 * (Settings → Music); else the one music is already on; else, with no usual
 * speaker set, the only one there is. With several and nothing to choose by,
 * the answer names them so the person can say which.
 *
 * A usual speaker that is a Hearth screen and missing from Spotify's list is
 * asked to register again and waited for (`awaitScreen`): the wall's player
 * once dropped off overnight while the wall itself, and Penelope's voice on
 * it, worked fine. Music never goes to some other room's speaker just because
 * the usual one is missing.
 */
async function pickSpeaker(asked: unknown): Promise<Picked> {
  let devices = await usableSpeakers();
  const want = tidy(asked, 80);
  const chosen = (await readLink())?.speaker ?? null;
  const screen = chosen && isScreenSpeaker(chosen.name) ? chosen : null;
  const seen = () => devices.map((d) => d.name);

  if (want) {
    const found = byName(devices, want);
    if (found) return { ok: true, speaker: found };
    // "Play it on the wall" while the wall has dropped off: bring it back.
    if (screen && byName([{ ...screen, is_restricted: false } as Usable], want)) {
      const back = await awaitScreen(screen);
      if (back) return { ok: true, speaker: back };
      devices = await usableSpeakers();
      return { ok: false, result: fail(screenGone(screen.name, seen()), 409) };
    }
    const names = seen();
    return {
      ok: false,
      result: fail(names.length ? `I can't see a speaker called "${want}". Right now I can see ${listWords(names)}.` : NO_SPEAKERS, 404),
    };
  }

  const usual = devices.find((d) => isDefault(d, chosen));
  if (usual) return { ok: true, speaker: usual };
  if (screen) {
    const back = await awaitScreen(screen);
    if (back) return { ok: true, speaker: back };
    devices = await usableSpeakers();
  }
  const active = devices.find((d) => d.is_active);
  if (active) return { ok: true, speaker: active };
  const names = seen();
  if (chosen) {
    if (screen) return { ok: false, result: fail(screenGone(screen.name, names), 409) };
    return {
      ok: false,
      result: fail(
        `${chosen.name} isn't showing up on Spotify right now. ${names.length ? `I can see ${listWords(names)}; say which one to use.` : "Open Spotify on it, then ask again."}`,
        409,
      ),
    };
  }
  if (devices.length === 0) return { ok: false, result: fail(NO_SPEAKERS, 409) };
  if (devices.length === 1) return { ok: true, speaker: devices[0] };
  return { ok: false, result: fail(`Which speaker? I can see ${listWords(names)}.`, 409) };
}

/** What to say when a Hearth screen didn't come back to Spotify's list after being asked. */
function screenGone(name: string, names: string[]): string {
  return (
    `${name} has dropped off Spotify and didn't come back when I asked it to reconnect. ` +
    `Reload Hearth on that screen, or check "Play music on this screen" in its Settings, then ask again.` +
    (names.length ? ` I can see ${listWords(names)} if you'd like it there instead.` : "")
  );
}

// ── What is playing (shared by every screen, asked of Spotify at most every few seconds) ──

interface NowCache {
  at: number;
  value: NowPlaying | null;
  pending: Promise<NowPlaying | null> | null;
  /** Until this moment a command is still taking effect. */
  settlingUntil: number;
}
const g = globalThis as typeof globalThis & { __hearthMusicNow?: NowCache };
const nowCache: NowCache = (g.__hearthMusicNow ??= { at: 0, value: null, pending: null, settlingUntil: 0 });

/** After a command, the next read asks Spotify again instead of answering from memory. */
function invalidateNow(): void {
  nowCache.at = 0;
  nowCache.settlingUntil = Date.now() + SETTLE_MS;
}

const httpsOnly = (url: unknown) => (typeof url === "string" && url.startsWith("https://") ? url : null);

/** A cover about the size of the card: Spotify lists them largest first (640, 300, 64). */
function cover(item: RawItem): string | null {
  const images = item.album?.images ?? item.images ?? [];
  return httpsOnly((images[1] ?? images[0])?.url);
}

function toNow(raw: RawPlayer | null): NowPlaying | null {
  if (!raw?.device) return null;
  const item = raw.item;
  return {
    playing: raw.is_playing === true,
    item: item
      ? {
          kind: item.type === "episode" ? "episode" : "track",
          name: item.name,
          by: item.type === "episode" ? (item.show?.name ?? "") : (item.artists ?? []).map((a) => a.name).join(", "),
          album: item.album?.name ?? null,
          art: cover(item),
          url: httpsOnly(item.external_urls?.spotify),
        }
      : null,
    speaker: {
      id: raw.device.id,
      name: raw.device.name,
      volume: raw.device.supports_volume === false ? null : raw.device.volume_percent,
    },
    shuffle: raw.shuffle_state === true,
  };
}

function readNow(): Promise<NowPlaying | null> {
  const ttl = Date.now() < nowCache.settlingUntil ? SETTLE_TTL_MS : NOW_TTL_MS;
  if (Date.now() - nowCache.at < ttl) return Promise.resolve(nowCache.value);
  nowCache.pending ??= (async () => {
    try {
      const value = toNow(await getPlayer());
      nowCache.value = value;
      nowCache.at = Date.now();
      return value;
    } finally {
      nowCache.pending = null;
    }
  })();
  return nowCache.pending;
}

// ── Actions ──

/** GET /api/music : is music set up, whose account, and what is on. Never an error status: a screen draws from it. */
export async function getMusic(): Promise<ActionResult> {
  const configured = hasSpotifyApp();
  const link = configured ? await readLink() : null;
  const none: MusicPayload = { configured, connected: false, account: null, defaultSpeaker: null, signInEnds: null, now: null };
  if (!link) return ok(none);
  const base: MusicPayload = {
    configured,
    connected: true,
    account: link.account.name,
    defaultSpeaker: link.speaker,
    signInEnds: new Date(Date.parse(link.connectedAt) + SIGN_IN_LASTS_MS).toISOString(),
    now: null,
  };
  try {
    return ok({ ...base, now: await readNow() } satisfies MusicPayload);
  } catch (err) {
    // Spotify withdrew the sign-in while we were asking.
    if (err instanceof NotConnected) return ok(none);
    const body = refusal(err, "read").body as { error: string };
    return ok({ ...base, error: body.error } satisfies MusicPayload);
  }
}

/** GET /api/music/speakers : every speaker the account can see right now. */
export async function listSpeakers(): Promise<ActionResult> {
  const denied = await gate();
  if (denied) return denied;
  try {
    const chosen = (await readLink())?.speaker ?? null;
    const speakers: Speaker[] = (await usableSpeakers()).map((d) => ({
      id: d.id,
      name: d.name,
      type: d.type,
      active: d.is_active === true,
      volume: d.supports_volume === false ? null : d.volume_percent,
      isDefault: isDefault(d, chosen),
    }));
    return ok({ speakers } satisfies SpeakersPayload);
  } catch (err) {
    return refusal(err, "read");
  }
}

/**
 * True when a pause or a resume that Spotify refused with a 403 had nothing
 * to do: it answers "Restriction violated" to a pause when the music is
 * already paused and to a resume when it is already playing. Said twice, or
 * pressed on a bar a few seconds behind, that used to come back as the long
 * "not Premium, or not on the allowed list" sentence (2026-12-13).
 */
async function alreadyThatWay(err: unknown, wantPlaying: boolean): Promise<boolean> {
  if (!(err instanceof SpotifyError) || err.status !== 403 || err.reason === "PREMIUM_REQUIRED") return false;
  try {
    const state = await getPlayer();
    return wantPlaying ? state?.is_playing === true : state?.is_playing !== true;
  } catch {
    return false;
  }
}

/**
 * PUT /api/music/speakers : choose the speaker music goes to when nobody names
 * one ({ id }, or { id: null } for none). A screen sends its `name` as well:
 * Spotify lists a Hearth screen under an id that is never the one its in-page
 * player reports (since 2026-12-11), so by id alone "make this the usual
 * speaker" could not find the screen it was pressed on.
 */
export async function setDefaultSpeaker(input: unknown): Promise<ActionResult> {
  const denied = await gate();
  if (denied) return denied;
  const id = (input as { id?: unknown } | null)?.id;
  if (id === null) {
    await updateLink((link) => (link ? { ...link, speaker: null } : link));
    return noContent();
  }
  if (typeof id !== "string" || !id) return fail("Send the speaker's `id`, or null for none.", 400);
  const name = tidy((input as { name?: unknown } | null)?.name, 80);
  try {
    const showing = await usableSpeakers();
    const speaker = showing.find((d) => d.id === id) ?? (name ? showing.find((d) => plain(d.name) === plain(name)) : undefined);
    if (!speaker) return fail("That speaker isn't showing right now. Open Spotify on it and try again.", 404);
    await updateLink((link) => (link ? { ...link, speaker: { id: speaker.id, name: speaker.name } } : link));
    return noContent();
  } catch (err) {
    return refusal(err, "read");
  }
}

const KIND_WORDS: Record<MusicKind, string> = { track: "a song", album: "an album", artist: "an artist", playlist: "a playlist" };

/** Who something is by, for saying back: the artists, or a playlist's owner. */
function byLine(item: RawItem, kind: MusicKind): string {
  if (kind === "playlist") return item.owner?.display_name ?? "";
  if (kind === "artist") return "";
  return (item.artists ?? []).map((a) => a.name).join(", ");
}

/** How many songs follow a requested song, so it doesn't stop (or restart on "skip") after one. */
const SONGS_AFTER = 20;

/**
 * Songs to play after `pick`: more by its first artist, shuffled, without the
 * song itself or another version of it. Spotify's recommendations aren't open
 * to new apps, so this is the household's "radio". Best effort: a failed
 * search only means the song plays alone.
 */
async function songsAfter(pick: RawItem, explicitOk: boolean): Promise<string[]> {
  const artist = pick.artists?.[0]?.name?.replace(/"/g, "");
  if (!artist) return [];
  try {
    const pages = await Promise.all([0, 10].map((offset) => search(`artist:"${artist}"`, "track", 10, offset)));
    const seen = new Set([pick.name.toLowerCase()]);
    const songs: string[] = [];
    for (const t of pages.flat()) {
      const name = t.name.toLowerCase();
      if (t.uri === pick.uri || seen.has(name)) continue;
      if (t.explicit === true && !explicitOk) continue;
      // Only songs where that artist really is on it (search also matches by mention).
      // Quotes are taken off both sides: `artist` lost its own for the query, and
      // "Weird Al" Yankovic then matched none of his own songs, so one played alone.
      if (!(t.artists ?? []).some((a) => a.name.replace(/"/g, "").toLowerCase() === artist.toLowerCase())) continue;
      seen.add(name);
      songs.push(t.uri);
    }
    for (let i = songs.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [songs[i], songs[j]] = [songs[j], songs[i]];
    }
    return songs.slice(0, SONGS_AFTER);
  } catch {
    return [];
  }
}

/**
 * A song's name reduced to what says which song it is: lower case, without
 * "(Remastered 2004)", "[Live]", " - Radio Edit" or punctuation. Two versions
 * of one song share it; a different song on the same album doesn't.
 */
function songKey(name: string): string {
  return name
    .toLowerCase()
    .replace(/\s+-\s+.*$/, "")
    .replace(/[([][^)\]]*[)\]]/g, " ")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

type SongPick = { ok: true; pick: RawItem } | { ok: false; result: ActionResult };

/**
 * Which search result to play for a requested song. The song is the result
 * whose name is the one asked for, or Spotify's own first answer when none is
 * (a title heard a little wrong). A version marked explicit is swapped for a
 * clean version of THE SAME song, looked for once more by exact title if the
 * first search had none; failing that it is refused, never replaced by
 * another song: "American Idiot" played "Holiday" (2026-12-15), the first
 * clean result of a search that matched the album's name.
 */
async function pickSong(found: RawItem[], query: string, explicitOk: boolean): Promise<SongPick> {
  const asked = songKey(query);
  const named = found.find((t) => songKey(t.name) === asked) ?? found[0];
  const key = songKey(named.name);
  if (named.explicit !== true || explicitOk) return { ok: true, pick: named };
  const clean = (items: RawItem[]) => items.find((t) => t.explicit !== true && songKey(t.name) === key);
  let pick = clean(found);
  if (!pick) {
    const title = named.name.replace(/"/g, "");
    const artist = named.artists?.[0]?.name?.replace(/"/g, "");
    pick = clean(await search(artist ? `track:"${title}" artist:"${artist}"` : `track:"${title}"`, "track", 10));
  }
  if (pick) return { ok: true, pick };
  const by = named.artists?.[0]?.name;
  return {
    ok: false,
    result: fail(
      `"${named.name}"${by ? ` by ${by}` : ""} is marked explicit on Spotify and there is no clean version, so nothing was ` +
        "played (no other song was put on in its place). Explicit songs play only for a parent Penelope recognises by " +
        "voice, and she didn't recognise a parent asking this time.",
      403,
    ),
  };
}

/**
 * POST /api/music/play : find something by name and play it. A song is
 * followed by more from the same artist (`songsAfter`), so skip moves on and
 * the music doesn't stop when the song ends.
 * `{ query, kind: track|album|artist|playlist, artist?, speaker?, queue? }`.
 * A song Spotify marks explicit is played in a clean version or not at all
 * (`pickSong`), unless `speaker` (who Penelope recognised by voice) is a
 * parent, or HEARTH_MUSIC_EXPLICIT=1 (`explicitAllowed`).
 */
export async function playMusic(input: unknown, speaker: string | null = null): Promise<ActionResult> {
  const args = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
  const query = tidy(args.query, 200);
  const kind = MUSIC_KINDS.find((k) => k === args.kind);
  const artist = tidy(args.artist, 100);
  if (!query) return fail("Say what to play.", 400);
  if (!kind) return fail("`kind` must be one of track, album, artist or playlist.", 400);
  const queue = args.queue === true;
  if (queue && kind !== "track") return fail("Only a song can be added to the queue.", 400);

  const denied = await gate();
  if (denied) return denied;
  try {
    const found = await search(artist && kind !== "artist" && kind !== "playlist" ? `${query} ${artist}` : query, kind, 10);
    const explicitOk = explicitAllowed(speaker);
    if (found.length === 0) return fail(`I couldn't find ${KIND_WORDS[kind]} called "${query}" on Spotify.`, 404);
    let pick = found[0];
    if (kind === "track") {
      const song = await pickSong(found, query, explicitOk);
      if (!song.ok) return song.result;
      pick = song.pick;
    }
    const playing = { kind, name: pick.name, by: byLine(pick, kind) };

    if (queue) {
      await addToQueue(pick.uri);
      invalidateNow();
      return ok({ queued: playing });
    }
    const where = await pickSpeaker(args.speaker);
    if (!where.ok) return where.result;
    await startPlayback(
      where.speaker.id,
      kind === "track" ? { uris: [pick.uri, ...(await songsAfter(pick, explicitOk))] } : { contextUri: pick.uri },
    );
    invalidateNow();
    return ok({ playing, speaker: where.speaker.name });
  } catch (err) {
    // A refusal often means things aren't as last seen: look again next time.
    invalidateNow();
    return refusal(err, "play");
  }
}

const CONTROLS = ["pause", "resume", "next", "previous", "volume", "louder", "quieter", "shuffle_on", "shuffle_off", "move"] as const;
type Control = (typeof CONTROLS)[number];

/**
 * POST /api/music/control : `{ action, volume?, speaker? }`. pause, resume,
 * next, previous, volume (0 to 100), louder, quieter, shuffle_on, shuffle_off,
 * or move (to `speaker`).
 */
export async function controlMusic(input: unknown): Promise<ActionResult> {
  const args = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
  const action = CONTROLS.find((c) => c === args.action) as Control | undefined;
  if (!action) return fail(`\`action\` must be one of ${CONTROLS.join(", ")}.`, 400);
  let volume: number | null = null;
  if (action === "volume") {
    volume = typeof args.volume === "number" && Number.isFinite(args.volume) ? Math.round(args.volume) : NaN;
    if (!(volume >= 0 && volume <= 100)) return fail("`volume` is a number from 0 to 100.", 400);
  }
  if (action === "move" && !tidy(args.speaker, 80)) return fail("Say which speaker to move the music to.", 400);

  const denied = await gate();
  if (denied) return denied;
  try {
    switch (action) {
      case "pause":
        try {
          await pausePlayback();
        } catch (err) {
          if (!(await alreadyThatWay(err, false))) throw err;
        }
        break;
      case "next":
      case "previous":
        await skip(action);
        break;
      case "shuffle_on":
      case "shuffle_off":
        await setShuffle(action === "shuffle_on");
        break;
      case "resume": {
        // Carry on where it was; if Spotify has let go of every speaker, pick one as for a new request.
        const state = await getPlayer();
        if (state?.device && !args.speaker) {
          try {
            await resumePlayback();
          } catch (err) {
            if (!(await alreadyThatWay(err, true))) throw err;
          }
        } else {
          const where = await pickSpeaker(args.speaker);
          if (!where.ok) return where.result;
          await transferPlayback(where.speaker.id, true);
        }
        break;
      }
      case "move": {
        const where = await pickSpeaker(args.speaker);
        if (!where.ok) return where.result;
        await transferPlayback(where.speaker.id, true);
        invalidateNow();
        return ok({ done: action, speaker: where.speaker.name });
      }
      case "volume":
      case "louder":
      case "quieter": {
        const state = await getPlayer();
        if (!state?.device) return fail(NOTHING_PLAYING, 409);
        if (state.device.supports_volume === false || state.device.volume_percent === null) {
          return fail(`${state.device.name} doesn't let its volume be changed from here.`, 409);
        }
        const target =
          volume ?? Math.max(0, Math.min(100, state.device.volume_percent + (action === "louder" ? VOLUME_STEP : -VOLUME_STEP)));
        await setVolume(target);
        invalidateNow();
        return ok({ done: action, volume: target, speaker: state.device.name });
      }
    }
    invalidateNow();
    return ok({ done: action });
  } catch (err) {
    invalidateNow();
    return refusal(err, "control");
  }
}

/** The tool's "what's playing": the same read as the screens', as an answer for a question. */
export async function nowPlaying(): Promise<ActionResult> {
  const denied = await gate();
  if (denied) return denied;
  try {
    invalidateNow();
    const now = await readNow();
    return ok(now ? { playing: now.playing, item: now.item && { kind: now.item.kind, name: now.item.name, by: now.item.by, album: now.item.album }, speaker: now.speaker?.name ?? null, volume: now.speaker?.volume ?? null, shuffle: now.shuffle } : { playing: false, item: null, speaker: null });
  } catch (err) {
    return refusal(err, "read");
  }
}

/**
 * GET /api/music/token : a short-lived Spotify access token for a screen that
 * plays music itself. Spotify's in-page player can't start without one. It is
 * the account's ordinary hour-long token (never the refresh token), handed
 * only to a paired device.
 */
export async function screenToken(): Promise<ActionResult> {
  const denied = await gate();
  if (denied) return denied;
  try {
    return ok({ token: await accessToken() });
  } catch (err) {
    return refusal(err, "read");
  }
}

/** DELETE /api/music/connect : sign the household's Spotify account out of Hearth. */
export async function disconnectMusic(): Promise<ActionResult> {
  await updateLink(() => null);
  forgetAccess();
  invalidateNow();
  nowCache.value = null;
  return noContent();
}
