// Ember's ears and voice in the browser: recording what someone says, and
// playing the speech that comes back. CLIENT-ONLY (Web Audio).
//
// Recording finds the end of what was said by loudness alone: it measures the
// room for a moment, waits for sound clearly above that, and stops after a
// short silence. That is enough for someone talking to a screen; the bridge
// does the real work of understanding.

import { currentDeviceClass } from "@/lib/prefs";
import { onScreenVolume, screenGain } from "@/lib/volume/client";

/** What the bridge's speech-to-text wants. */
const TARGET_RATE = 16_000;
/** One measuring frame, in seconds. */
const FRAME_S = 0.02;
/** Sound before speech was noticed that is kept, so the first word isn't clipped. */
const PREROLL_S = 0.35;

export interface ListenOptions {
  /** Give up when nobody speaks for this long. Infinity = wait as long as it takes. */
  noSpeechMs: number;
  /** Silence after speech that ends the recording. */
  silenceMs: number;
  /** The longest recording. */
  maxMs: number;
  /** Loudness 0..1 a few times a second, for the listening animation. */
  onLevel?: (level: number) => void;
  /** Speech has started. */
  onSpeech?: () => void;
  signal: AbortSignal;
}

export type ListenResult =
  | { kind: "speech"; wav: Blob }
  /** Nobody said anything in time. */
  | { kind: "silence" }
  | { kind: "aborted" };

/** Why the microphone couldn't be used, in words for the screen. */
export class MicError extends Error {
  /** True when the browser refused permission (a setting), as opposed to having no microphone. */
  readonly blocked: boolean;

  constructor(message: string, blocked = false) {
    super(message);
    this.name = "MicError";
    this.blocked = blocked;
  }
}

// A worklet that passes the microphone's samples to the page, written inline
// so there is no extra file to serve.
const WORKLET = `
class Tap extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch && ch.length) this.port.postMessage(ch.slice(0));
    return true;
  }
}
registerProcessor("hearth-ember-tap", Tap);
`;

/** Straight-line resample to 16 kHz (speech only needs that much). */
function resample(input: Float32Array, fromRate: number): Float32Array {
  if (fromRate === TARGET_RATE) return input;
  const ratio = fromRate / TARGET_RATE;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(i0 + 1, input.length - 1);
    out[i] = input[i0] + (input[i1] - input[i0]) * (pos - i0);
  }
  return out;
}

