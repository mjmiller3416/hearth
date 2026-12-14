import { Microphone, MicError, SpeechPlayer } from "./audio";
import { wakeScreen } from "@/lib/screenSchedule";
import { EMBER_CHANGED_EVENT, EMBER_ONE_VOLUME_EVENT, EMBER_QUIET_END_EVENT, FACE_PRESENCE_EVENT, type EmberEvent, type EmberStatus } from "./types";

// Ember on a screen: one conversation at a time, from the tap (or the name)
// to the last spoken word. CLIENT-ONLY.
//
// This is a small store outside React (read with useSyncExternalStore in
// components/ember) because a turn is a long asynchronous thing with a
// microphone, a stream and a speaker attached, and none of that belongs in
// render. Components read `getState()` and call `ask()`, `say()` and `stop()`.
//
// A wall can also speak for a Voice PE puck (`watchRelay`): the puck hears
// the name and the question, and the wall shows the turn, turns its music
// down and says the answer through its own speaker, as if it had heard it.

export type EmberPhase =
  /** Nothing happening. */
  | "idle"
  /** The microphone is open for a question. */
  | "listening"
  /** The question is with the bridge. */
  | "thinking"
  /** The answer is being spoken. */
  | "speaking";

export interface EmberState {
  /** Null until the first status check. */
  status: EmberStatus | null;
  phase: EmberPhase;
  /** Whether the panel is showing. */
  open: boolean;
  /**
   * True while the turn on screen is one a puck heard (`watchRelay`). The
   * panel stays hidden for those: the puck's ring, right beside the wall, is
   * the sign she is listening and thinking (2026-12-14, Mitchell).
   */
  relayed: boolean;
  /** What Ember heard. */
  heard: string;
  /** Who the home server recognised by voice for this turn, or null. */
  speakerName: string | null;
  /** The answer so far. */
  reply: string;
  /** A few words about what it is doing ("Checking the calendar"). */
  label: string | null;
  /** A sentence to show when something went wrong. */
  error: string | null;
  /** True while this screen is listening for its name. */
  wakeArmed: boolean;
  /** False when this browser can't record (no microphone, or not HTTPS). */
  canListen: boolean;
  /**
   * True when the browser refused the microphone even though the page has been
   * touched: a setting is in the way (a kiosk browser's, usually), not a
   * missing first tap.
   */
  micBlocked: boolean;
}

const QUESTION = { noSpeechMs: 7000, silenceMs: 850, maxMs: 15_000 };
/** A follow-up belongs to the same conversation for this long after the last answer. */
const CONVERSATION_MS = 90_000;
/** How long an answer stays on screen after it has been spoken. */
const LINGER_MS = 7000;
const STATUS_EVERY_MS = 30_000;
/**
 * The longest the browser's own voice is waited on: a slow voice manages about
 * ten letters a second, so this is well past the end of anything really said.
 */
const SPEAK_BASE_MS = 5000;
const SPEAK_MS_PER_LETTER = 120;
const SPEAK_MAX_MS = 3 * 60_000;

let state: EmberState = {
  status: null,
  phase: "idle",
  open: false,
  relayed: false,
  heard: "",
  speakerName: null,
  reply: "",
  label: null,
  error: null,
  wakeArmed: false,
  canListen: false,
  micBlocked: false,
};
const listeners = new Set<() => void>();

function set(patch: Partial<EmberState>): void {
  state = { ...state, ...patch };
  listeners.forEach((l) => l());
}

