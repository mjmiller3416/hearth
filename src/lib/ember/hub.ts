import { randomBytes } from "node:crypto";
import type { EmberEvent } from "./types";

// Ember's hub: the turns passing between the screens and the bridge. SERVER-ONLY.
//
// A screen makes a turn (a few seconds of speech, or typed words). The bridge,
// long-polling from the home server, takes it, and posts back events as it
// hears, thinks and speaks. The screen reads those events as a stream. Nothing
// here is written to disk and no audio is kept: a turn lives in memory for a
// couple of minutes and is gone.
//
// Hearth runs as one instance, so this state is simply held on globalThis
// (every route in the process sees the same copy, and it survives dev reloads).

/** A turn nobody took within this long fails: the bridge is down. */
const UNCLAIMED_MS = 20_000;
/** A taken turn with no word from the bridge for this long has been dropped. */
const SILENT_MS = 90_000;
/** How long a finished turn stays readable (a screen may still be draining it). */
const KEEP_ENDED_MS = 60_000;
/** A turn older than this is removed whatever its state. */
const KEEP_ANY_MS = 5 * 60_000;
/** The bridge counts as online for this long after it last asked for work. */
const ONLINE_MS = 90_000;
/** Screens may start this many turns a minute between them. */
const TURNS_PER_MINUTE = 40;

export interface TurnSpeaker {
  key: string;
  name: string;
  role: "adult" | "kid";
}

/** A voice sample from Settings (docs/ember.md): the bridge learns it instead of answering. */
export interface TurnVoice {
  member: string;
  purpose: "sentence" | "wake" | "forget";
}

/** Who has taught the assistant their voice, as the bridge last said (counts only). */
export interface VoicesSummary {
  available: boolean;
  readyAt: number;
  members: Record<string, { sentences: number; wake: number; ready: boolean; updated: string | null }>;
}

export interface Turn {
  id: string;
  conversation: string;
  kind: "audio" | "text";
  /** The recording (WAV), dropped as soon as the bridge has it. */
  audio: Buffer | null;
  /**
   * A puck's turn: the id of the recording the bridge kept on the home server
   * (2026-12-14). Its audio never comes here; the bridge looks it up itself
   * when it takes the turn.
   */
  recordingId: string | null;
  text: string | null;
  wake: boolean;
  device: string;
  speaker: TurnSpeaker | null;
  /** Set only on a voice sample. */
  voice: TurnVoice | null;
  createdAt: number;
  state: "queued" | "claimed" | "ended";
  cancelled: boolean;
  /** When the bridge took it, or last sent something. */
  touchedAt: number;
  endedAt: number | null;
  events: EmberEvent[];
  /** Wake-ups for whoever is reading the stream. */
  listeners: Set<() => void>;
  /**
   * Set on a turn a puck heard and a screen speaks (`relayTurn`): what the
   * screen said once it had finished playing the reply, or null until then.
   */
  played: { expectsReply: boolean } | null;
  /** True for a puck's turn spoken by a screen. */
  relayed: boolean;
  /**
   * How a puck whose microphone the home server hears came by the recording
   * (docs/ember-satellite.md, "Hearing on the server"): `named` when it opens
   * with her name, `open` when it was said in the few seconds she keeps
   * listening after an answer that asked nothing, so it may not be meant for
   * her. Null for everything else.
   */
  heard: "named" | "open" | null;
  /**
   * A message Mitchell typed in Mission Control for the wall to say
   * (`announceTurn`): the bridge speaks exactly this, in her voice, and asks
   * Claude nothing. Null for every other turn.
   */
  announce: string | null;
  /** When the first piece of speech was sent to the screen, or null. */
  speechAt?: number | null;
  /** How long the speech sent so far takes to play, in ms. */
  speechMs?: number;
}

/**
 * What a screen that speaks for a puck is told (docs/ember-satellite.md,
 * "Speaking on a screen"): the puck heard the name (`wake`, so the screen
 * shows it is listening and turns its music down), the question is a turn to
 * follow (`turn`), nobody said anything after all (`idle`), or the person
 * stopped it at the puck (`stop`).
 */
