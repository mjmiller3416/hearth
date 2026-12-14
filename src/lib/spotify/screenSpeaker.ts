// A Hearth screen as a Spotify speaker, through Spotify's Web Playback SDK.
// CLIENT-ONLY, and a store outside React (like lib/ember/client): the player
// is one object that outlives any component.
//
// With "Play music on this screen" on (Settings → Music, per device), the page
// registers itself with Spotify under a name ("Hearth Wall"). It then shows up
// among the account's speakers like any other, so Ember, the Spotify app and
// the default-speaker setting can all send music to it.
//
// What it needs from the browser: protected playback (EME, as Netflix does) and
// permission to make sound. Browsers hold sound back until the page has been
// touched once after loading, so the first touch anywhere "activates" the
// player (and resumes music the browser had held back). Whether a given wall's
// browser has protected playback is asked first (`hasProtectedPlayback`), so a
// screen without it says exactly that instead of a vague failure. Nothing else
// on the screen is affected either way.
//
// Spotify's player can drop off Spotify's list without telling the page (the
// wall's did overnight on 2026-12-10 and stayed off for two days, while
// Penelope's own voice kept working). So while the switch is on, a keeper
// checks every minute that Spotify still lists this screen and starts the
// player again from nothing when it doesn't, or when it has been stuck short
// of "ready". Penelope can also ask for that at once (`checkScreenSpeaker`).
// Spotify's list is checked by name as well as by id: since 2026-12-11 the
// list gives the screen a steady id of its own, never the one the player was
// told when it got ready, and a check by id alone took every playing screen
// for missing and started it again (the music stopped about once a minute).

import { onScreenVolume, screenGain, screenVolumeKnown } from "@/lib/volume/client";

const SDK_URL = "https://sdk.scdn.co/spotify-player.js";
const SDK_TIMEOUT_MS = 15_000;
/** How loud the page plays when Spotify hasn't said otherwise (0 to 1). */
const START_VOLUME = 0.8;
/**
 * While Ember listens or speaks, the music drops to this share of its volume.
 * 0.2 until 2026-12-11; the puck across the room has to hear over it, and its
 * echo cancelling only knows the puck's own speaker, not this one.
 */
const DUCK_TO = 0.1;
/**
 * The music comes back up only after Ember has been quiet this long, so one
 * exchange (listen, think, answer, listen for a reply) is one dip rather than
 * a swell between every step. The wall's microphone has no echo cancellation,
 * so the dip itself has to stay: it is what lets the speech model hear over
 * the music.
 */
const UNDUCK_AFTER_MS = 2500;
/** Volume changes glide over this long instead of jumping. */
const FADE_MS = 400;
/** Going down is quicker: the first words after her name come straight after it. */
const DUCK_DOWN_MS = 150;
const FADE_STEPS = 8;
/** How long a screen may say "Starting" before it says something more useful. */
const READY_TIMEOUT_MS = 15_000;
/** How often the keeper looks at a screen that should be a speaker. */
const CHECK_EVERY_MS = 60_000;
/** A screen must have been ready this long before its absence from Spotify's list counts. */
const SETTLE_BEFORE_CHECK_MS = 20_000;
/** Spotify's list can lag; one absence is looked at again after this before it is believed. */
const RECHECK_MS = 10_000;
/** How long a screen may stay short of "ready" before it starts again; longer after each try in a row. */
const RETRY_AFTER_MS = [30_000, 60_000, 120_000, 300_000];
/** Tries at Hearth's token route before the player is told there is none. */
const TOKEN_TRIES = 3;
/** What a screen says when its browser has no protected playback at all. */
const NO_PROTECTED_PLAYBACK =
  "This browser won't play protected music, which Spotify needs. In a kiosk browser, turn on its setting for DRM protected content and reload. Otherwise install the Spotify app on this tablet and choose it as the usual speaker.";

export type ScreenSpeakerStatus =
  | "off"
  | "starting"
  /** Registered with Spotify and able to play. */
  | "ready"
  /** Registered, but the browser wants the page touched before it will make sound. */
  | "needs-tap"
  /** This browser can't do protected playback, or the player couldn't be loaded. */
  | "unsupported"
  /** Spotify refused the account (not Premium) or the sign-in (connect again). */
  | "refused";

export interface ScreenSpeakerState {
  status: ScreenSpeakerStatus;
  /** The name this screen has among Spotify's speakers. */
  name: string | null;
  /** A sentence about what went wrong, when something did. */
  detail: string | null;
  /** Spotify's id for this screen while it is registered (it changes with every page load). */
  deviceId: string | null;
}