export function getState(): EmberState {
  return state;
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The server's view before anything is known (also the server render). */
export const INITIAL_STATE: EmberState = state;

// ── What the turn needs to know about this screen ───────────────────────────

let context: { speaker: string | null; device: string } = { speaker: null, device: "personal" };

/** Who's looking and what kind of screen this is; kept current by <EmberMount>. */
export function setContext(next: { speaker: string | null; device: string }): void {
  context = next;
}

// ── Machinery ───────────────────────────────────────────────────────────────

const mic = typeof window === "undefined" ? null : new Microphone();
const player = typeof window === "undefined" ? null : new SpeechPlayer();

let turn: { abort: AbortController; id: string | null } | null = null;
let conversation: { id: string; at: number } | null = null;
let lingerTimer: ReturnType<typeof setTimeout> | undefined;
let wakeWanted = false;
let wakeLoop: AbortController | null = null;
/** True while Settings is recording a voice sample: the name-listener stays paused. */
let sampling = false;

/** Loudness goes straight to a CSS variable: it changes too often for React. */
function level(value: number): void {
  document.documentElement.style.setProperty("--ember-level", value.toFixed(3));
}

function conversationId(): string | null {
  return conversation && Date.now() - conversation.at < CONVERSATION_MS ? conversation.id : null;
}

/**
 * Say a sentence with the browser's own voice (when the bridge sent no audio).
 *
 * Given up on after as long as the words could take (2026-12-13): a browser
 * can have the speech API with no voice behind it (a kiosk's WebView), or
 * lose a long sentence part way, and then says neither "ended" nor "failed".
 * The turn waited on that for good, with the music held down.
 */
function speakLocally(text: string, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (typeof speechSynthesis === "undefined" || !text.trim()) return resolve();
    const utterance = new SpeechSynthesisUtterance(text);
    const finish = () => {
      clearTimeout(limit);
      signal.removeEventListener("abort", cancel);
      resolve();
    };
    const cancel = () => {
      speechSynthesis.cancel();
      finish();
    };
    utterance.onend = finish;
    utterance.onerror = finish;
    signal.addEventListener("abort", cancel, { once: true });
    const limit = setTimeout(cancel, Math.min(SPEAK_MAX_MS, SPEAK_BASE_MS + text.length * SPEAK_MS_PER_LETTER));
    speechSynthesis.speak(utterance);
  });
}

/** Read a turn's event stream, calling `onEvent` for each event in order. */
function readStream(id: string, signal: AbortSignal, onEvent: (e: EmberEvent) => void): Promise<void> {
  return readEvents(`/api/ember/turns/${id}/stream`, signal, onEvent);
}

/** Read a server-sent event stream to its end, calling `onData` with each `data:` line's JSON. */
async function readEvents<T>(path: string, signal: AbortSignal, onEvent: (e: T) => void): Promise<void> {
  const res = await fetch(path, { signal, cache: "no-store" });
  if (!res.ok || !res.body) throw new Error(`stream ${res.status}`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    let cut: number;
    while ((cut = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      for (const line of block.split("\n")) {
        if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)) as T);
      }
    }
  }
}

/**
 * Let go of the microphone once nothing needs it: no turn that may still ask
 * something back, no voice sample being read, no listening for the name. It is
 * kept open through a conversation on purpose (see Microphone), but until
 * 2026-12-13 only Stop and Close ever let go of it: after an ordinary answer,
 * or a tap nobody spoke after, it stayed on until the page was reloaded.
 */
function releaseMic(): void {
  if (wakeWanted || turn || sampling) return;
  mic?.close();
}

/** Close the panel now, with nothing left going on. */
function closePanel(): void {
  clearTimeout(lingerTimer);
  set({ open: false, heard: "", reply: "", label: null, error: null });
  releaseMic();
}

/** Close the panel once what it shows has had its time on screen. */
function scheduleClose(): void {
  clearTimeout(lingerTimer);
  lingerTimer = setTimeout(() => {
    if (state.phase === "idle") closePanel();
  }, LINGER_MS);
}

/** Show an error for a few seconds (and say it, when sound is allowed). */
function fail(message: string, signal?: AbortSignal): void {
  set({ phase: "idle", open: true, error: message, label: null });
  if (signal && !signal.aborted) void speakLocally(message, signal);
  scheduleClose();
}

/**
 * One turn: send the recording or the words, then follow the reply to its
 * end. `quiet` is a turn made by the name-listener: nothing shows unless the
 * bridge says it really was for Ember. `relayed` is a turn a puck heard
 * (`watchRelay`): nothing is sent, the turn is only followed, and the end is
 * reported back so the puck can listen for a reply.
 */
