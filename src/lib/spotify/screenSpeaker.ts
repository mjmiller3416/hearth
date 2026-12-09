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

const SDK_URL = "https://sdk.scdn.co/spotify-player.js";
const SDK_TIMEOUT_MS = 15_000;
/** How loud the page plays when Spotify hasn't said otherwise (0 to 1). */
const START_VOLUME = 0.8;
/** While Ember listens or speaks, the music drops to this share of its volume. */
const DUCK_TO = 0.2;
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
const FADE_STEPS = 8;
/** How long a screen may say "Starting" before it says something more useful. */
const READY_TIMEOUT_MS = 15_000;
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
let sdk: Promise<void> | null = null;
/** The volume before Ember ducked it, or null when it isn't ducked. */
let ducked: { from: number; to: number } | null = null;
/** Whether Ember wants the music down; the volume follows it one change at a time. */
let duckWanted = false;
let unduckTimer: ReturnType<typeof setTimeout> | undefined;
/** The volume change in progress: changes run one after another, never interleaved. */
let duckChain: Promise<void> = Promise.resolve();

function set(next: ScreenSpeakerState): void {
  state = next;
  for (const listener of listeners) listener();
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

/** Hearth's hour-long Spotify token for this paired screen ("" when it can't be had). */
async function fetchToken(): Promise<string> {
  try {
    const res = await fetch("/api/music/token", { cache: "no-store" });
    if (!res.ok) return "";
    const body = (await res.json()) as { token?: unknown };
    return typeof body.token === "string" ? body.token : "";
  } catch {
    return "";
  }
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

/** Register this screen with Spotify as a speaker called `name`. Safe to call again. */
export async function startScreenSpeaker(name: string): Promise<void> {
  if (player && state.name === name) return;
  stopScreenSpeaker();
  const mine = ++generation;
  const mineStill = () => mine === generation;
  set({ status: "starting", name, detail: null, deviceId: null });
  // Asked before anything else, so a failure further on can give the real reason.
  const protectedPlayback = await hasProtectedPlayback();
  if (!mineStill()) return;
  /** Say what went wrong. With no protected playback, that is the reason whatever Spotify's player reports. */
  const failed = (status: "unsupported" | "refused", detail: string) => {
    if (!mineStill()) return;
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
    volume: START_VOLUME,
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
  p.addListener("authentication_error", () => failed("refused", "Spotify didn't accept the sign-in. Connect Spotify again in Settings."));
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

/** Take this screen off Spotify's list of speakers. */
export function stopScreenSpeaker(): void {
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

/** Count a touch that has just happened (the Settings switch) as the one the browser wants. */
export function activateScreenSpeaker(): void {
  onTouch();
}

/** Move the player's volume from `from` to `to` in small steps. */
async function glide(p: SdkPlayer, from: number, to: number): Promise<void> {
  for (let i = 1; i <= FADE_STEPS; i++) {
    await p.setVolume(from + ((to - from) * i) / FADE_STEPS);
    if (i < FADE_STEPS) await new Promise((r) => setTimeout(r, FADE_MS / FADE_STEPS));
  }
}

/** Bring the player to what `duckWanted` says, once. Runs on `duckChain`. */
async function settleDuck(): Promise<void> {
  const p = player;
  if (!p || state.status !== "ready") {
    ducked = null;
    return;
  }
  try {
    if (duckWanted && !ducked) {
      const from = await p.getVolume();
      const to = from * DUCK_TO;
      ducked = { from, to };
      await glide(p, from, to);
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
export function duckScreenSpeaker(on: boolean): void {
  clearTimeout(unduckTimer);
  const settle = (wanted: boolean) => {
    duckWanted = wanted;
    duckChain = duckChain.then(settleDuck);
  };
  if (on) settle(true);
  else unduckTimer = setTimeout(() => settle(false), UNDUCK_AFTER_MS);
}