interface SdkEvent {
  device_id?: string;
  message?: string;
}
interface SdkPlayer {
  connect(): Promise<boolean>;
  disconnect(): void;
  addListener(event: string, listener: (event: SdkEvent) => void): boolean;
  activateElement(): Promise<void>;
  resume(): Promise<void>;
  getVolume(): Promise<number>;
  setVolume(volume: number): Promise<void>;
}
interface SdkGlobal {
  Player: new (options: { name: string; getOAuthToken: (give: (token: string) => void) => void; volume?: number }) => SdkPlayer;
}
type SdkWindow = Window & { Spotify?: SdkGlobal; onSpotifyWebPlaybackSDKReady?: () => void };

export const SCREEN_SPEAKER_OFF: ScreenSpeakerState = { status: "off", name: null, detail: null, deviceId: null };

let state: ScreenSpeakerState = SCREEN_SPEAKER_OFF;
const listeners = new Set<() => void>();
let player: SdkPlayer | null = null;
/** Bumped by every start and stop, so a start that was overtaken lets go of what it made. */
let generation = 0;
/** The name this screen should be registered under while the switch is on; null when it is off. */
let wanted: string | null = null;
/** When `state.status` last changed (ms). */
let statusSince = 0;
/** The keeper's timer while the switch is on. */
let keeper: ReturnType<typeof setInterval> | undefined;
/** One keeper check at a time. */
let checking = false;
/** Restarts in a row without Spotify confirming the screen; sets the wait before the next. */
let restarts = 0;
/** This browser can't do protected playback at all: starting again won't help. */
let hopeless = false;
let sdk: Promise<void> | null = null;
/**
 * Set once the bridge says this screen's own volume is the room's one knob (the puck's dial,
 * "Penelope, louder"): the player then comes back from every ducking to `START_VOLUME`, not
 * to wherever it was. An evening of "turn it down" had left it at 20 of 100, with no way
 * left to bring it back by voice.
 */
let restAt: number | null = null;

/** The screen's own volume is the room's knob: this player keeps to its usual level. */
export function restScreenSpeaker(): void {
  restAt = START_VOLUME * screenGain("music");
}

/**
 * The music's own level changed (src/lib/volume): with the room's volume known, the
 * player rests at its usual level turned down to the music's level, and moves there
 * now unless Penelope has it ducked (it comes back up to the new level).
 */
function followMusicLevel(): void {
  if (!screenVolumeKnown()) return;
  restAt = START_VOLUME * screenGain("music");
  const p = player;
  if (!p || state.status !== "ready") return;
  duckChain = duckChain.then(async () => {
    try {
      if (ducked) {
        // Ducked: both ends of the ducking move, and the player moves with them
        // (2026-12-13). Only the two numbers used to change, and the way back up
        // is taken only when the player is found at the ducked level: a timer that
        // stopped ringing while Penelope was talking left the music at a sliver of
        // its volume, with nothing short of a new player to bring it back.
        const was = ducked;
        const from = restAt ?? was.from;
        const to = from * DUCK_TO;
        const current = await p.getVolume();
        if (player !== p || ducked !== was) return;
        // Not where the ducking left it: someone set it meanwhile, and theirs stands.
        if (Math.abs(current - was.to) < 0.02) await p.setVolume(to);
        if (player === p && ducked === was) ducked = { from, to };
        return;
      }
      const current = await p.getVolume();
      if (restAt !== null && Math.abs(current - restAt) > 0.01) await glide(p, current, restAt);
    } catch {
      // The player went away; the next one starts at the right level.
    }
  });
}
onScreenVolume(followMusicLevel);

/** The volume before Ember ducked it, or null when it isn't ducked. */
let ducked: { from: number; to: number } | null = null;
/** Whether Ember wants the music down; the volume follows it one change at a time. */
let duckWanted = false;
let unduckTimer: ReturnType<typeof setTimeout> | undefined;
/** The volume change in progress: changes run one after another, never interleaved. */
let duckChain: Promise<void> = Promise.resolve();

function set(next: ScreenSpeakerState): void {
  const readyAgain = next.status === "ready" && state.status !== "ready";
  if (next.status !== state.status) statusSince = Date.now();
  state = next;
  for (const listener of listeners) listener();
  // What the ducking still owes this player (see settleDuck) is settled now that it can be.
  if (readyAgain) duckChain = duckChain.then(settleDuck);
}

export function getScreenSpeaker(): ScreenSpeakerState {
  return state;
}

