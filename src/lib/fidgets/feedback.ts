import type { Feedback, TapKind } from "@/lib/fidgets/types";

// Sound and vibration for the fidget toys, ported from Drift
// (drift/frontend/lib/drift/feedback.ts). Everything is made on the spot with
// Web Audio (no sound files). Sounds only ever answer a touch: nothing plays by
// itself, and it all stops when the page goes to the background.
//
// What is different from Drift:
// - Off until asked. Hearth is a family screen in a living room, so a surface
//   starts silent and makes no AudioContext at all until sound has been turned
//   on AND a finger has landed on the toys (`wake`, called from the touch).
// - One per canvas, not one for the page. `createFeedback()` returns everything
//   a surface needs and `dispose()` gives it all back (the audio device, the
//   timer, the iPhone switch), so a surface that unmounts leaves nothing behind.
// - Only the four one-off sounds the desk makes. Drift's continuous voices (the
//   flute, the sand, the water...) belong to its other playgrounds.
// - The audio rests after a few quiet seconds instead of running for as long
//   as the page is open: a wall display stays up all day.

/** What a canvas host holds: the `feedback` the fidgets call, and the controls around it. */
export interface FeedbackHost {
  feedback: Feedback;
  /** Turn sound and the touch buzz on or off. Turning sound on makes nothing yet (see `wake`); off lets the audio go. */
  configure(next: { sound: boolean; vibration: boolean }): void;
  /**
   * Browsers only allow sound to start from inside a tap. Call this from the
   * touch handlers so the audio is ready when a fidget answers. Does nothing
   * while sound is off.
   */
  wake(): void;
  /** Stop sounding now: the page went to the background, or the toys left the screen. */
  silence(): void;
  /** Give everything back. The host is finished with after this. */
  dispose(): void;
}

/** Master volume, 0–1: Drift's "medium". */
const VOLUME = 0.7;
/** The audio rests once nothing has sounded for this long, and wakes on the next touch. */
const IDLE_MS = 10_000;
/** Shortest gap (ms) between two sounds of the same kind, however fast the fingers go. */
const TAP_GAP: Record<TapKind, number> = { pop: 60, knock: 55, boing: 120, tick: 45 };
/** Buzz lengths in milliseconds: the feel confirmed in Drift on a real Android phone. */
const TAP_BUZZ: Record<TapKind, number> = { pop: 12, knock: 14, boing: 16, tick: 5 };

/** `value`, nudged up or down by at most `amount` (0.05 = 5%), so repeats never come out identical. */
const vary = (value: number, amount: number) => value * (1 + (Math.random() * 2 - 1) * amount);

const isIPhone = () => typeof navigator !== "undefined" && /iPhone/.test(navigator.userAgent);
const supportsVibration = () =>
  typeof navigator !== "undefined" && (typeof navigator.vibrate === "function" || isIPhone());
const supportsSound = () => typeof window !== "undefined" && typeof window.AudioContext === "function";