async function runTurn(input: { wav?: Blob; text?: string; quiet: boolean; relayed?: { id: string; conversation: string } }): Promise<void> {
  const abort = new AbortController();
  turn = { abort, id: null };
  const { signal } = abort;
  clearTimeout(lingerTimer);
  if (!input.quiet) set({ phase: "thinking", open: true, relayed: Boolean(input.relayed), error: null, label: null, reply: "", speakerName: null });
  else set({ relayed: false, ...(state.speakerName ? { speakerName: null } : {}) });

  let ended: Extract<EmberEvent, { type: "done" | "error" | "ignored" }> | null = null;
  let gotAudio = false;
  /** A puck's turn: tell the hub the screen is done with it (once), so the puck may listen again. */
  let reported = false;
  const report = (expectsReply: boolean) => {
    if (!input.relayed || reported) return;
    reported = true;
    void fetch(`/api/ember/turns/${input.relayed.id}/played`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ expects_reply: expectsReply }),
      keepalive: true,
    }).catch(() => {});
  };
  try {
    let made: { id: string; conversation: string };
    if (input.relayed) {
      made = input.relayed;
    } else {
      const query = new URLSearchParams({ device: context.device, wake: input.quiet ? "1" : "0" });
      if (context.speaker) query.set("speaker", context.speaker);
      const known = conversationId();
      if (known) query.set("conversation", known);
      const res = input.wav
        ? await fetch(`/api/ember/turns?${query}`, { method: "POST", headers: { "content-type": "audio/wav" }, body: input.wav, signal })
        : await fetch("/api/ember/turns", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ text: input.text, speaker: context.speaker, device: context.device, conversation: known }),
            signal,
          });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { error?: string } | null;
        if (!input.quiet) fail(body?.error ?? "I can't reach my brain right now.", signal);
        return;
      }
      made = (await res.json()) as { id: string; conversation: string };
    }
    turn.id = made.id;

    await readStream(made.id, signal, (event) => {
      switch (event.type) {
        case "heard":
          // A name-listener's turn becomes visible here: it was for Ember. If
          // the screen is in its off hours, that wakes it.
          if (input.quiet) wakeScreen();
          set({ heard: event.text, open: true, phase: "thinking", error: null, reply: input.quiet ? "" : state.reply });
          break;
        case "speaker":
          set({ speakerName: event.name });
          break;
        case "thinking":
          set({ label: event.label });
          break;
        case "say":
          set({ reply: state.reply + event.text, label: null });
          break;
        case "audio":
          gotAudio = true;
          player?.enqueue(event.b64, event.rate);
          if (state.phase !== "speaking") set({ phase: "speaking", label: null });
          break;
        case "changed":
          window.dispatchEvent(new CustomEvent(EMBER_CHANGED_EVENT, { detail: { areas: event.areas } }));
          break;
        case "done":
        case "error":
        case "ignored":
          ended = event;
          break;
      }
    });

    const end = ended as Extract<EmberEvent, { type: "done" | "error" | "ignored" }> | null;
    if (signal.aborted) return;
    if (!end) {
      // The stream closed without saying how the turn ended: it was cancelled
      // somewhere else, or Hearth restarted under it. What is still queued is
      // not the rest of an answer, and nothing else was going to close the panel
      // (2026-12-13: it stayed up with half an answer, holding the wall's idle return).
      player?.stop();
      scheduleClose();
      return;
    }
    if (end.type === "ignored") {
      // Not for her. A turn that was already showing has nothing left to show.
      if (!input.quiet) closePanel();
      return;
    }
    conversation = { id: made.conversation, at: Date.now() };
    if (end.type === "error") {
      fail(end.message, signal);
      return;
    }
    // Speak: the bridge's voice when it came, the browser's own when it didn't.
    if (gotAudio && player) {
      await player.whenIdle();
    } else if (state.reply) {
      set({ phase: "speaking" });
      await speakLocally(state.reply, signal);
    }
    if (signal.aborted) return;
    conversation = { id: made.conversation, at: Date.now() };
    const nothingSaid = !end.spoken && !gotAudio && !state.reply;
    if (nothingSaid) {
      // Nothing was said: music was started or changed, and the music is the answer.
      // It comes back up now, not after the pause that follows her talking.
      window.dispatchEvent(new CustomEvent(EMBER_QUIET_END_EVENT));
    }
    set({ phase: "idle", label: null });
    if (input.relayed) {
      // The puck listens for the answer, not this screen.
      report(end.expects_reply);
    } else if (end.expects_reply && mic?.isOpen) {
      // It asked something back: listen for the answer without another tap.
      turn = null;
      void listenAndAsk();
      return;
    }
    // The turn is over: the microphone may go when the panel does.
    if (turn?.abort === abort) turn = null;
    // An answer stays up for a moment. With nothing said (the music did it, or the
    // words weren't for her) there is nothing to leave up: the panel goes at once
    // (2026-12-13; it used to sit empty for seven seconds).
    if (nothingSaid) closePanel();
    else scheduleClose();
  } catch (err) {
    if (!signal.aborted && !input.quiet) {
      console.error("[ember] turn failed:", err);
      fail("I lost the connection. Try that again.", signal);
    }
  } finally {
    report(false);
    if (turn?.abort === abort) turn = null;
    if (state.phase !== "idle" && state.phase !== "listening" && !turn) set({ phase: "idle" });
    if (!turn) resumeWake();
  }
}