export function subscribeScreenSpeaker(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Load Spotify's player script once. */
function loadSdk(): Promise<void> {
  const w = window as SdkWindow;
  if (w.Spotify) return Promise.resolve();
  sdk ??= new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("timed out")), SDK_TIMEOUT_MS);
    const done = () => {
      clearTimeout(timer);
      resolve();
    };
    // The script calls this when it is ready; it must exist before the script runs.
    w.onSpotifyWebPlaybackSDKReady = done;
    const script = document.createElement("script");
    script.src = SDK_URL;
    script.async = true;
    script.onerror = () => {
      clearTimeout(timer);
      reject(new Error("blocked"));
    };
    document.head.appendChild(script);
  }).catch((err) => {
    sdk = null; // a later try may reach it
    throw err;
  });
  return sdk;
}

/**
 * Whether this browser can play protected audio at all (EME with a key system
 * Spotify uses: Widevine on Android and Chrome, PlayReady on Edge). A kiosk
 * browser often ships with it switched off. A "no" doesn't stop the attempt
 * (the check can't speak for every browser); it decides what a failure says.
 */
async function hasProtectedPlayback(): Promise<boolean> {
  const ask = navigator.requestMediaKeySystemAccess?.bind(navigator);
  if (!ask) return false;
  const wanted: MediaKeySystemConfiguration[] = [
    { initDataTypes: ["cenc"], audioCapabilities: [{ contentType: 'audio/mp4; codecs="mp4a.40.2"' }] },
  ];
  for (const system of ["com.widevine.alpha", "com.microsoft.playready", "com.apple.fps"]) {
    try {
      await ask(system, wanted);
      return true;
    } catch {
      // not this one
    }
  }
  return false;
}

/**
 * Hearth's hour-long Spotify token for this paired screen ("" when it can't be
 * had). Tried a few times: Spotify's player takes "" as a refused sign-in, and
 * a deploy's few seconds of downtime must not count as one.
 */
async function fetchToken(): Promise<string> {
  for (let attempt = 1; attempt <= TOKEN_TRIES; attempt++) {
    try {
      const res = await fetch("/api/music/token", { cache: "no-store" });
      if (res.ok) {
        const body = (await res.json()) as { token?: unknown };
        if (typeof body.token === "string" && body.token) return body.token;
      } else if (res.status < 500) {
        return ""; // a real answer (not connected, not set up): asking again won't change it
      }
    } catch {
      // Hearth unreachable for a moment
    }
    if (attempt < TOKEN_TRIES) await new Promise((r) => setTimeout(r, 2000 * attempt));
  }
  return "";
}

/** A touch anywhere lets the browser make sound for the player, and starts music it had held back. */
function onTouch(): void {
  const p = player;
  if (!p) return;
  const heldBack = state.status === "needs-tap";
  void p.activateElement().then(
    () => {
      if (player !== p) return;
      if (state.status === "needs-tap") set({ ...state, status: "ready", detail: null });
      // Spotify thinks the song is playing; the browser had refused the sound.
      if (heldBack) void p.resume().catch(() => {});
    },
    () => {},
  );
}

/** Register this screen with Spotify as a speaker called `name`, and keep it registered. Safe to call again. */
export async function startScreenSpeaker(name: string): Promise<void> {
  if (player && state.name === name && wanted === name) return;
  stopScreenSpeaker();
  wanted = name;
  startKeeper();
  await connect(name);
}