/** Sound and vibration for one surface of fidgets. Silent, and holding nothing, until configured and woken. */
export function createFeedback(): FeedbackHost {
  let config = { sound: false, vibration: false };
  let audio: AudioContext | null = null;
  let master: GainNode | null = null;
  let switchLabel: HTMLLabelElement | null = null;
  let lastSoundAt = 0;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  let disposed = false;
  const lastTapAt: Partial<Record<TapKind, number>> = {};

  /** Let go of the audio device and everything connected to it. */
  const closeAudio = () => {
    if (idleTimer !== null) clearTimeout(idleTimer);
    idleTimer = null;
    const context = audio;
    audio = null;
    master = null;
    try {
      if (context && context.state !== "closed") void context.close().catch(() => undefined);
    } catch {
      /* already gone */
    }
  };

  /** Note that something just sounded, and rest the audio once nothing has for a while. */
  const restWhenIdle = () => {
    lastSoundAt = Date.now();
    if (idleTimer !== null) return;
    const check = () => {
      idleTimer = null;
      if (!audio || audio.state !== "running") return;
      // Math.abs: if the device clock is ever set backwards, the audio must not stay awake until it catches up.
      const left = IDLE_MS - Math.abs(Date.now() - lastSoundAt);
      if (left > 0) idleTimer = setTimeout(check, left);
      else void audio.suspend().catch(() => undefined);
    };
    idleTimer = setTimeout(check, IDLE_MS);
  };

  /** One tone with a quick rise and a fade, optionally sliding in pitch. The building block of every sound. */
  const ping = (
    frequency: number,
    options: { type?: OscillatorType; peak: number; attack?: number; length: number; slideTo?: number; slideTime?: number },
  ): OscillatorNode | null => {
    if (!audio || !master) return null;
    const now = audio.currentTime;
    const node = audio.createOscillator();
    const gain = audio.createGain();
    node.type = options.type ?? "sine";
    node.frequency.setValueAtTime(frequency, now);
    if (options.slideTo) node.frequency.exponentialRampToValueAtTime(options.slideTo, now + (options.slideTime ?? 0.05));
    gain.gain.setValueAtTime(0, now);
    gain.gain.linearRampToValueAtTime(options.peak, now + (options.attack ?? 0.005));
    gain.gain.exponentialRampToValueAtTime(0.0001, now + options.length);
    node.connect(gain);
    gain.connect(master);
    node.start(now);
    node.stop(now + options.length + 0.02);
    return node;
  };

  /** One short sound, shaped by `kind`. */
  const play = (kind: TapKind, pitch: number, strength: number) => {
    if (!audio || !master) return;
    const loud = 0.4 + 0.6 * strength;

    if (kind === "pop") {
      // A round "bloop": the pitch rises quickly as the bubble lets go.
      const f = vary(240 + pitch * 360, 0.08);
      ping(f, { peak: 0.32 * loud, attack: 0.008, length: 0.16, slideTo: f * 2.2, slideTime: 0.09 });
    } else if (kind === "knock") {
      // A soft wooden knock: a low note that dies away almost at once.
      const f = vary(150 + pitch * 260, 0.05);
      ping(f * 1.5, { type: "triangle", peak: 0.4 * loud, attack: 0.003, length: 0.11, slideTo: f, slideTime: 0.04 });
    } else if (kind === "boing") {
      // A springy wobble: the note sways up and down as it fades.
      const f = 150 + pitch * 220;
      const tone = ping(f, { peak: 0.3 * loud, attack: 0.01, length: 0.55 });
      if (tone) {
        const now = audio.currentTime;
        const wobble = audio.createOscillator();
        const depth = audio.createGain();
        wobble.frequency.value = 9;
        depth.gain.setValueAtTime(f * 0.28, now);
        depth.gain.exponentialRampToValueAtTime(0.5, now + 0.5);
        wobble.connect(depth).connect(tone.frequency);
        wobble.start(now);
        wobble.stop(now + 0.6);
      }
    } else {
      // "tick": a tiny click.
      ping(vary(900 + pitch * 900, 0.06), { type: "triangle", peak: 0.16 * loud, attack: 0.002, length: 0.035 });
    }
  };

  /** A short buzz. Phones that vibrate use that; iPhones get a tap from the system's switch control instead. */
  const buzz = (milliseconds: number) => {
    try {
      if (typeof navigator.vibrate === "function") {
        navigator.vibrate(Math.max(1, Math.round(milliseconds)));
        return;
      }
      if (!isIPhone()) return;
      // Safari has no vibration call, but toggling a native switch gives a light tap.
      if (!switchLabel) {
        switchLabel = document.createElement("label");
        switchLabel.setAttribute("aria-hidden", "true");
        switchLabel.style.display = "none";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.setAttribute("switch", "");
        switchLabel.appendChild(input);
        document.head.appendChild(switchLabel);
      }
      switchLabel.click();
    } catch {
      /* the device refused: feedback is optional, so carry on without it */
    }
  };

  const feedback: Feedback = {
    tap(pitch = 0.5, kind = "knock", strength = 1) {
      if (disposed || (!config.sound && !config.vibration)) return;
      if (typeof document !== "undefined" && document.hidden) return;
      const now = Date.now();
      // Math.abs: if the device clock is ever set backwards, sounds must not stall until it catches up.
      if (Math.abs(now - (lastTapAt[kind] ?? 0)) < TAP_GAP[kind]) return;
      lastTapAt[kind] = now;
      const firm = Math.min(1, Math.max(0, strength));
      if (config.vibration) buzz(Math.round(TAP_BUZZ[kind] * (0.5 + 0.5 * firm)));
      // No audio yet means no finger has landed since sound was turned on: stay silent.
      if (!config.sound || !audio || !master) return;
      try {
        play(kind, Math.min(1, Math.max(0, pitch)), firm);
        restWhenIdle();
      } catch {
        /* audio hiccup: skip this one sound */
      }
    },
  };

  return {
    feedback,

    configure(next) {
      if (disposed) return;
      config = { sound: next.sound && supportsSound(), vibration: next.vibration && supportsVibration() };
      // Off means off: let the audio device go rather than keep it open and muted.
      if (!config.sound) closeAudio();
    },

    wake() {
      if (disposed || !config.sound) return;
      try {
        if (!audio || !master) {
          const context = new AudioContext();
          const gain = context.createGain();
          gain.gain.value = VOLUME;
          gain.connect(context.destination);
          audio = context;
          master = gain;
        }
        if (audio.state !== "running") void audio.resume().catch(() => undefined);
        restWhenIdle();
      } catch {
        /* the device refused audio: carry on without it */
      }
    },

    silence() {
      // Closed, not paused: a paused context would finish a half-played sound
      // when it woke, long after the touch that made it. The next touch makes a new one.
      closeAudio();
    },

    dispose() {
      disposed = true;
      config = { sound: false, vibration: false };
      closeAudio();
      switchLabel?.remove();
      switchLabel = null;
    },
  };
}
