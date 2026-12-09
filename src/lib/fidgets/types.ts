import type { Rgb } from "@/lib/fidgets/util";

// The shapes the fidget toys share. Ported from Drift
// (drift/frontend/lib/drift/types.ts): Drift's other playgrounds, their
// settings sheet and their continuous sounds are left behind, so what remains
// is a finger, the one-off sounds, and the engine the canvas host drives.

/** A finger (or mouse) currently on the surface, in CSS pixels and engine seconds. */
export interface Finger {
  id: number;
  x: number;
  y: number;
  /** Velocity in px/s, smoothed, decaying to zero while the finger rests. */
  vx: number;
  vy: number;
  startX: number;
  startY: number;
  downAt: number;
  /** True once the finger has travelled more than a few pixels from where it landed. */
  moved: boolean;
}

/** One-off sounds: a bubble pop, a knock, a springy wobble, a tiny click. */
export type TapKind = "pop" | "knock" | "boing" | "tick";

/** Sound and vibration. A no-op unless the person has turned sound on. */
export interface Feedback {
  /**
   * A single sound with a matching buzz. `pitch` 0–1 picks the note, so the same
   * spot always sounds the same; `strength` 0–1 scales how loud and firm it is.
   */
  tap(pitch?: number, kind?: TapKind, strength?: number): void;
}

/** What the host tells the desk. Everything else about the toys' feel is fixed (see `createDesk`). */
export interface DeskOptions {
  /** How many fidgets are out at once (1 to all ten). */
  count: number;
  /** The toys' main colour and the second one that sets a few parts apart (see `deskColors`). */
  color: Rgb;
  accent: Rgb;
  /** The tray everything sits on. Keep it dark: the metal and caps are drawn for a dark ground. */
  background: Rgb;
  /** Lower-motion version: the idle sway is barely there. */
  lowMotion: boolean;
}

/**
 * The desk as the canvas host sees it. It draws in CSS pixels (the host handles
 * device pixels), keeps moving gently with no fingers down, and must tolerate
 * any call order: a finger can vanish without touchEnd if the surface is torn down.
 */
export interface Engine {
  resize(width: number, height: number): void;
  setOptions(options: DeskOptions): void;
  /** Advance by `dt` seconds and draw. `now` is seconds since the surface started. */
  frame(dt: number, now: number, fingers: readonly Finger[]): void;
  touchStart?(finger: Finger, now: number): void;
  touchEnd?(finger: Finger, now: number): void;
  /** A named action: "deal" puts a different handful out. */
  action?(name: string): void;
}

/** `seed` picks the order later handfuls are dealt in; the first handful is always the same. */
export type EngineFactory = (ctx: CanvasRenderingContext2D, feedback: Feedback, seed?: number) => Engine;