export type RelayMessage =
  /**
   * `sound`: play the "heard you" sound (a wake by name, not the listening after an answer).
   * `oneVolume`: the screen's own volume is the room's one knob, so its music player keeps
   * to its usual level.
   */
  | { type: "wake"; sound?: boolean; oneVolume?: boolean }
  | { type: "turn"; id: string; conversation: string }
  | { type: "idle" }
  | { type: "stop"; id: string }
  /** Who the camera sees in front of the wall (lib/ember/faces.ts): a member, several people, or nobody. */
  | { type: "presence"; member: string | null; several: boolean };

interface HubState {
  turns: Map<string, Turn>;
  queue: string[];
  /** Bridge long-polls waiting for a turn. */
  waiters: Set<(turn: Turn | null) => void>;
  bridgeSeenAt: number;
  recent: number[];
  /** The bridge's last word on who has taught it their voice, or null since this process started. */
  voices: VoicesSummary | null;
  /** Screens that speak for a puck, by kind of screen ("wall"): each one's open stream. */
  relays: Map<string, Set<(message: RelayMessage) => void>>;
  /** When the last messages from Mission Control were taken (`announceTurn`), for its own limit. */
  announced: number[];
}

const g = globalThis as typeof globalThis & { __hearthEmber?: HubState };
g.__hearthEmber ??= { turns: new Map(), queue: [], waiters: new Set(), bridgeSeenAt: 0, recent: [], voices: null, relays: new Map(), announced: [] };
const hub = g.__hearthEmber;
hub.voices ??= null;
hub.relays ??= new Map();
hub.announced ??= [];

/** The bridge says who has taught it their voice (it posts on start, on change, and every few minutes). */
export function setVoices(summary: VoicesSummary): void {
  hub.voices = summary;
}

/** Who has taught the assistant their voice, or null when the bridge hasn't said since a restart. */
export function getVoices(): VoicesSummary | null {
  return hub.voices;
}

const newId = (prefix: string) => `${prefix}_${randomBytes(12).toString("hex")}`;
const isEnd = (e: EmberEvent) => e.type === "done" || e.type === "error" || e.type === "ignored";

/** True while the bridge has asked for work recently. */
export function bridgeOnline(): boolean {
  return Date.now() - hub.bridgeSeenAt < ONLINE_MS;
}

function notify(turn: Turn): void {
  for (const wake of [...turn.listeners]) wake();
}

/**
 * When a turn's reply has been said, as far as the hub can tell: the bridge
 * sends the speech much faster than it plays, so `done` arrives while the
 * screen still has most of a long answer to say. Measuring from `done` called
 * a 40-second answer "ended, nothing played" while the wall was mid-sentence,
 * and the puck then didn't listen for the reply (2026-12-13).
 */
function saidBy(turn: Turn): number {
  const playedOut = turn.speechAt ? turn.speechAt + (turn.speechMs ?? 0) : 0;
  return Math.max(turn.endedAt ?? 0, playedOut);
}

/** Add events to a turn (ignored once it has ended). */
function append(turn: Turn, events: EmberEvent[]): void {
  for (const event of events) {
    if (turn.state === "ended") break;
    turn.events.push(event);
    if (event.type === "audio" && event.rate > 0) {
      // 16-bit mono: two bytes a sample, four base64 characters for three bytes.
      turn.speechAt ??= Date.now();
      turn.speechMs = (turn.speechMs ?? 0) + ((event.b64.length * 3) / 4 / 2 / event.rate) * 1000;
    }
    if (isEnd(event)) {
      turn.state = "ended";
      turn.endedAt = Date.now();
      turn.audio = null;
    }
  }
  turn.touchedAt = Date.now();
  notify(turn);
}

/** End turns the bridge never took or went quiet on, and forget old ones. */
function sweep(): void {
  const now = Date.now();
  for (const turn of hub.turns.values()) {
    if (turn.state === "queued" && now - turn.createdAt > UNCLAIMED_MS) {
      hub.queue = hub.queue.filter((id) => id !== turn.id);
      // A screen only listening for its name gets no error: nobody asked anything.
      append(turn, [turn.wake ? { type: "ignored" } : { type: "error", message: "I can't reach my brain right now. Try again in a minute." }]);
    } else if (turn.state === "claimed" && now - turn.touchedAt > SILENT_MS) {
      append(turn, [{ type: "error", message: "I lost my train of thought. Try that again." }]);
    }
    // An ended turn is kept until its speech has had time to play: the screen
    // still has to say it has finished (`markPlayed`).
    const gone = turn.endedAt !== null ? now - saidBy(turn) > KEEP_ENDED_MS : now - turn.createdAt > KEEP_ANY_MS;
    if (gone && turn.listeners.size === 0) hub.turns.delete(turn.id);
  }
}

