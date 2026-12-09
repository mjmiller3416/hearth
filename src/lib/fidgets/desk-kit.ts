import type { Finger } from "@/lib/fidgets/types";
import { rgba, TAU, type Rgb } from "@/lib/fidgets/util";

// What the ten fidgets are built from: the space each one is given, the feel
// they share, and the materials they are drawn in. Ported from Drift
// (drift/frontend/lib/drift/engines/desk-kit.ts); `Feel.ground` is new here,
// because in Hearth the tray's colour is the host's choice.

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** What every fidget on the desk shares. Set by the engine from its options. */
export interface Feel {
  /** How quickly sliding and swinging things lose their motion (per second). */
  resistance: number;
  /** How long a wheel keeps turning after a flick (seconds to lose most of its spin). */
  spinSeconds: number;
  /** How much of a flick's speed carries over on release. */
  response: number;
  /** Size of the idle motion (0 in lower motion keeps it barely alive). */
  idle: number;
  color: Rgb;
  accent: Rgb;
  /** The tray's colour, for parts that sink into it (a pressed bump). */
  ground: Rgb;
}

/** One fidget. It claims a finger on touchStart and keeps it until the finger lifts. */
export interface Widget {
  layout(rect: Rect): void;
  /** True when the finger landed on this widget and it has taken hold of it. */
  touchStart(finger: Finger): boolean;
  touchEnd(): void;
  update(dt: number, now: number, finger: Finger | null, desk: Feel): void;
  draw(ctx: CanvasRenderingContext2D, desk: Feel): void;
}

export const METAL: Rgb = [70, 76, 92];
/** The pale plastic of knobs and switch caps. */
export const CAP: Rgb = [214, 219, 230];

/**
 * Seconds a fidget may keep sounding after it's let go. A flicked wheel can
 * coast for much longer, but its clicks fade out over this time so stopping
 * play soon means quiet.
 */
export const ECHO_SECONDS = 4;

/** A shiny ball lit from the upper left. */
export function ball(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, color: Rgb): void {
  const shade = ctx.createRadialGradient(x - r * 0.3, y - r * 0.35, r * 0.1, x, y, r);
  shade.addColorStop(0, "rgba(255,255,255,0.8)");
  shade.addColorStop(0.3, rgba(color, 1));
  shade.addColorStop(1, rgba(METAL, 1));
  ctx.fillStyle = shade;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, TAU);
  ctx.fill();
}
