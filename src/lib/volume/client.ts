// Each sound's level on this screen. CLIENT-ONLY store, outside React: the
// speech player, the timer chime and the music player read it directly.
// Filled from every timers poll (`volume` in /api/ember/timers, see
// TimersProvider), so a change reaches a screen within one poll.

import { gainFor, type ScreenVolume, type SoundKind } from "./types";

let current: ScreenVolume | null = null;
/** A timer is ringing on this screen (TimerAlarm says so). */
let ringing = false;
const listeners = new Set<() => void>();

/** The latest levels from the server. Listeners hear only real changes. */
export function setScreenVolume(next: ScreenVolume | null | undefined): void {
  const value = next ?? null;
  if (JSON.stringify(value) === JSON.stringify(current)) return;
  current = value;
  for (const listener of listeners) listener();
}

/** A timer started or stopped ringing on this screen: the bridge is turning the tablet up for it. */
export function setTimerRinging(on: boolean): void {
  if (on === ringing) return;
  ringing = on;
  for (const listener of listeners) listener();
}

/** How far this screen turns one kind of sound down (0 to 1); 1 until anything is known. */
export function screenGain(kind: SoundKind): number {
  return gainFor(kind, current, ringing);
}

/** True once the bridge has reported the tablet's levels (the master is the room's knob). */
export function screenVolumeKnown(): boolean {
  return current?.hardware != null && current.master != null;
}

export function onScreenVolume(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