// ── Speaking for a Voice PE puck ────────────────────────────────────────────

/** The relay stream's messages (`RelayMessage` in lib/ember/hub.ts). */
type RelayMessage =
  | { type: "wake"; sound?: boolean; oneVolume?: boolean }
  | { type: "turn"; id: string; conversation: string }
  | { type: "idle" }
  | { type: "stop"; id: string }
  | { type: "presence"; member: string | null; several: boolean };

/**
 * A puck that heard the name but sent nothing more within this long is given
 * up on. Longer than the bridge's longest run (8 s waiting for speech, then up
 * to 15 s of recording, then the hand-over): at 20 s, until 2026-12-13, a long
 * question's "listening" left the screen just before its answer arrived.
 */
const RELAY_LISTEN_MS = 30_000;

let relay: AbortController | null = null;
/** True while the screen shows "listening" for a puck (between `wake` and `turn`/`idle`). */
let relayListening = false;
let relayTimer: ReturnType<typeof setTimeout> | undefined;

/** Leave the "listening for the puck" look, if it is showing. */
function endRelayListening(): void {
  clearTimeout(relayTimer);
  if (!relayListening) return;
  relayListening = false;
  if (state.phase === "listening" && !turn) {
    set({ phase: "idle", open: false, heard: "", reply: "", label: null });
    resumeWake();
  }
}

function onRelay(message: RelayMessage): void {
  switch (message.type) {
    case "wake":
      // The puck heard the name: whatever this screen was doing gives way.
      if (turn) stop();
      pauseWake();
      wakeScreen();
      clearTimeout(lingerTimer);
      relayListening = true;
      // Before the music is turned down for her: it comes back up to its usual level.
      if (message.oneVolume) window.dispatchEvent(new Event(EMBER_ONE_VOLUME_EVENT));
      // The "heard you" sound comes from this screen (the room's speaker), not the puck.
      if (message.sound) void player?.unlock().then(() => player?.heardYou()).catch(() => {});
      set({ phase: "listening", open: true, relayed: true, heard: "", reply: "", label: null, error: null, speakerName: null });
      clearTimeout(relayTimer);
      relayTimer = setTimeout(endRelayListening, RELAY_LISTEN_MS);
      break;
    case "turn":
      clearTimeout(relayTimer);
      relayListening = false;
      if (turn) stop();
      pauseWake();
      // Sound for this page was allowed once already (the kiosk allows it outright).
      void player?.unlock().catch(() => {});
      void runTurn({ quiet: false, relayed: { id: message.id, conversation: message.conversation } });
      break;
    case "idle":
      endRelayListening();
      break;
    case "stop":
      if (turn?.id === message.id) stop();
      break;
    case "presence":
      // Who the camera sees in front of the wall: FaceSwitch decides what to do with it.
      window.dispatchEvent(
        new CustomEvent(FACE_PRESENCE_EVENT, { detail: { member: message.member, several: message.several } }),
      );
      break;
  }
}