/** Make a fresh player and register it with Spotify as `name`. */
async function connect(name: string): Promise<void> {
  const mine = ++generation;
  const mineStill = () => mine === generation;
  set({ status: "starting", name, detail: null, deviceId: null });
  // Asked before anything else, so a failure further on can give the real reason.
  const protectedPlayback = await hasProtectedPlayback();
  if (!mineStill()) return;
  /** Say what went wrong. With no protected playback, that is the reason whatever Spotify's player reports. */
  const failed = (status: "unsupported" | "refused", detail: string) => {
    if (!mineStill()) return;
    if (!protectedPlayback) hopeless = true;
    set(protectedPlayback ? { status, name, detail, deviceId: null } : { status: "unsupported", name, detail: NO_PROTECTED_PLAYBACK, deviceId: null });
  };
  try {
    await loadSdk();
  } catch {
    failed("unsupported", "Spotify's player couldn't be loaded in this browser.");
    return;
  }
  const Sdk = (window as SdkWindow).Spotify;
  if (!mineStill() || !Sdk) return;

  const p = new Sdk.Player({
    name,
    getOAuthToken: (give) => void fetchToken().then(give),
    volume: restAt ?? START_VOLUME,
  });
  p.addListener("ready", (e) => {
    if (mineStill()) set({ status: "ready", name, detail: null, deviceId: e.device_id ?? null });
  });
  p.addListener("not_ready", () => {
    if (mineStill()) set({ status: "starting", name, detail: "Spotify lost this screen for a moment.", deviceId: null });
  });
  p.addListener("autoplay_failed", () => {
    if (mineStill()) set({ status: "needs-tap", name, detail: "Touch the screen once so the music can play.", deviceId: state.deviceId });
  });
  p.addListener("initialization_error", (e) => failed("unsupported", e.message || "This browser can't play protected music."));
  p.addListener("authentication_error", (e) => {
    // Spotify's player also wants profile scopes Hearth never asks for (user-read-email,
    // user-read-private). It says so as an authentication error, twice, and then gets
    // ready and plays anyway (seen on the wall, 2026-12-11), so that one isn't a refusal.
    if (/scope/i.test(e.message ?? "")) console.warn("[music] Spotify's player:", e.message);
    else failed("refused", "Spotify didn't accept the sign-in. Connect Spotify again in Settings.");
  });
  p.addListener("account_error", () => failed("refused", "Spotify only plays here for a Premium account."));
  p.addListener("playback_error", (e) => {
    console.warn("[music] this screen couldn't play something:", e.message ?? "");
  });

  player = p;
  window.addEventListener("pointerdown", onTouch);
  const connected = await p.connect().catch(() => false);
  if (!mineStill()) return;
  if (!connected) {
    if (state.status === "starting") failed("unsupported", "Spotify's player wouldn't start in this browser.");
    return;
  }
  // Spotify's player can go quiet instead of reporting a failure. Don't leave
  // the screen saying "Starting" for ever.
  setTimeout(() => {
    if (!mineStill() || state.status !== "starting") return;
    if (!protectedPlayback) failed("unsupported", NO_PROTECTED_PLAYBACK);
    else set({ status: "starting", name, detail: "Still waiting for Spotify. Check this screen's connection.", deviceId: null });
  }, READY_TIMEOUT_MS);
}

/**
 * Spotify's id for this screen once it has registered, or null when it doesn't
 * get there in `timeoutMs` (or can't). For "make this screen the usual speaker".
 */
export function whenScreenSpeakerReady(timeoutMs: number): Promise<string | null> {
  return new Promise((resolve) => {
    const finish = (id: string | null) => {
      clearTimeout(timer);
      listeners.delete(look);
      resolve(id);
    };
    const look = () => {
      if ((state.status === "ready" || state.status === "needs-tap") && state.deviceId) finish(state.deviceId);
      else if (state.status === "unsupported" || state.status === "refused") finish(null);
    };
    const timer = setTimeout(() => finish(null), timeoutMs);
    listeners.add(look);
    look();
  });
}

/** Take this screen off Spotify's list of speakers, and stop keeping it there. */
export function stopScreenSpeaker(): void {
  wanted = null;
  restarts = 0;
  hopeless = false;
  stopKeeper();
  teardown();
}

/** Let go of the player (Spotify drops the screen from its list) and say "off". */
function teardown(): void {
  generation++;
  window.removeEventListener("pointerdown", onTouch);
  clearTimeout(unduckTimer);
  ducked = null;
  duckWanted = false;
  if (player) {
    try {
      player.disconnect();
    } catch {
      // already gone
    }
    player = null;
  }
  if (state.status !== "off") set(SCREEN_SPEAKER_OFF);
}

// ── The keeper ──

function onBack(): void {
  if (document.visibilityState === "visible") void checkScreenSpeaker(false);
}

function startKeeper(): void {
  if (keeper) return;
  keeper = setInterval(() => void checkScreenSpeaker(false), CHECK_EVERY_MS);
  document.addEventListener("visibilitychange", onBack);
  window.addEventListener("online", onBack);
}

function stopKeeper(): void {
  clearInterval(keeper);
  keeper = undefined;
  document.removeEventListener("visibilitychange", onBack);
  window.removeEventListener("online", onBack);
}

/**
 * Whether Spotify lists this screen among the account's speakers right now
 * (by its player's id, or by its name: see the top of this file); null when
 * that can't be told.
 */
async function listedBySpotify(deviceId: string, name: string): Promise<boolean | null> {
  try {
    const res = await fetch("/api/music/speakers", { cache: "no-store" });
    if (!res.ok) return null;
    const body = (await res.json()) as { speakers?: { id?: unknown; name?: unknown }[] };
    return Array.isArray(body.speakers) ? body.speakers.some((s) => s.id === deviceId || s.name === name) : null;
  } catch {
    return null;
  }
}

