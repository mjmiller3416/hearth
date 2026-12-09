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
// player; a kiosk browser can be set to allow sound without it. Whether a given
// wall's WebView has protected playback is only known by trying: a failure
// shows here as `unsupported`, in words, and nothing else is affected.

const SDK_URL = "https://sdk.scdn.co/spotify-player.js";
const SDK_TIMEOUT_MS = 15_000;
/** How loud the page plays when Spotify hasn't said otherwise (0 to 1). */
const START_VOLUME = 0.8;
/** While Ember listens or speaks, the music drops to this share of its volume. */
const DUCK_TO = 0.2;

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
  getVolume(): Promise<number>;
  setVolume(volume: number): Promise<void>;
}
interface SdkGlobal {
  Player: new (options: { name: string; getOAuthToken: (give: (token: string) => void) => void; volume?: number }) => SdkPlayer;
}
type SdkWindow = Window & { Spotify?: SdkGlobal; onSpotifyWebPlaybackSDKReady?: () => void };

export const SCREEN_SPEAKER_OFF: ScreenSpeakerState = { status: "off", name: null, detail: null };

let state: ScreenSpeakerState = SCREEN_SPEAKER_OFF;
const listeners = new Set<() => void>();
let player: SdkPlayer | null = null;
/** Bumped by every start and stop, so a start that was overtaken lets go of what it made. */
let generation = 0;
let sdk: Promise<void> | null = null;
/** The volume before Ember ducked it, or null when it isn't ducked. */
let ducked: { from: number; to: number } | null = null;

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

/** A touch anywhere lets the browser make sound for the player. */
function onTouch(): void {
  const p = player;
  if (!p) return;
  void p.activateElement().then(
    () => {
      if (player === p && state.status === "needs-tap") set({ ...state, status: "ready", detail: null });
    },
    () => {},
  );
}

/** Register this screen with Spotify as a speaker called `name`. Safe to call again. */
export async function startScreenSpeaker(name: string): Promise<void> {
  if (player && state.name === name) return;
  stopScreenSpeaker();
  const mine = ++generation;
  set({ status: "starting", name, detail: null });
  try {
    await loadSdk();
  } catch {
    if (mine === generation) set({ status: "unsupported", name, detail: "Spotify's player couldn't be loaded in this browser." });
    return;
  }
  const Sdk = (window as SdkWindow).Spotify;
  if (mine !== generation || !Sdk) return;

  const p = new Sdk.Player({
    name,
    getOAuthToken: (give) => void fetchToken().then(give),
    volume: START_VOLUME,
  });
  const mineStill = () => mine === generation;
  p.addListener("ready", () => {
    if (mineStill()) set({ status: "ready", name, detail: null });
  });
  p.addListener("not_ready", () => {
    if (mineStill()) set({ status: "starting", name, detail: "Spotify lost this screen for a moment." });
  });
  p.addListener("autoplay_failed", () => {
    if (mineStill()) set({ status: "needs-tap", name, detail: "Touch the screen once so it can play." });
  });
  p.addListener("initialization_error", (e) => {
    if (mineStill()) set({ status: "unsupported", name, detail: e.message || "This browser can't play protected music." });
  });
  p.addListener("authentication_error", () => {
    if (mineStill()) set({ status: "refused", name, detail: "Spotify didn't accept the sign-in. Connect Spotify again in Settings." });
  });
  p.addListener("account_error", () => {
    if (mineStill()) set({ status: "refused", name, detail: "Spotify only plays here for a Premium account." });
  });
  p.addListener("playback_error", (e) => {
    console.warn("[music] this screen couldn't play something:", e.message ?? "");
  });

  player = p;
  window.addEventListener("pointerdown", onTouch);
  const connected = await p.connect().catch(() => false);
  if (!mineStill()) return;
  if (!connected && state.status === "starting") {
    set({ status: "unsupported", name, detail: "Spotify's player wouldn't start in this browser." });
  }
}

/** Take this screen off Spotify's list of speakers. */
export function stopScreenSpeaker(): void {
  generation++;
  window.removeEventListener("pointerdown", onTouch);
  ducked = null;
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

/**
 * Turn the music down while Ember listens or speaks, and back up after. If
 * someone changed the volume meanwhile ("Ember, turn it up"), their change
 * stands.
 */
export async function duckScreenSpeaker(on: boolean): Promise<void> {
  const p = player;
  if (!p || state.status !== "ready") return;
  try {
    if (on) {
      if (ducked) return;
      const from = await p.getVolume();
      const to = from * DUCK_TO;
      ducked = { from, to };
      await p.setVolume(to);
    } else if (ducked) {
      const { from, to } = ducked;
      ducked = null;
      const current = await p.getVolume();
      if (Math.abs(current - to) < 0.02) await p.setVolume(from);
    }
  } catch {
    ducked = null;
  }
}
