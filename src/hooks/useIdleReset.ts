"use client";

import { useEffect, useLayoutEffect, useRef } from "react";

// Return a view to its resting state after a stretch of no interaction.
//
// Every view has the same requirement (spec §6.1 "ambient first"): someone taps
// to a past month, a filter, a detail sheet, then walks away, and the screen
// should quietly reset itself so the next glance is always the useful default.
//
// Interaction is any pointer or key event. A hidden→visible transition also
// counts as "someone's back," and resets the timer without firing.
//
// Some things are in use without being touched: a recipe someone is cooking
// from, the assistant while it is speaking. Those take a HOLD (useIdleHold),
// and while one is active every idle reset waits, up to the hold's own limit,
// so a recipe left open overnight still clears.

const DEFAULT_TIMEOUT_MS = 5 * 60_000; // 5 minutes
const DEFAULT_HOLD_MS = 45 * 60_000; // long enough to cook dinner from

/** Active holds: how long each may put an idle reset off, from the last touch. */
const holds = new Map<symbol, number>();

/**
 * While `active`, idle resets everywhere on this screen wait: the thing on
 * screen is being read, not touched. `maxMs` caps the wait, counted from the
 * last interaction.
 */
export function useIdleHold(active: boolean, maxMs: number = DEFAULT_HOLD_MS) {
  useEffect(() => {
    if (!active) return;
    const id = Symbol("idle-hold");
    holds.set(id, maxMs);
    return () => {
      holds.delete(id);
    };
  }, [active, maxMs]);
}

/**
 * True while something on this screen is being read rather than touched (a
 * recipe, the assistant talking). `own` is how many of the holds are the
 * caller's own, to leave out.
 */
export function idleHeld(own = 0): boolean {
  return holds.size > own;
}

/**
 * How much longer the active holds may put an idle reset off on a screen last
 * used `idleForMs` ago: 0 when nothing holds it, or every hold has run out its
 * limit. The rule `useIdleReset` waits by, for something that goes by the
 * clock rather than by a timer of its own (the screen's off hours). Unlike
 * `idleHeld`, a hold nobody ever lets go of stops counting.
 */
export function idleHoldLeft(idleForMs: number): number {
  return Math.max(0, Math.max(0, ...holds.values()) - idleForMs);
}

export function useIdleReset(
  onIdle: () => void,
  { timeoutMs = DEFAULT_TIMEOUT_MS, enabled = true }: {
    timeoutMs?: number;
    enabled?: boolean;
  } = {},
) {
  // Hold the latest callback without re-subscribing listeners each render.
  const onIdleRef = useRef(onIdle);
  useLayoutEffect(() => {
    onIdleRef.current = onIdle;
  });

  useEffect(() => {
    if (!enabled) return;

    let timer: ReturnType<typeof setTimeout>;
    let lastTouch = Date.now();

    const fire = () => {
      // Something is holding the screen: wait out what is left of its limit.
      const limit = Math.max(0, ...holds.values());
      const idleFor = Date.now() - lastTouch;
      if (limit > idleFor) {
        timer = setTimeout(fire, Math.min(limit - idleFor, timeoutMs));
        return;
      }
      onIdleRef.current();
    };
    const arm = () => {
      lastTouch = Date.now();
      clearTimeout(timer);
      timer = setTimeout(fire, timeoutMs);
    };

    const onVisibility = () => {
      // Don't reset while backgrounded; re-arm when it returns to view.
      if (document.visibilityState === "visible") arm();
    };

    const events: (keyof WindowEventMap)[] = ["pointerdown", "keydown", "wheel"];
    events.forEach((e) => window.addEventListener(e, arm, { passive: true }));
    document.addEventListener("visibilitychange", onVisibility);

    arm(); // start the clock
    return () => {
      clearTimeout(timer);
      events.forEach((e) => window.removeEventListener(e, arm));
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [timeoutMs, enabled]);
}
