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
}

interface HubState {
  turns: Map<string, Turn>;
  queue: string[];
  /** Bridge long-polls waiting for a turn. */
  waiters: Set<(turn: Turn | null) => void>;
  bridgeSeenAt: number;
  recent: number[];
  /** The bridge's last word on who has taught it their voice, or null since this process started. */
  voices: VoicesSummary | null;
}

const g = globalThis as typeof globalThis & { __hearthEmber?: HubState };
g.__hearthEmber ??= { turns: new Map(), queue: [], waiters: new Set(), bridgeSeenAt: 0, recent: [], voices: null };
const hub = g.__hearthEmber;
hub.voices ??= null;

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

/** Add events to a turn (ignored once it has ended). */
function append(turn: Turn, events: EmberEvent[]): void {
  for (const event of events) {
    if (turn.state === "ended") break;
    turn.events.push(event);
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
    const gone =
      (turn.endedAt !== null && now - turn.endedAt > KEEP_ENDED_MS) || now - turn.createdAt > KEEP_ANY_MS;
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

/** The hub itself adds an event (a tool changed something). */
export function addHubEvent(id: string, event: EmberEvent): void {
  const turn = hub.turns.get(id);
  if (turn && !turn.cancelled) append(turn, [event]);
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
        if (event.type === "audio") turn.events[sent - 1] = { type: "audio", rate: event.rate, b64: "" };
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
