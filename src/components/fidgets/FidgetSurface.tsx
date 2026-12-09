"use client";

import { useEffect, useLayoutEffect, useRef } from "react";
import {
  mountFidgetSurface,
  TRAY_COLOR,
  type FidgetSurfaceHandle,
  type SurfaceOptions,
} from "@/lib/fidgets/surface";

// The tray the fidget toys sit on: a box with a canvas filling it. The toys
// themselves (the physics, the drawing, the fingers, the animation loop, the
// sound) live in src/lib/fidgets; this component only starts them on its
// canvas, passes its props along, and stops them when it goes away.
//
// Give the box a size with `className` (a height, or flex-1 in a column). The
// canvas is positioned inside it rather than sized by it, so the canvas can
// never push its own container bigger. `touch-action: none` is on the canvas
// alone: dragging a toy doesn't scroll the page, and everything round the tray
// scrolls as usual.
//
// The loop only runs while the canvas is on screen and the page is showing.
// Sound is off unless `sound` is true, and even then nothing audible exists
// until a finger lands on the toys.

export function FidgetSurface({
  count,
  color,
  sound,
  dealKey,
  paused = false,
  background,
  className = "",
}: {
  /** How many toys are out: two or three in a tile, six in the big view. */
  count: number;
  /** The toys' color as CSS writes it, e.g. "#7cb342". */
  color: string;
  /** Sound and touch buzz. */
  sound: boolean;
  /** Change it (count up) to put a different handful of toys out. */
  dealKey: number;
  /** Hold everything still, e.g. while something covers the tray. */
  paused?: boolean;
  /** The tray's color. Dark by default: the toys are drawn for a dark ground. */
  background?: string;
  /** Sizes the tray. Don't position it (absolute, fixed): the box is `relative` for its canvas. */
  className?: string;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const surfaceRef = useRef<FidgetSurfaceHandle | null>(null);
  const dealtRef = useRef(dealKey);

  // The props as of the latest render, for the surface to start from. It is
  // started once per mount, not once per change.
  const optionsRef = useRef<SurfaceOptions>({ count, color, sound, paused, background });
  useLayoutEffect(() => {
    optionsRef.current = { count, color, sound, paused, background };
  });

  // Start the toys on the canvas, and give everything back on the way out.
  // StrictMode runs this twice in development: destroy() leaves nothing behind,
  // so the second start is a clean one.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const surface = mountFidgetSurface(canvas, optionsRef.current);
    surfaceRef.current = surface;
    return () => {
      surfaceRef.current = null;
      surface?.destroy();
    };
  }, []);

  useEffect(() => {
    surfaceRef.current?.update({ count, color, sound, paused, background });
  }, [count, color, sound, paused, background]);

  // Deal only when the key actually changes, never on the first run (or on
  // StrictMode's second one).
  useEffect(() => {
    if (dealtRef.current === dealKey) return;
    dealtRef.current = dealKey;
    surfaceRef.current?.deal();
  }, [dealKey]);

  return (
    <div
      className={`relative overflow-hidden ${className}`}
      style={{ backgroundColor: background ?? TRAY_COLOR }}
    >
      <canvas
        ref={canvasRef}
        role="img"
        aria-label="Fidget toys"
        // A long press is a gesture here, not a request for the browser's menu.
        onContextMenu={(event) => event.preventDefault()}
        className="absolute inset-0 size-full touch-none select-none"
      />
    </div>
  );
}