/** 16-bit mono WAV at 16 kHz. */
function encodeWav(samples: Float32Array): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i++) view.setUint8(offset + i, s.charCodeAt(i));
  };
  text(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, TARGET_RATE, true);
  view.setUint32(28, TARGET_RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

/**
 * The microphone, opened once and kept while Ember is in use on this page (a
 * browser asks permission the first time, and re-opening it for every
 * sentence is slow and clips the first word).
 */
export class Microphone {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private onChunk: ((chunk: Float32Array) => void) | null = null;
  /** An open() in progress, shared by everyone who asks meanwhile. */
  private opening: Promise<void> | null = null;
  /** Goes up on every close(), so an open() that was overtaken can tell. */
  private generation = 0;
  /** Ends the recording in progress, if any. */
  private endListen: (() => void) | null = null;

  /**
   * Whether to ask the browser for echo cancellation. Not on the wall: on
   * Android, an open microphone with echo cancellation puts the tablet in
   * "call" audio mode (MODE_IN_COMMUNICATION), which sends ALL of its sound,
   * music and Ember's voice included, to the built-in speaker instead of the
   * Bluetooth speaker the wall plays through (checked on the wall 2026-12-09;
   * noise suppression and gain control don't do this). The wall listens all
   * the time, so it would never leave call mode. The price: the wall hears
   * its own music, so its name is harder to catch over loud music. Ember's
   * own voice doesn't matter: the wake loop is paused during a turn.
   */
  static wantsEchoCancellation(): boolean {
    return currentDeviceClass() !== "wall";
  }

  /** True when this browser can record at all (needs HTTPS or localhost). */
  static supported(): boolean {
    return typeof navigator !== "undefined" && Boolean(navigator.mediaDevices?.getUserMedia) && typeof AudioWorkletNode !== "undefined";
  }

  /**
   * Open the microphone (asks permission the first time). Call from a tap.
   * Two callers at once share one opening: a second stream would feed the same
   * recorder and the two would come out interleaved.
   */
  open(): Promise<void> {
    if (!this.opening) {
      this.opening = this.openOnce().finally(() => {
        this.opening = null;
      });
    }
    return this.opening;
  }

  private async openOnce(): Promise<void> {
    if (this.ctx && this.stream?.active) {
      if (this.ctx.state === "suspended") await this.ctx.resume().catch(() => {});
      return;
    }
    if (!Microphone.supported()) throw new MicError("This browser can't use a microphone here.");
    // What is left of an earlier opening whose stream has ended (the device took
    // the microphone back) is closed before it is replaced (2026-12-13): it used
    // to be overwritten, and a browser only allows a handful of audio contexts.
    // Not close(): that would also end a recording someone is waiting on.
    if (this.ctx || this.stream) {
      this.node?.disconnect();
      this.stream?.getTracks().forEach((t) => t.stop());
      void this.ctx?.close().catch(() => {});
      this.stream = null;
      this.ctx = null;
      this.node = null;
    }
    const generation = this.generation;
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: Microphone.wantsEchoCancellation(),
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (err) {
      const name = (err as DOMException)?.name;
      const refused = name === "NotAllowedError" || name === "SecurityError";
      throw new MicError(
        refused
          ? "I need the microphone. Allow it for Hearth in this browser's settings."
          : "I couldn't find a microphone on this screen.",
        refused,
      );
    }
    let made: AudioContext | null = null;
    /** Switch off what this opening has made so far. */
    const drop = () => {
      stream.getTracks().forEach((t) => t.stop());
      void made?.close().catch(() => {});
    };
    /** Someone closed the microphone while it was opening: don't leave it on. */
    const overtaken = () => {
      if (generation === this.generation) return false;
      drop();
      return true;
    };
    try {
      const ctx = new AudioContext();
      made = ctx;
      if (overtaken()) return;
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
      try {
        await ctx.audioWorklet.addModule(url);
      } finally {
        URL.revokeObjectURL(url);
      }
      if (overtaken()) return;
      const node = new AudioWorkletNode(ctx, "hearth-ember-tap", { numberOfInputs: 1, numberOfOutputs: 0 });
      node.port.onmessage = (e: MessageEvent<Float32Array>) => this.onChunk?.(e.data);
      ctx.createMediaStreamSource(stream).connect(node);
      this.stream = stream;
      this.ctx = ctx;
      this.node = node;
    } catch (err) {
      // A step after the microphone was already on failed (no audio context to
      // be had, the worklet wouldn't load): it is switched off again. Before
      // 2026-12-13 it stayed on, with nothing left that could close it.
      drop();
      throw err;
    }
  }

  /** Let go of the microphone (the browser's "recording" mark goes out). */
  close(): void {
    this.generation++;
    this.endListen?.();
    this.onChunk = null;
    this.node?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    void this.ctx?.close().catch(() => {});
    this.stream = null;
    this.ctx = null;
    this.node = null;
  }

  get isOpen(): boolean {
    return Boolean(this.ctx && this.stream?.active);
  }

  /**
   * Record one thing someone says: waits for speech, keeps going until they
   * pause, and answers with the recording. `open()` must have succeeded.
   */
  listen(options: ListenOptions): Promise<ListenResult> {
    const ctx = this.ctx;
    if (!ctx) return Promise.resolve({ kind: "aborted" });
    // One recording at a time: a new one ends the one before it.
    this.endListen?.();
    const rate = ctx.sampleRate;
    const frameLen = Math.round(rate * FRAME_S);
    const prerollFrames = Math.ceil(PREROLL_S / FRAME_S);

    return new Promise((resolve) => {
      let pending = new Float32Array(0);
      const preroll: Float32Array[] = [];
      const kept: Float32Array[] = [];
      let noise = 0.004; // the room, as measured so far
      let warm = 0; // frames measured before trusting `noise`
      let loud = 0; // consecutive frames above the bar
      let speaking = false;
      let quietMs = 0;
      let heardMs = 0;
      let waitedMs = 0;
      let levelTick = 0;

      let finished = false;
      const finish = (result: ListenResult) => {
        if (finished) return;
        finished = true;
        this.onChunk = null;
        this.endListen = null;
        options.signal.removeEventListener("abort", onAbort);
        options.onLevel?.(0);
        resolve(result);
      };
      const onAbort = () => finish({ kind: "aborted" });
      if (options.signal.aborted) return finish({ kind: "aborted" });
      options.signal.addEventListener("abort", onAbort, { once: true });
      this.endListen = onAbort;

      const done = () => {
        let length = 0;
        for (const f of kept) length += f.length;
        const all = new Float32Array(length);
        let at = 0;
        for (const f of kept) {
          all.set(f, at);
          at += f.length;
        }
        finish({ kind: "speech", wav: encodeWav(resample(all, rate)) });
      };

      const frame = (f: Float32Array) => {
        let sum = 0;
        for (let i = 0; i < f.length; i++) sum += f[i] * f[i];
        const rms = Math.sqrt(sum / f.length);
        const ms = FRAME_S * 1000;

        // Follow the room's own noise while nobody is talking (slowly up, quickly down).
        if (!speaking) {
          noise = rms < noise ? noise * 0.9 + rms * 0.1 : noise * 0.995 + rms * 0.005;
          warm++;
        }
        const bar = Math.max(0.012, noise * 3.2);
        const above = rms > bar;

        if (++levelTick % 3 === 0) options.onLevel?.(Math.min(1, rms / 0.12));

        if (!speaking) {
          preroll.push(f);
          if (preroll.length > prerollFrames) preroll.shift();
          loud = above && warm > 8 ? loud + 1 : 0;
          waitedMs += ms;
          if (loud >= 4) {
            speaking = true;
            kept.push(...preroll);
            options.onSpeech?.();
          } else if (waitedMs > options.noSpeechMs) {
            finish({ kind: "silence" });
          }
          return;
        }

        kept.push(f);
        heardMs += ms;
        quietMs = above ? 0 : quietMs + ms;
        if (quietMs >= options.silenceMs || heardMs >= options.maxMs) done();
      };

      this.onChunk = (chunk) => {
        const merged = new Float32Array(pending.length + chunk.length);
        merged.set(pending);
        merged.set(chunk, pending.length);
        let at = 0;
        while (merged.length - at >= frameLen && !finished) {
          frame(merged.subarray(at, at + frameLen).slice());
          at += frameLen;
        }
        pending = merged.slice(at);
      };
    });
  }
}

/** How long `unlock` waits for the browser to let sound start. */
const UNLOCK_WAIT_MS = 2000;
/** How far past the end of the queued speech `whenIdle` waits before giving up on it. */
const SPEECH_SLACK_MS = 2500;

/**
 * Plays speech as it arrives: raw 16-bit mono PCM in pieces, scheduled back to
 * back so there is no gap or click between them.
 */
export class SpeechPlayer {
  private ctx: AudioContext | null = null;
  private nextAt = 0;
  private playing = new Set<AudioBufferSourceNode>();
  private carry: number | null = null; // an odd trailing byte waiting for its pair
  private idleWaiters: (() => void)[] = [];
  /** Penelope's voice goes through this, at her level (src/lib/volume). */
  private out: GainNode | null = null;

  /** The context, made on first need, with the voice's level kept in step with Settings. */
  private context(): AudioContext {
    if (!this.ctx) {
      const ctx = new AudioContext();
      const out = ctx.createGain();
      out.gain.value = screenGain("voice");
      out.connect(ctx.destination);
      onScreenVolume(() => out.gain.setTargetAtTime(screenGain("voice"), ctx.currentTime, 0.05));
      this.ctx = ctx;
      this.out = out;
    }
    return this.ctx;
  }

  /**
   * Make sound possible. Browsers only allow this from a tap.
   *
   * Any state but "running" is resumed (2026-12-13), not only "suspended": a
   * context the device interrupted (its sound output changed) was left as it
   * was, and speech queued on it never played. The wait is short because a
   * browser still holding sound back never answers at all.
   */
  async unlock(): Promise<void> {
    const ctx = this.context();
    if (ctx.state === "running") return;
    await Promise.race([ctx.resume().catch(() => {}), new Promise((resolve) => setTimeout(resolve, UNLOCK_WAIT_MS))]);
  }

  /** False when the browser is still holding sound back (no tap yet). */
  get audible(): boolean {
    return this.ctx?.state === "running";
  }

  /**
   * The "heard you" sound: two short rising notes, when a puck heard the name.
   * It comes from this screen's speaker (the room's) because the puck's own is
   * never used. Short and soft on purpose: the puck's microphone hears it too,
   * at the start of the person's command.
   */
  heardYou(): void {
    const ctx = this.ctx;
    if (!ctx || ctx.state !== "running") return;
    const now = ctx.currentTime + 0.02;
    const peak = Math.max(0.0002, 0.22 * screenGain("chime"));
    [659.25, 987.77].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      const t = now + i * 0.085;
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(peak, t + 0.012);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.13);
    });
  }

  /** Queue one piece of speech (base64 PCM at `rate`). */
  enqueue(b64: string, rate: number): void {
    const ctx = this.context();
    // Stopped since the turn began (a change of sound output does it): ask again,
    // once per answer.
    if (ctx.state !== "running" && !this.busy) void ctx.resume().catch(() => {});
    const raw = atob(b64);
    let bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    if (this.carry !== null) {
      const joined = new Uint8Array(bytes.length + 1);
      joined[0] = this.carry;
      joined.set(bytes, 1);
      bytes = joined;
      this.carry = null;
    }
    if (bytes.length % 2 === 1) {
      this.carry = bytes[bytes.length - 1];
      bytes = bytes.subarray(0, bytes.length - 1);
    }
    if (bytes.length === 0) return;

    const samples = bytes.length / 2;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const buffer = ctx.createBuffer(1, samples, rate);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < samples; i++) channel[i] = view.getInt16(i * 2, true) / 0x8000;

    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.out ?? ctx.destination);
    // A little headroom on the first piece, then each starts where the last ends.
    const startAt = Math.max(this.nextAt, ctx.currentTime + 0.06);
    source.start(startAt);
    this.nextAt = startAt + buffer.duration;
    this.playing.add(source);
    source.onended = () => {
      this.playing.delete(source);
      if (this.playing.size === 0) this.settle();
    };
  }

  /** True while something is still to be heard. */
  get busy(): boolean {
    return this.playing.size > 0;
  }

  /**
   * Resolves when everything queued has been heard (or stopped).
   *
   * Never later than the queued speech's own length plus a little (2026-12-13).
   * On a context that isn't running nothing queued ever plays or ends, and the
   * turn waited here for good: "speaking" on screen, the music held down, and
   * a puck kept waiting to hear that the wall had finished. What is still
   * queued then is dropped, so it can't start talking whenever sound comes back.
   */
  whenIdle(): Promise<void> {
    if (!this.busy) return Promise.resolve();
    return new Promise((resolve) => {
      let timer: ReturnType<typeof setTimeout> | undefined;
      const watch = () => {
        const ctx = this.ctx;
        const left = ctx ? Math.max(0, this.nextAt - ctx.currentTime) : 0;
        timer = setTimeout(() => {
          const now = this.ctx;
          // Running, with speech still to come: it was held up and came back. Wait for the rest.
          if (now && now.state === "running" && this.nextAt - now.currentTime > 0.25) watch();
          else this.stop();
        }, left * 1000 + SPEECH_SLACK_MS);
      };
      this.idleWaiters.push(() => {
        clearTimeout(timer);
        resolve();
      });
      watch();
    });
  }

  /** Stop talking now. */
  stop(): void {
    for (const source of this.playing) {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // Already finished.
      }
    }
    this.playing.clear();
    this.nextAt = 0;
    this.carry = null;
    this.settle();
  }

  private settle(): void {
    this.nextAt = 0;
    const waiters = this.idleWaiters;
    this.idleWaiters = [];
    waiters.forEach((w) => w());
  }
}

/** A soft three-note chime for a timer, repeated by the caller. Needs an unlocked context. */
export function chime(ctx: AudioContext): void {
  const now = ctx.currentTime;
  const peak = Math.max(0.0002, 0.28 * screenGain("chime"));
  [880, 1108.73, 1318.51].forEach((freq, i) => {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    const t = now + i * 0.16;
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.exponentialRampToValueAtTime(peak, t + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.55);
    osc.connect(gain).connect(ctx.destination);
    osc.start(t);
    osc.stop(t + 0.6);
  });
}