/**
 * Speak for the household's Voice PE puck on this screen: keep the relay
 * stream open (opening it again after any drop) and act on what it says.
 * Returns the call that stops it.
 */
export function watchRelay(device: string): () => void {
  relay?.abort();
  const watch = new AbortController();
  relay = watch;
  void (async () => {
    let wait = 1000;
    while (!watch.signal.aborted) {
      const began = Date.now();
      try {
        await readEvents<RelayMessage>(`/api/ember/relay?device=${encodeURIComponent(device)}`, watch.signal, onRelay);
      } catch {
        // dropped, or the server is restarting: open it again below
      }
      if (watch.signal.aborted) break;
      // A stream that stayed open a while was healthy: start the waits over.
      if (Date.now() - began > 60_000) wait = 1000;
      await new Promise((resolve) => setTimeout(resolve, wait));
      wait = Math.min(wait * 2, 30_000);
    }
  })();
  return () => {
    watch.abort();
    if (relay === watch) relay = null;
    endRelayListening();
  };
}

/** Open the microphone for one question, then ask it. */
async function listenAndAsk(): Promise<void> {
  if (!mic) return;
  const abort = new AbortController();
  turn = { abort, id: null };
  clearTimeout(lingerTimer);
  set({ phase: "listening", open: true, relayed: false, error: null, heard: "", label: null, speakerName: null });
  const result = await mic.listen({ ...QUESTION, onLevel: level, signal: abort.signal });
  if (turn?.abort !== abort) return;
  turn = null;
  if (result.kind === "speech") {
    await runTurn({ wav: result.wav, quiet: false });
    return;
  }
  set({ phase: "idle" });
  if (result.kind === "silence") {
    set({ open: false, heard: "", reply: "", label: null });
  }
  // Nobody spoke: nothing is waiting on the microphone any more.
  releaseMic();
  resumeWake();
}

// ── Listening for the name ──────────────────────────────────────────────────

/**
 * While armed and nothing else is going on: record each thing said near the
 * screen and send it for the bridge to check for "Ember". Most come back
 * ignored and nothing shows.
 */
function resumeWake(): void {
  // While a puck is hearing the question, the puck is the ear: the screen's own stays shut.
  if (!wakeWanted || wakeLoop || turn || sampling || relayListening || !mic?.isOpen || !state.status?.online) return;
  const loop = new AbortController();
  wakeLoop = loop;
  void (async () => {
    try {
      while (!loop.signal.aborted && wakeWanted && !turn) {
        const result = await mic.listen({
          noSpeechMs: Number.POSITIVE_INFINITY,
          silenceMs: 700,
          maxMs: 12_000,
          signal: loop.signal,
        });
        if (result.kind !== "speech" || loop.signal.aborted || turn) break;
        wakeLoop = null;
        await runTurn({ wav: result.wav, quiet: true });
        return; // runTurn's own end resumes the loop
      }
    } finally {
      if (wakeLoop === loop) wakeLoop = null;
    }
  })();
}

function pauseWake(): void {
  wakeLoop?.abort();
  wakeLoop = null;
}

/**
 * Remember whether the browser itself is refusing the microphone. A refusal on
 * a page nobody has touched yet may only be the browser waiting for a tap, so
 * it counts only once the page has been touched. Pass nothing after a success.
 */
function noteMic(err?: unknown): void {
  const touched = navigator.userActivation?.hasBeenActive ?? true;
  const blocked = err instanceof MicError && err.blocked && touched;
  if (blocked !== state.micBlocked) set({ micBlocked: blocked });
}

