// Small maths and drawing helpers for the fidget toys. Ported from Drift
// (drift/frontend/lib/drift/util.ts), keeping only what the Kinetic Desk uses.
// Pure: no DOM beyond the canvas context it is handed, so it runs in a test.

export const TAU = Math.PI * 2;

export type Rgb = readonly [number, number, number];

/** The tray's color unless the host passes another. The toys' metal and caps are drawn for a dark ground. */
export const BG: Rgb = [14, 15, 20];

export const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
export const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
export const rgba = (c: Rgb, alpha: number) => `rgba(${c[0]},${c[1]},${c[2]},${alpha})`;

/** Blend two colours (t 0–1). */
export const mix = (a: Rgb, b: Rgb, t: number): Rgb => [
  Math.round(lerp(a[0], b[0], t)),
  Math.round(lerp(a[1], b[1], t)),
  Math.round(lerp(a[2], b[2], t)),
];

/** Frame-rate independent smoothing factor: how much of the gap to close in `dt` seconds. */
export const ease = (rate: number, dt: number) => 1 - Math.exp(-rate * dt);

/** A small deterministic random generator, so a tray deals the same way for the same seed. */
export function seeded(seed: number): () => number {
  let s = seed >>> 0 || 1;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Fill the whole surface with the tray's colour. */
export function clear(ctx: CanvasRenderingContext2D, width: number, height: number, background: Rgb = BG): void {
  ctx.globalCompositeOperation = "source-over";
  ctx.fillStyle = `rgb(${background[0]},${background[1]},${background[2]})`;
  ctx.fillRect(0, 0, width, height);
}
