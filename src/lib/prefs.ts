"use client";

import { useSyncExternalStore } from "react";

// Per-device preferences, kept in this browser's localStorage: who is looking
// (the lens), the theme choice, what kind of screen this is, the hours the
// screen goes dark ("22:00-06:30"), whether the fidgets make sound and whether a
// shared screen keeps its Bluetooth speaker awake ("off" to stop), and which
// Christmas Day present this screen has opened (lib/season/christmas). They
// are conveniences, not household data, so nothing here reaches the server.
//
// Read through useSyncExternalStore: the server render and the first client
// render both see `null`, then React re-renders with the stored value, so there
// is no hydration mismatch and no setState-in-effect.

export type PrefKey =
  | "lens"
  | "theme"
  | "device"
  | "screenOff"
  | "fidgetSound"
  | "musicSpeaker"
  | "speakerAwake"
  | "faceSwitch"
  | "christmasPresent";

const PREFIX = "hearth.";
const listeners = new Set<() => void>();
const cache = new Map<PrefKey, string | null>();

function read(key: PrefKey): string | null {
  if (cache.has(key)) return cache.get(key) ?? null;
  let value: string | null = null;
  try {
    value = window.localStorage.getItem(PREFIX + key);
  } catch {
    // Private mode or blocked storage: the preference just doesn't persist.
  }
  cache.set(key, value);
  return value;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Another tab of the same browser changed a preference.
  const onStorage = (e: StorageEvent) => {
    if (!e.key || !e.key.startsWith(PREFIX)) return;
    cache.delete(e.key.slice(PREFIX.length) as PrefKey);
    listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** Set (or clear, with null) one preference and tell every reader. */
export function setPref(key: PrefKey, value: string | null): void {
  cache.set(key, value);
  try {
    if (value === null) window.localStorage.removeItem(PREFIX + key);
    else window.localStorage.setItem(PREFIX + key, value);
  } catch {
    // Still applies for this page load.
  }
  listeners.forEach((l) => l());
}

/** The stored preference read now, outside render (an event handler). Null on the server. */
export function getPref(key: PrefKey): string | null {
  return typeof window === "undefined" ? null : read(key);
}

/** The stored preference, or null (also null during SSR and hydration). */
export function usePref(key: PrefKey): string | null {
  return useSyncExternalStore(
    subscribe,
    () => read(key),
    () => null,
  );
}

// ── What kind of screen is this? ────────────────────────────────────────────

export type DeviceClass = "phone" | "personal" | "wall";

function mm(query: string): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(query).matches;
}

/**
 * "wall": a large touch-only screen (no mouse or trackpad), i.e. the shared
 * display. It types with the in-app keyboard, returns to Today when left
 * alone, and dims in the evening. "phone": a narrow screen. "personal":
 * anything with a fine pointer (a laptop or desktop). Settings can force
 * "wall" or "personal" when the guess is wrong.
 */
function detect(): DeviceClass {
  const forced = read("device");
  if (forced === "wall" || forced === "personal") {
    return forced === "personal" && window.innerWidth < 900 ? "phone" : forced;
  }
  if (window.innerWidth < 900) return "phone";
  const touch = mm("(pointer: coarse)") || navigator.maxTouchPoints > 0;
  const fine = mm("(any-pointer: fine)");
  return touch && !fine ? "wall" : "personal";
}

function subscribeDevice(listener: () => void): () => void {
  window.addEventListener("resize", listener);
  const off = subscribe(listener);
  return () => {
    window.removeEventListener("resize", listener);
    off();
  };
}

/** This screen's class, read now (browser only; for code outside React). */
export function currentDeviceClass(): DeviceClass {
  return detect();
}

/** This screen's class. "personal" during SSR and hydration. */
export function useDeviceClass(): DeviceClass {
  return useSyncExternalStore(subscribeDevice, detect, () => "personal");
}

/**
 * True only on a screen that has been TOLD it is the shared one (`hearth.device`
 * stored as "wall": Settings → This screen is → Shared, as the real wall's is),
 * never on one merely guessed to be. For what only the household's one wall
 * may do: speak a puck's answers, switch to whoever the camera sees, keep the
 * Bluetooth speaker awake, take the wall tablet's volume levels. The guess
 * (`useDeviceClass`) is right for layout and the on-screen keyboard, but any
 * large touch-only browser gets it, and until 2026-12-13 such a browser also
 * answered for the puck out of its own speakers. False during SSR and hydration.
 */
export function useChosenWall(): boolean {
  return usePref("device") === "wall";
}

/** The same, read now (browser only; for code outside React). */
export function isChosenWall(): boolean {
  return getPref("device") === "wall";
}

/** True once running in the browser (false during SSR and hydration). */
export function useMounted(): boolean {
  return useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
}