/**
 * Turn "listen for your name" on or off for this page. Turning it on opens the
 * microphone, so it must come from a tap (the browser asks permission).
 */
export async function armWake(on: boolean, silent = false): Promise<boolean> {
  wakeWanted = on;
  if (!on) {
    pauseWake();
    if (!turn) mic?.close();
    set({ wakeArmed: false });
    return true;
  }
  try {
    await mic?.open();
    await player?.unlock();
  } catch (err) {
    wakeWanted = false;
    set({ wakeArmed: false });
    noteMic(err);
    // On a page that has just loaded the browser may want a tap first: the
    // caller tries again then, so there is nothing to show yet.
    if (!silent && err instanceof MicError) fail(err.message);
    return false;
  }
  noteMic();
  set({ wakeArmed: true });
  resumeWake();
  return true;
}

// ── What components call ────────────────────────────────────────────────────

/** The microphone button: start listening, or stop whatever is going on. */
export async function ask(): Promise<void> {
  if (state.phase !== "idle") {
    stop();
    return;
  }
  if (!mic || !player) return;
  pauseWake();
  // The last answer's panel must not close (and let go of the microphone) under this tap.
  clearTimeout(lingerTimer);
  try {
    // Both need the tap that got us here.
    await player.unlock();
    await mic.open();
  } catch (err) {
    fail(err instanceof MicError ? err.message : "I couldn't open the microphone.");
    noteMic(err);
    return;
  }
  noteMic();
  await listenAndAsk();
}

/** Ask in writing (a phone in a quiet room, or a browser with no microphone). */
export async function say(text: string): Promise<void> {
  const words = text.trim();
  if (!words || !player) return;
  if (turn) stop();
  pauseWake();
  await player.unlock();
  set({ heard: words });
  await runTurn({ text: words, quiet: false });
}

// ── Teaching a voice (Settings) ─────────────────────────────────────────────

export type SampleOutcome =
  /** The home server learned it. */
  | { kind: "learned" }
  /** Nobody spoke before the wait ran out, or it was stopped: nothing was sent. */
  | { kind: "nothing" }
  /** A sentence to show ("Read it again, a little louder"). */
  | { kind: "error"; message: string };

/** How long one sample waits for speech, and the pause that ends it. */
const SAMPLE = {
  sentence: { noSpeechMs: 10_000, silenceMs: 900, maxMs: 15_000 },
  wake: { noSpeechMs: 8000, silenceMs: 500, maxMs: 4000 },
} as const;

/** Wait for a turn's last event: done, or an error with its sentence. */
async function outcomeOf(id: string, signal: AbortSignal): Promise<SampleOutcome> {
  let end: SampleOutcome = { kind: "error", message: "The home server didn't answer. Try again." };
  await readStream(id, signal, (event) => {
    if (event.type === "done") end = { kind: "learned" };
    else if (event.type === "error") end = { kind: "error", message: event.message };
  });
  return end;
}

/**
 * Record one voice sample for `member` (a sentence read aloud, or the name said
 * once), send it to the home server and wait for its answer. The name-listener
 * is paused meanwhile, so the sample isn't also taken for a question. Call the
 * first one from a tap (the browser may ask for the microphone).
 */
