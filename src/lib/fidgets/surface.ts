import { createDesk } from "@/lib/fidgets/desk";
import { createFeedback } from "@/lib/fidgets/feedback";
import { deskColors, parseColor } from "@/lib/fidgets/palettes";
import type { Finger } from "@/lib/fidgets/types";
import { BG, type Rgb } from "@/lib/fidgets/util";

// The canvas host for the fidget toys: it owns the animation loop and the
// fingers, and hands the desk engine plain data. Ported from the effect in
// Drift's play surface (drift/frontend/app/_components/play-surface.tsx) and
// kept free of React, so <FidgetSurface> is a thin wrapper round it and the
// same code can be driven directly in a browser test.
//
// What is different from Drift, where the canvas is the whole screen:
// - The loop only runs while the canvas is on screen, the page is showing and
//   the host hasn't paused it. A tile scrolled away, a hidden tab or a tile
//   under the big view costs nothing. A stopped surface keeps its last picture
//   and is redrawn whenever it is resized or its options change.
// - Once the toys have been left alone long enough to coast down, they are
//   drawn 20 times a second instead of on every frame: the idle sway is slow,
//   and a wall display may show this tile for hours.
// - The canvas never holds more than MAX_PIXELS, whatever the screen.
// - Sound is the host's switch (`sound`), and nothing audible is created until
//   a finger lands with it on (see feedback.ts). Device tilt is left out: none
//   of the fidgets use it.
// - `destroy()` gives back everything it took, so mounting, unmounting and
//   mounting again (React's StrictMode does exactly that) leaves one surface.

export interface SurfaceOptions {
  /** How many fidgets are out: two or three in a tile, six in the big view. */
  count: number;
  /** The toys' colour as CSS writes it (`#7cb342`, `rgb(...)`). Unreadable means Drift's green. */
  color: string;
  /** Sound and touch buzz. Off makes, and keeps, nothing audible. */
  sound: boolean;
  /** Hold everything still: the loop stops and every finger lets go. */
  paused?: boolean;
  /** The tray's colour. Dark by default; the toys are drawn for a dark ground. */
  background?: string;
}

export interface FidgetSurfaceHandle {
  /** Apply new options. Cheap to call with the same ones. */
  update(options: SurfaceOptions): void;
  /** Put a different handful of fidgets out. */
  deal(): void;
  /** Stop, and give back every listener, observer, timer and audio node. */
  destroy(): void;
}

/** The tray's colour when the host doesn't choose one, as CSS writes it (for the box behind the canvas). */
export const TRAY_COLOR = `rgb(${BG[0]}, ${BG[1]}, ${BG[2]})`;

/** Sharper than this costs frames on big tablets without looking any better. */
const MAX_PIXEL_RATIO = 2;
/** The most device pixels the canvas may hold (about a 2560x1600 screen), so a huge sharp display can't make every frame a slow one. */
const MAX_PIXELS = 4_100_000;
/** Longest step the engine is ever asked to simulate, so a stalled tab resumes smoothly. */
const MAX_STEP = 1 / 30;
/** Seconds after the last touch by which a flicked wheel has coasted down to its idle turn. */
const SETTLE_SECONDS = 30;
/** How often the settled desk is drawn (seconds between frames; a shade under 1/20 so it lands on a screen refresh). */
const IDLE_STEP = 0.045;

/**
 * Start the fidgets on `canvas`. Returns null when the browser won't give a
 * 2D context. `seed` fixes the order later handfuls are dealt in (for tests);
 * left out, every surface deals differently.
 */
