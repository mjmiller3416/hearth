// Ember, Hearth's voice assistant. Client-safe types shared by the screens and
// the hub. The contract with the bridge is docs/ember.md.

/** The name people say. One constant: the bridge has its own copy (WAKE_WORD). */
export const WAKE_WORD = "Penelope";

/** Everything a turn's stream can carry to a screen. */
export type EmberEvent =
  /** What Ember heard, with the wake word taken off. */
  | { type: "heard"; text: string }
  /** The screen was only listening for its name, and this wasn't for Ember. */
  | { type: "ignored" }
  /** A few plain words while a tool runs ("Checking the calendar"). */
  | { type: "thinking"; label: string }
  /** A piece of the reply, in order. */
  | { type: "say"; text: string }
  /** Speech: signed 16-bit little-endian mono PCM at `rate`, base64. */
  | { type: "audio"; rate: number; b64: string }
  /** Who the home server recognised by voice (a household member's key and name). */
  | { type: "speaker"; key: string; name: string }
  /** Something Ember did changed these areas: screens showing them refetch. */
  | { type: "changed"; areas: string[] }
  /** The end. `spoken` false = no audio came (the screen uses its own voice). */
  | { type: "done"; spoken: boolean; expects_reply: boolean }
  /** The end, with a sentence fit to show and to say. */
  | { type: "error"; message: string };

export interface EmberStatus {
  /** False until a bridge token is set: no screen shows the microphone. */
  configured: boolean;
  /** True while the bridge on the home server has checked in recently. */
  online: boolean;
  wake_word: string;
}

/** One household member's voice, as Settings shows it. */
export interface MemberVoice {
  key: string;
  name: string;
  role: "adult" | "kid";
  /** Sentences learned (the fingerprint), and clips of the name kept for the wake word. */
  sentences: number;
  wake: number;
  /** True once there are enough sentences for the voice to be recognised. */
  ready: boolean;
  updated: string | null;
}

/** GET /api/ember/voices: who has taught the assistant their voice. */
export interface VoicesStatus {
  configured: boolean;
  online: boolean;
  /** False until the home server has the voice model, or when it hasn't reported since a restart. */
  available: boolean;
  /** True once the home server has reported since Hearth started. */
  known: boolean;
  /** Sentences needed before a voice is recognised. */
  readyAt: number;
  members: MemberVoice[];
}

/** A ringing timer nobody quiets stops by itself after this (screens and the room's volume agree). */
export const RING_FOR_MS = 3 * 60_000;

/** A kitchen timer or an alarm: something that rings at `endsAt`. */
export interface EmberTimer {
  id: string;
  /** What it is for ("pasta"), or "" for a plain timer. */
  label: string;
  /** When it rings, ISO. */
  endsAt: string;
  /** How long it was set for, in seconds (an alarm: from when it was set). */
  seconds: number;
  /** "timer" counts down; "alarm" rings at a time of day. */
  kind: "timer" | "alarm";
}

export interface TimersPayload {
  timers: EmberTimer[];
  /** The server's clock, ISO, so a screen with a wrong clock still counts right. */
  now: string;
  /**
   * When Ember last changed each area ("shopping", "calendar", ...) from a turn
   * no screen was part of (a Voice PE puck's), in ms. A screen refetches the
   * areas whose stamp moved since its last read.
   */
  changed?: Record<string, number>;
  /** Each sound's level on the screens (src/lib/volume). */
  volume?: import("@/lib/volume/types").ScreenVolume;
}

/** The window event screens listen for when Ember changed something. */
export const EMBER_CHANGED_EVENT = "hearth:changed";

/**
 * A window event: a turn ended with nothing said (music was started, paused or
 * changed, and the music is the answer). Whatever turned the music down for the
 * turn brings it back at once instead of after its usual pause.
 */
export const EMBER_QUIET_END_EVENT = "hearth:ember-quiet-end";
/**
 * Sent on `window` when the bridge says this screen's own volume is the room's one knob
 * (the puck's dial and "louder" move it): the music player keeps to its usual level.
 */
export const EMBER_ONE_VOLUME_EVENT = "hearth:ember-one-volume";

// ── The camera check (src/lib/ember/faces.ts, ember_bridge/faces.py) ──

/** How long one camera check runs. */
export const CHECK_MS = 3 * 60_000;
/** The longest one person's face teaching runs (it needs about 10 seconds of clear looks). */
export const TEACH_MS = 45_000;
/** A window event from the relay stream: who the camera sees in front of the wall. */
export const FACE_PRESENCE_EVENT = "hearth:face-presence";

/** What one still came to: no face, too far, too dark, blurry, clear enough, several, or no still. */
export type FaceVerdict = "none" | "far" | "dark" | "blurry" | "good" | "several" | "unseen";

export interface FaceSeen {
  /** Width as a share of the picture's width (0 to 1). */
  size: number;
  /** The detector's confidence (0 to 1). */
  score: number;
  /** Mean brightness of the face (0 to 255). */
  light: number;
  /** Sharpness: higher is sharper. */
  sharp: number;
  verdict: FaceVerdict;
}

export interface FaceReading {
  at: string;
  verdict: FaceVerdict;
  /** Mean brightness of the whole still (0 to 255). */
  light: number | null;
  faces: FaceSeen[];
}

export interface FaceCheckStatus {
  /** The assistant is set up at all (a bridge token exists). */
  configured: boolean;
  /** The home server has asked for checks recently, so starting one will do something. */
  watching: boolean;
  running: boolean;
  /** When the running check stops by itself (ISO), or null. */
  until: string | null;
  /** The latest still's numbers, from the running or the last check. */
  reading: FaceReading | null;
  /** The running or the last check, counted. */
  tally: { looks: number; withFace: number; good: number; best: number | null } | null;
  /** A face being taught right now, or null. */
  teach: FaceTeaching | null;
  /** The last teaching that finished, until another starts. */
  taught: { member: string; at: string } | null;
  /** Who the home server knows by face (counts only), or null until it has said. */
  book: FaceBookSummary | null;
  /** Who the camera last said was in front of the wall. */
  presence: FacePresence | null;
  /** The camera is watching for the wall now. */
  watch: boolean;
}

export interface FaceTeaching {
  member: string;
  looks: number;
  needed: number;
  verdict: FaceVerdict | null;
  until: string;
}

export interface FaceBookSummary {
  /** False when the home server has no face recogniser installed. */
  available: boolean;
  readyAt: number;
  members: Record<string, { prints: number; ready: boolean; updated: string | null }>;
}

export interface FacePresence {
  /** A member's key, or null for nobody (or several people). */
  member: string | null;
  several: boolean;
  at: string;
}