export async function recordVoiceSample(input: {
  member: string;
  purpose: "sentence" | "wake";
  signal: AbortSignal;
  onLevel?: (value: number) => void;
}): Promise<SampleOutcome> {
  if (!mic) return { kind: "error", message: "This browser can't record." };
  if (turn) stop();
  sampling = true;
  pauseWake();
  try {
    try {
      await mic.open();
    } catch (err) {
      noteMic(err);
      return { kind: "error", message: err instanceof MicError ? err.message : "I couldn't open the microphone." };
    }
    const result = await mic.listen({ ...SAMPLE[input.purpose], onLevel: input.onLevel, signal: input.signal });
    input.onLevel?.(0);
    if (result.kind !== "speech" || input.signal.aborted) return { kind: "nothing" };
    const query = new URLSearchParams({ member: input.member, purpose: input.purpose });
    const res = await fetch(`/api/ember/voices/samples?${query}`, {
      method: "POST",
      headers: { "content-type": "audio/wav" },
      body: result.wav,
      signal: input.signal,
    });
    const body = (await res.json().catch(() => null)) as { id?: string; error?: string } | null;
    if (!res.ok || !body?.id) return { kind: "error", message: body?.error ?? "That didn't reach the home server." };
    return await outcomeOf(body.id, input.signal);
  } catch (err) {
    if (input.signal.aborted) return { kind: "nothing" };
    console.error("[ember] voice sample failed:", err);
    return { kind: "error", message: "I lost the connection. Try that again." };
  } finally {
    sampling = false;
    if (!wakeWanted) mic.close();
    resumeWake();
  }
}

/** Forget a person's voice on the home server. Resolves with what happened. */
export async function forgetVoice(member: string): Promise<SampleOutcome> {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 30_000);
  try {
    const res = await fetch(`/api/ember/voices/${encodeURIComponent(member)}`, { method: "DELETE", signal: abort.signal });
    const body = (await res.json().catch(() => null)) as { id?: string; error?: string } | null;
    if (!res.ok || !body?.id) return { kind: "error", message: body?.error ?? "That didn't reach the home server." };
    return await outcomeOf(body.id, abort.signal);
  } catch {
    return { kind: "error", message: "The home server didn't answer. Try again." };
  } finally {
    clearTimeout(timer);
  }
}

/** Stop: the microphone, the thinking, the talking. */
export function stop(): void {
  const current = turn;
  turn = null;
  current?.abort.abort();
  if (current?.id) void fetch(`/api/ember/turns/${current.id}`, { method: "DELETE", keepalive: true }).catch(() => {});
  player?.stop();
  if (typeof speechSynthesis !== "undefined") speechSynthesis.cancel();
  clearTimeout(lingerTimer);
  level(0);
  set({ phase: "idle", open: false, heard: "", reply: "", label: null, error: null });
  if (!wakeWanted) mic?.close();
  resumeWake();
}

/**
 * Show the panel with nothing going on (for typing, or to say why it can't listen).
 * A wall has no way to type into it, so there it only says why and then closes
 * by itself (2026-12-13): left open it kept the wall from going back to Today,
 * and nobody was there to close it.
 */
export function openPanel(): void {
  clearTimeout(lingerTimer);
  set({ open: true, relayed: false, error: null });
  if (context.device === "wall") scheduleClose();
}

/** Close the panel without stopping anything that isn't there. */
export function dismiss(): void {
  if (state.phase === "idle") {
    clearTimeout(lingerTimer);
    set({ open: false, heard: "", reply: "", label: null, error: null });
    if (!wakeWanted) mic?.close();
  } else {
    stop();
  }
}

// ── Status ──────────────────────────────────────────────────────────────────

let statusUsers = 0;
let statusTimer: ReturnType<typeof setInterval> | undefined;

async function checkStatus(): Promise<void> {
  try {
    const res = await fetch("/api/ember/status", { cache: "no-store" });
    if (!res.ok) throw new Error(String(res.status));
    const status = (await res.json()) as EmberStatus;
    const was = state.status;
    if (!was || was.configured !== status.configured || was.online !== status.online) set({ status });
    if (status.online) resumeWake();
  } catch {
    if (state.status?.online) set({ status: { ...state.status, online: false } });
  }
}

/** Keep the status current while something on the page cares. Returns the undo. */
export function watchStatus(): () => void {
  if (statusUsers++ === 0) {
    if (!state.canListen && Microphone.supported()) set({ canListen: true });
    void checkStatus();
    statusTimer = setInterval(() => {
      if (document.visibilityState === "visible") void checkStatus();
    }, STATUS_EVERY_MS);
  }
  return () => {
    if (--statusUsers === 0) clearInterval(statusTimer);
  };
}