export function mountFidgetSurface(
  canvas: HTMLCanvasElement,
  initial: SurfaceOptions,
  seed: number = Math.floor(Math.random() * 0xffffffff),
): FidgetSurfaceHandle | null {
  const ctx = canvas.getContext("2d", { alpha: false });
  if (!ctx) return null;

  const host = createFeedback();
  const engine = createDesk(ctx, host.feedback, seed);
  const fingers = new Map<number, Finger>();
  const started = performance.now();
  const seconds = () => (performance.now() - started) / 1000;
  const reducedMotion = typeof window.matchMedia === "function" ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;

  let options = initial;
  let destroyed = false;
  let running = false;
  let raf = 0;
  let last = 0;
  let lastTouchAt = 0;
  // Until the observer has looked, assume the canvas can't be seen.
  let onScreen = typeof IntersectionObserver !== "function";

  /** Any colour CSS can write, as the canvas reads it. Null when it isn't a colour at all. */
  const readColor = (text: string | undefined): Rgb | null => {
    if (!text) return null;
    const direct = parseColor(text);
    if (direct) return direct;
    // Not a hex or an rgb(): a name or hsl(), say. The canvas knows those; an
    // unknown value leaves the marker colour where it was.
    const marker = "#010203";
    ctx.fillStyle = marker;
    ctx.fillStyle = text;
    const read = String(ctx.fillStyle);
    return read === marker ? null : parseColor(read);
  };

  /** Hand the current options to the engine and to the sound. */
  const apply = () => {
    engine.setOptions({
      count: options.count,
      ...deskColors(readColor(options.color)),
      background: readColor(options.background) ?? BG,
      lowMotion: reducedMotion?.matches ?? false,
    });
    // One switch for both: the buzz is part of how a click feels, and it only exists on phones.
    host.configure({ sound: options.sound, vibration: options.sound });
  };

  /** Paint the desk as it stands, without moving anything on. Never throws: its callers include React effects. */
  const draw = () => {
    try {
      engine.frame(0, seconds(), [...fingers.values()]);
    } catch (err) {
      console.error("[fidgets] draw failed:", err);
    }
  };

  /** Match the canvas to its box (in device pixels, within the limits above) and repaint. */
  const fit = () => {
    const width = Math.max(1, canvas.clientWidth);
    const height = Math.max(1, canvas.clientHeight);
    const ratio = Math.min(MAX_PIXEL_RATIO, window.devicePixelRatio || 1, Math.sqrt(MAX_PIXELS / (width * height)));
    const pixelsWide = Math.max(1, Math.round(width * ratio));
    const pixelsHigh = Math.max(1, Math.round(height * ratio));
    // Setting a canvas's size wipes it, so only when it really changed.
    if (canvas.width !== pixelsWide || canvas.height !== pixelsHigh) {
      canvas.width = pixelsWide;
      canvas.height = pixelsHigh;
    }
    ctx.setTransform(pixelsWide / width, 0, 0, pixelsHigh / height, 0, 0);
    engine.resize(width, height);
    draw();
    sync();
  };

  const position = (event: PointerEvent) => {
    const box = canvas.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };

  const down = (event: PointerEvent) => {
    if (!running) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    try {
      canvas.setPointerCapture?.(event.pointerId);
    } catch {
      /* the pointer is already gone: the touch still counts */
    }
    const { x, y } = position(event);
    const now = seconds();
    const finger: Finger = { id: event.pointerId, x, y, vx: 0, vy: 0, startX: x, startY: y, downAt: now, moved: false };
    fingers.set(finger.id, finger);
    lastTouchAt = now;
    // Sound may only start from inside a touch, so get it ready before the engine reacts.
    host.wake();
    engine.touchStart?.(finger, now);
  };

  const move = (event: PointerEvent) => {
    const finger = fingers.get(event.pointerId);
    if (!finger) return;
    const { x, y } = position(event);
    const dx = x - finger.x;
    const dy = y - finger.y;
    // Smooth the velocity over a few events so one jittery sample doesn't fling things.
    finger.vx += (dx * 60 - finger.vx) * 0.4;
    finger.vy += (dy * 60 - finger.vy) * 0.4;
    finger.x = x;
    finger.y = y;
    if (!finger.moved && Math.hypot(x - finger.startX, y - finger.startY) > 10) finger.moved = true;
  };

  // Lifting, sliding off-screen, a system gesture, losing capture: all end the touch the same way.
  const end = (event: PointerEvent) => {
    const finger = fingers.get(event.pointerId);
    if (!finger) return;
    fingers.delete(event.pointerId);
    const now = seconds();
    lastTouchAt = now;
    // Some browsers only count the lift, not the press, as permission to start sound.
    host.wake();
    engine.touchEnd?.(finger, now);
  };

  const releaseAll = () => {
    const now = seconds();
    for (const finger of [...fingers.values()]) {
      fingers.delete(finger.id);
      engine.touchEnd?.(finger, now);
    }
  };

  /** Move everything on by the time since the last frame, and draw it. */
  const step = (now: number) => {
    const dt = Math.min(MAX_STEP, Math.max(0, now - last));
    last = now;
    const settle = Math.exp(-10 * dt);
    for (const finger of fingers.values()) {
      finger.vx *= settle;
      finger.vy *= settle;
    }
    engine.frame(dt, now, [...fingers.values()]);
  };

  const loop = () => {
    const now = seconds();
    // Left alone long enough to have coasted down, the desk is only swaying: draw it less often.
    const settled = fingers.size === 0 && now - lastTouchAt > SETTLE_SECONDS;
    try {
      if (!settled || now - last >= IDLE_STEP) step(now);
    } catch (err) {
      // A frame that fails stops the loop rather than failing sixty times a
      // second. The next resize, option change or return to the screen starts
      // it again (see `sync`).
      console.error("[fidgets] frame failed:", err);
      running = false;
      return;
    }
    raf = requestAnimationFrame(loop);
  };

  /** Run the loop exactly when there is someone to see it. */
  const sync = () => {
    const wanted = !destroyed && onScreen && !options.paused && !document.hidden;
    if (wanted === running) return;
    running = wanted;
    if (running) {
      last = seconds();
      lastTouchAt = last;
      raf = requestAnimationFrame(loop);
      return;
    }
    cancelAnimationFrame(raf);
    // Quiet first, so a fidget let go of here doesn't answer with a sound.
    host.silence();
    releaseAll();
  };

  const onMotionPreference = () => {
    apply();
    draw();
  };

  apply();
  fit();
  const resizes = new ResizeObserver(fit);
  resizes.observe(canvas);
  const sightings =
    typeof IntersectionObserver === "function"
      ? new IntersectionObserver((entries) => {
          onScreen = entries[entries.length - 1]?.isIntersecting ?? false;
          sync();
        })
      : null;
  sightings?.observe(canvas);

  canvas.addEventListener("pointerdown", down);
  canvas.addEventListener("pointermove", move);
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("lostpointercapture", end);
  window.addEventListener("blur", releaseAll);
  // A hidden page stops the loop, which lets go of every finger.
  document.addEventListener("visibilitychange", sync);
  reducedMotion?.addEventListener?.("change", onMotionPreference);
  sync();

  return {
    update(next) {
      if (destroyed) return;
      options = next;
      apply();
      sync();
      draw();
    },

    deal() {
      if (destroyed) return;
      engine.action?.("deal");
      lastTouchAt = seconds();
      draw();
    },

    destroy() {
      if (destroyed) return;
      destroyed = true;
      running = false;
      cancelAnimationFrame(raf);
      resizes.disconnect();
      sightings?.disconnect();
      canvas.removeEventListener("pointerdown", down);
      canvas.removeEventListener("pointermove", move);
      canvas.removeEventListener("pointerup", end);
      canvas.removeEventListener("pointercancel", end);
      canvas.removeEventListener("lostpointercapture", end);
      window.removeEventListener("blur", releaseAll);
      document.removeEventListener("visibilitychange", sync);
      reducedMotion?.removeEventListener?.("change", onMotionPreference);
      fingers.clear();
      host.dispose();
    },
  };
}
