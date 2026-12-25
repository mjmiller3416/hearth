"use client";

import { screenGain } from "@/lib/volume/client";

// Sleigh bells and one line of "Jingle Bells" (1857, public domain), made on
// the spot with Web Audio. Played only from a tap (unwrapping the Christmas Day
// present), which is also what lets a browser make sound at all.

/** One beat, in seconds. */
const BEAT = 0.25;
const E5 = 659.25;
const C5 = 523.25;
const D5 = 587.33;
const F5 = 698.46;
const G5 = 783.99;

/** [frequency, beats]: "Jingle bells, jingle bells, jingle all the way! Oh what fun it is to ride in a one-horse open sleigh." */
const TUNE: [number, number][] = [
  [E5, 1], [E5, 1], [E5, 2],
  [E5, 1], [E5, 1], [E5, 2],
  [E5, 1], [G5, 1], [C5, 1.5], [D5, 0.5], [E5, 4],
  [F5, 1], [F5, 1], [F5, 1.5], [F5, 0.5],
  [F5, 1], [E5, 1], [E5, 1], [E5, 0.5], [E5, 0.5],
  [G5, 1], [G5, 1], [F5, 1], [D5, 1], [C5, 4],
];

let playing = false;

/** Play it once. Does nothing while it is already playing, or where there is no sound. */
export function playJingle(): void {
  if (playing || typeof window === "undefined" || typeof window.AudioContext !== "function") return;
  const level = screenGain("chime");
  if (level <= 0) return;
  let ctx: AudioContext;
  try {
    ctx = new AudioContext();
  } catch {
    return; // no sound here: the present opens quietly
  }
  playing = true;
  void ctx.resume().catch(() => {});
  const out = ctx.createGain();
  out.gain.value = level;
  out.connect(ctx.destination);

  /** One struck bell: a note, and its overtones dying away faster. */
  const bell = (freq: number, at: number, peak: number, ring: number) => {
    for (const [ratio, share] of [[1, 1], [2, 0.4], [3.01, 0.18]]) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq * ratio;
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(peak * share, at + 0.008);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + ring / ratio);
      osc.connect(gain).connect(out);
      osc.start(at);
      osc.stop(at + ring / ratio + 0.02);
    }
  };

  const start = ctx.currentTime + 0.1;
  let beats = 0;
  for (const [freq, length] of TUNE) {
    bell(freq, start + beats * BEAT, 0.16, 0.35 + length * BEAT);
    beats += length;
  }
  // Sleigh bells shaking on every beat: small, high and slightly out of tune.
  for (let i = 0; i < beats; i++) {
    for (const freq of [3520, 4186, 4870]) bell(freq, start + i * BEAT, i % 2 ? 0.008 : 0.018, 0.12);
  }
  setTimeout(() => {
    playing = false;
    void ctx.close().catch(() => {});
  }, (beats * BEAT + 2) * 1000);
}