export type CreateResult = { ok: true; turn: Turn } | { ok: false; status: number; error: string };

/** A screen starts a turn. */
export function createTurn(input: {
  kind: "audio" | "text";
  audio: Buffer | null;
  text: string | null;
  wake: boolean;
  device: string;
  speaker: TurnSpeaker | null;
  conversation: string | null;
  voice?: TurnVoice | null;
  recordingId?: string | null;
  announce?: string | null;
}): CreateResult {
  sweep();
  const now = Date.now();
  hub.recent = hub.recent.filter((t) => now - t < 60_000);
  if (hub.recent.length >= TURNS_PER_MINUTE) {
    return { ok: false, status: 429, error: "Give me a moment to catch up." };
  }
  if (!bridgeOnline()) {
    return { ok: false, status: 503, error: "I can't reach my brain right now. Try again in a minute." };
  }
  hub.recent.push(now);

  const turn: Turn = {
    id: newId("t"),
    conversation: input.conversation && /^c_[0-9a-f]{24}$/.test(input.conversation) ? input.conversation : newId("c"),
    kind: input.kind,
    audio: input.audio,
    recordingId: input.recordingId ?? null,
    text: input.text,
    wake: input.wake,
    device: input.device,
    speaker: input.speaker,
    voice: input.voice ?? null,
    createdAt: now,
    state: "queued",
    cancelled: false,
    touchedAt: now,
    endedAt: null,
    events: [],
    listeners: new Set(),
    played: null,
    relayed: false,
    heard: null,
    announce: input.announce ?? null,
  };
  hub.turns.set(turn.id, turn);

  // Straight to a waiting bridge if there is one; otherwise it queues.
  const waiter = hub.waiters.values().next().value;
  if (waiter) {
    hub.waiters.delete(waiter);
    turn.state = "claimed";
    waiter(turn);
  } else {
    hub.queue.push(turn.id);
  }
  return { ok: true, turn };
}

/**
 * The bridge asks for the next turn, waiting up to `waitMs`. Resolves null when
 * none came (or the request went away). Asking is also the bridge's heartbeat.
 */
export function nextTurn(waitMs: number, signal: AbortSignal): Promise<Turn | null> {
  hub.bridgeSeenAt = Date.now();
  sweep();
  // The request has already gone away: an abort that has happened never fires
  // the listener below, so this would wait on as a ghost and could be handed a
  // turn that nobody receives (it then ends "I lost my train of thought").
  if (signal.aborted) return Promise.resolve(null);
  while (hub.queue.length > 0) {
    const turn = hub.turns.get(hub.queue.shift()!);
    if (turn && turn.state === "queued" && !turn.cancelled) {
      turn.state = "claimed";
      turn.touchedAt = Date.now();
      return Promise.resolve(turn);
    }
  }
  return new Promise((resolve) => {
    const settle = (turn: Turn | null) => {
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      hub.waiters.delete(settle);
      hub.bridgeSeenAt = Date.now();
      if (turn) turn.touchedAt = Date.now();
      resolve(turn);
    };
    const onAbort = () => settle(null);
    const timer = setTimeout(() => settle(null), waitMs);
    signal.addEventListener("abort", onAbort, { once: true });
    hub.waiters.add(settle);
  });
}

// ── Speaking for a puck ─────────────────────────────────────────────────────
// A Voice PE puck hears the question; a screen in the same room (the wall,
// with its Bluetooth speaker) shows and speaks the answer. The screen keeps a
// stream open (`openRelay`); the bridge says when the puck heard the name and
// hands the recording over as an ordinary turn for that screen (`relayTurn`),
// which the bridge then takes back through `nextTurn` like any other.

/** A screen starts speaking for pucks. Returns the call that stops it. */
export function openRelay(device: string, send: (message: RelayMessage) => void): () => void {
  let screens = hub.relays.get(device);
  if (!screens) hub.relays.set(device, (screens = new Set()));
  screens.add(send);
  return () => {
    screens.delete(send);
  };
}