/** Start the player again from nothing, as a page load would. */
function restart(why: string): void {
  const name = wanted;
  if (!name) return;
  restarts++;
  console.warn(`[music] starting this screen's speaker again: ${why}`);
  teardown();
  void connect(name);
}

/**
 * Make sure this screen is still one of Spotify's speakers, and start it again
 * if it isn't. The keeper calls it every minute; `urgent` is Penelope having
 * just failed to find it (the "speakers" stamp, see `pickSpeaker` in
 * lib/spotify/actions.ts), so one absence is enough and no wait applies.
 */
export async function checkScreenSpeaker(urgent: boolean): Promise<void> {
  if (!wanted || checking || hopeless) return;
  if (!urgent && document.visibilityState !== "visible") return;
  checking = true;
  try {
    const age = Date.now() - statusSince;
    if (state.status === "ready" || state.status === "needs-tap") {
      const id = state.deviceId;
      if (!id || (!urgent && age < SETTLE_BEFORE_CHECK_MS)) return;
      const name = wanted;
      let listed = await listedBySpotify(id, name);
      if (listed === false && !urgent) {
        await new Promise((r) => setTimeout(r, RECHECK_MS));
        if (state.deviceId !== id || wanted !== name) return; // it moved on by itself meanwhile
        listed = await listedBySpotify(id, name);
      }
      if (listed === false) restart("Spotify doesn't list it any more");
      else if (listed) restarts = 0;
      return;
    }
    // Still starting (or stuck there, or refused): give a start its time, then try again.
    const wait = RETRY_AFTER_MS[Math.min(restarts, RETRY_AFTER_MS.length - 1)];
    if (state.status === "starting" && age < (urgent ? READY_TIMEOUT_MS : wait)) return;
    if (!urgent && age < wait) return;
    restart(`it was ${state.status}${state.detail ? ` (${state.detail})` : ""}`);
  } finally {
    checking = false;
  }
}

/** Count a touch that has just happened (the Settings switch) as the one the browser wants. */
export function activateScreenSpeaker(): void {
  onTouch();
}

/** Move the player's volume from `from` to `to` in small steps, over `ms`. */
async function glide(p: SdkPlayer, from: number, to: number, ms = FADE_MS): Promise<void> {
  for (let i = 1; i <= FADE_STEPS; i++) {
    await p.setVolume(from + ((to - from) * i) / FADE_STEPS);
    if (i < FADE_STEPS) await new Promise((r) => setTimeout(r, ms / FADE_STEPS));
  }
}

/**
 * Bring the player to what `duckWanted` says, once. Runs on `duckChain`.
 *
 * A player that isn't ready for a moment (Spotify lost the screen, the browser
 * wants a touch) can't be moved, but what it is owed is kept and settled when
 * it is ready again (`set`). Until 2026-12-13 the way back up was forgotten
 * here instead, and a player that came back did so at the ducked level, a
 * tenth of its volume, until it was started again.
 */
async function settleDuck(): Promise<void> {
  const p = player;
  if (!p) {
    ducked = null;
    return;
  }
  if (state.status !== "ready") return;
  try {
    if (duckWanted && !ducked) {
      const current = await p.getVolume();
      const from = restAt ?? current;
      const to = from * DUCK_TO;
      ducked = { from, to };
      await glide(p, current, to, DUCK_DOWN_MS);
    } else if (!duckWanted && ducked) {
      const { from, to } = ducked;
      ducked = null;
      const current = await p.getVolume();
      // Someone changed the volume meanwhile ("Penelope, turn it up"): theirs stands.
      if (Math.abs(current - to) < 0.02) await glide(p, current, from);
    }
  } catch {
    ducked = null;
  }
}

/**
 * Turn the music down while Ember listens or speaks, and back up once she has
 * been quiet for a moment (`UNDUCK_AFTER_MS`). If someone changed the volume
 * meanwhile, their change stands.
 */
export function duckScreenSpeaker(on: boolean, now = false): void {
  clearTimeout(unduckTimer);
  const settle = (wanted: boolean) => {
    duckWanted = wanted;
    duckChain = duckChain.then(settleDuck);
  };
  if (on) settle(true);
  // `now`: she said nothing (the music itself was the answer), so there is no talk to wait out.
  else if (now) settle(false);
  else unduckTimer = setTimeout(() => settle(false), UNDUCK_AFTER_MS);
}