/** How many screens of this kind are speaking for pucks right now. */
export function relayScreens(device: string): number {
  return hub.relays.get(device)?.size ?? 0;
}

/** Tell every screen of this kind. Returns how many were told. */
export function tellRelay(device: string, message: RelayMessage): number {
  const screens = [...(hub.relays.get(device) ?? [])];
  for (const send of screens) send(message);
  return screens.length;
}

/**
 * The bridge hands over what a puck heard, for a screen of kind `device` to
 * speak. Refused (409) when no such screen is listening: the puck then answers
 * by itself. The turn goes to the bridge like a screen's own, carrying only
 * `recordingId`: the recording itself stays on the home server.
 */
export function relayTurn(input: {
  recordingId: string;
  device: string;
  conversation: string | null;
  speaker: TurnSpeaker | null;
  heard?: "named" | "open" | null;
}): CreateResult {
  if (relayScreens(input.device) === 0) return { ok: false, status: 409, error: "No screen is speaking for the puck." };
  // The bridge is the one calling, so it is there, whatever its last poll for
  // work says: straight after Hearth restarts that poll may not have come back
  // yet, and the puck's question was refused as "can't reach my brain".
  hub.bridgeSeenAt = Date.now();
  const created = createTurn({
    kind: "audio",
    audio: null,
    recordingId: input.recordingId,
    text: null,
    wake: false,
    device: input.device,
    speaker: input.speaker,
    conversation: input.conversation,
  });
  if (!created.ok) return created;
  created.turn.relayed = true;
  created.turn.heard = input.heard ?? null;
  tellRelay(input.device, { type: "turn", id: created.turn.id, conversation: created.turn.conversation });
  return created;
}

/** Messages from Mission Control the wall will say in a minute, at most. */
export const ANNOUNCE_PER_MINUTE = 6;

/**
 * A message typed in Mission Control, for the screens of kind `device` to say
 * in Penelope's voice (2026-12-18, Mitchell: "send messages to the wall ...
 * Penelope would say it over the wonderboom"). It travels like a puck's turn:
 * the screen is told to follow it and plays what the bridge sends, and the
 * bridge speaks `text` as it is, without Claude. 409 when no such screen is
 * open, so the sender can say the message went nowhere.
 */
export function announceTurn(input: { text: string; device: string }): CreateResult {
  if (relayScreens(input.device) === 0) return { ok: false, status: 409, error: "The wall isn't open right now." };
  const now = Date.now();
  hub.announced = hub.announced.filter((t) => now - t < 60_000);
  if (hub.announced.length >= ANNOUNCE_PER_MINUTE) {
    return { ok: false, status: 429, error: "That's a lot of messages. Give it a minute." };
  }
  const created = createTurn({
    kind: "text",
    audio: null,
    text: null,
    wake: false,
    device: input.device,
    speaker: null,
    conversation: null,
    announce: input.text,
  });
  if (!created.ok) {
    if (created.status === 503) return { ok: false, status: 503, error: "Penelope isn't running on the home server right now." };
    return created;
  }
  hub.announced.push(now);
  created.turn.relayed = true;
  tellRelay(input.device, { type: "turn", id: created.turn.id, conversation: created.turn.conversation });
  return created;
}

/** How long past a relayed turn's end the screen has to say it finished playing it. */
const PLAYED_GRACE_MS = 30_000;

/** The screen has finished playing a relayed turn's reply. */
export function markPlayed(id: string, expectsReply: boolean): boolean {
  const turn = hub.turns.get(id);
  if (!turn || !turn.relayed) return false;
  turn.played ??= { expectsReply };
  notify(turn);
  return true;
}

/**
 * The bridge waits, up to `waitMs`, for the screen to finish playing a relayed
 * turn. Resolves with what the screen said, `ended` when the turn ended with
 * nothing to play (an error, or stopped), or null when the wait ran out.
 */
export function whenPlayed(id: string, waitMs: number, signal: AbortSignal): Promise<{ expectsReply: boolean } | "ended" | null> {
  const turn = hub.turns.get(id);
  if (!turn) return Promise.resolve("ended");
  const answer = () => {
    if (turn.played) return turn.played;
    // Ended without anything to play: an error the screen says itself, or a stop.
    if (turn.cancelled) return "ended" as const;
    // Its speech should have finished long ago and no screen said so: the
    // screen went away mid-turn.
    if (turn.endedAt !== null && Date.now() - saidBy(turn) > PLAYED_GRACE_MS) return "ended" as const;
    return null;
  };
  const now = answer();
  if (now || signal.aborted) return Promise.resolve(now);
  return new Promise((resolve) => {
    // `over`: the wait ran out or the bridge hung up. The timer says so itself
    // rather than comparing clocks: a timer may fire a millisecond early, and
    // the wait then never ended at all.
    const settle = (over: boolean) => {
      const result = answer();
      if (!result && !over) return;
      clearTimeout(timer);
      turn.listeners.delete(onChange);
      signal.removeEventListener("abort", onOver);
      resolve(result);
    };
    const onChange = () => settle(false);
    const onOver = () => settle(true);
    const timer = setTimeout(onOver, waitMs);
    turn.listeners.add(onChange);
    signal.addEventListener("abort", onOver, { once: true });
  });
}

/** A turn by id, or null. */
export function getTurn(id: string): Turn | null {
  return hub.turns.get(id) ?? null;
}

/** The bridge has the recording now: let it go. */
export function releaseAudio(turn: Turn): void {
  turn.audio = null;
}

/**
 * The bridge posts events for a turn. Returns whether the person has stopped
 * it, or null when the hub no longer knows the turn.
 */
export function pushEvents(id: string, events: EmberEvent[]): { cancelled: boolean } | null {
  hub.bridgeSeenAt = Date.now();
  const turn = hub.turns.get(id);
  if (!turn) return null;
  if (turn.cancelled) return { cancelled: true };
  append(turn, events);
  return { cancelled: false };
}

/**
 * The hub itself adds an event (a tool changed something). False when the
 * turn's screen can no longer hear it (stopped, ended or forgotten).
 */
export function addHubEvent(id: string, event: EmberEvent): boolean {
  const turn = hub.turns.get(id);
  if (!turn || turn.cancelled || turn.state === "ended") return false;
  append(turn, [event]);
  return true;
}

/** The person stopped it. The bridge learns on its next post. */
export function cancelTurn(id: string): boolean {
  const turn = hub.turns.get(id);
  if (!turn) return false;
  turn.cancelled = true;
  hub.queue = hub.queue.filter((q) => q !== id);
  if (turn.state !== "ended") {
    turn.state = "ended";
    turn.endedAt = Date.now();
    turn.audio = null;
    notify(turn);
  }
  return true;
}

/**
 * A screen reads a turn: every event so far, then each new one as it comes,
 * ending after the last. Yields null now and then so the caller can send a
 * keep-alive. Stops when the reader goes away.
 */
export async function* readTurn(id: string, signal: AbortSignal): AsyncGenerator<EmberEvent | null> {
  const turn = hub.turns.get(id);
  if (!turn) return;
  let sent = 0;
  let wake: () => void = () => {};
  const listener = () => wake();
  // Read through a function: the state changes under us (the sweep, the
  // bridge's posts), which the type checker can't see across an `await`.
  const ended = () => turn.state === "ended";
  turn.listeners.add(listener);
  signal.addEventListener("abort", listener, { once: true });
  try {
    while (!signal.aborted) {
      while (sent < turn.events.length) {
        const event = turn.events[sent++];
        yield event;
        // Speech is the bulk of a turn: once a screen has it, don't hold a copy.
        // Not for a puck's turn, which every open wall reads: two walls took
        // the pieces between them, each saying half of the answer.
        if (event.type === "audio" && !turn.relayed) turn.events[sent - 1] = { type: "audio", rate: event.rate, b64: "" };
      }
      if (ended()) return;
      // The sweep may be what ends it (nobody took it, or the bridge went quiet).
      sweep();
      if (sent < turn.events.length || ended()) continue;
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, 10_000);
        wake = () => {
          clearTimeout(timer);
          resolve();
        };
      });
      if (sent >= turn.events.length && !ended()) yield null;
    }
  } finally {
    turn.listeners.delete(listener);
    signal.removeEventListener("abort", listener);
  }
}
