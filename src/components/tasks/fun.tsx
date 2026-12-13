"use client";

import type { CSSProperties } from "react";

// The Chores page's playful pieces (Mitchell via Penelope, 2026-12-13: "make it
// vibrant and fun"): a rainbow of candy colors for the chore pictures, short
// cheers when something gets done, a burst of bits around a fresh check, and
// soft bubbles floating behind a card.
//
// Everything here is decoration. None of it counts, ranks or remembers: no
// stars, streaks or scores for the kids (spec §4.3), and nothing that shows how
// much cleaning is left (D4). Colors are literal hex, never custom properties
// inside a gradient (the wall's WebView once dropped those).

/** A candy color and the ink that reads on it. */
export interface FunTone {
  bg: string;
  /** A darker shade of `bg`: the tile's pressed-down edge. */
  edge: string;
  ink: string;
}

/** The rainbow, in an order where neighbours differ. */
export const FUN_TONES: FunTone[] = [
  { bg: "#ffc531", edge: "#d99a00", ink: "#3a2600" }, // sunshine
  { bg: "#ff5d8f", edge: "#d63a6c", ink: "#ffffff" }, // bubblegum
  { bg: "#2fb5ff", edge: "#0b8fd6", ink: "#05263d" }, // sky
  { bg: "#ff8a1f", edge: "#d66500", ink: "#3a1a00" }, // tangerine
  { bg: "#8b5cf6", edge: "#6a3be0", ink: "#ffffff" }, // grape
  { bg: "#22c993", edge: "#0f9e70", ink: "#05302a" }, // mint
  { bg: "#ff6250", edge: "#d63f2e", ink: "#ffffff" }, // coral
  { bg: "#8fd43f", edge: "#67a81c", ink: "#1d3300" }, // lime
];

/** A small stable hash, so a chore keeps its color however the list moves. */
function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

/** The candy color for a name that isn't in a known list, picked from the name. */
export function toneFor(name: string): FunTone {
  return FUN_TONES[hash(name.toLowerCase()) % FUN_TONES.length];
}

/**
 * Candy colors handed out in turn over a list of names, so a list gets an even
 * rainbow (a hash alone gave one kid four orange tiles). The names are sorted
 * first, so a chore keeps its color as the list reorders while it's worked
 * through; `offset` starts each list at a different color. A name not in the
 * list falls back to `toneFor`.
 */
export function toneMap(names: string[], offset = 0): (name: string) => FunTone {
  const sorted = [...new Set(names.map((n) => n.toLowerCase()))].sort();
  const index = new Map(sorted.map((n, i) => [n, i]));
  return (name) => {
    const i = index.get(name.toLowerCase());
    return i === undefined ? toneFor(name) : FUN_TONES[(i + offset) % FUN_TONES.length];
  };
}

const KID_CHEERS = ["Woohoo!", "Nice one!", "You rock!", "Boom!", "Nailed it!", "High five!", "Awesome!", "Yes!"];
const CLEAN_CHEERS = ["Nice!", "Sparkling!", "Spotless!", "Nailed it!", "Look at you go!", "Gleaming!"];

/**
 * A cheer for something just finished. Picked from the thing's id rather than
 * at random, so it doesn't change on every render (and render stays pure).
 */
export function cheerFor(id: string, who: "kid" | "clean" = "kid"): string {
  const list = who === "kid" ? KID_CHEERS : CLEAN_CHEERS;
  return list[hash(id) % list.length];
}

// The burst: bits flying out from the middle of a fresh check. Fixed angles and
// colors, so every render is the same; it plays once.
const BURST_COLORS = ["#ffc531", "#ff5d8f", "#2fb5ff", "#8fd43f", "#8b5cf6", "#ff8a1f", "#ffffff", "#22c993"];
const BURST = Array.from({ length: 10 }, (_, i) => {
  const angle = (i / 10) * Math.PI * 2 + 0.3;
  const reach = i % 2 === 0 ? 2.6 : 2;
  return {
    x: `${(Math.cos(angle) * reach).toFixed(2)}rem`,
    y: `${(Math.sin(angle) * reach).toFixed(2)}rem`,
    color: BURST_COLORS[i % BURST_COLORS.length],
    round: i % 3 !== 0,
  };
});

/**
 * Bits of color flying out once from the center of whatever wraps it (give
 * the wrapper `relative`). `scale` makes it bigger for a big check.
 */
export function Burst({ scale = 1 }: { scale?: number }) {
  return (
    <span className="pointer-events-none absolute left-1/2 top-1/2 z-10 size-0" aria-hidden>
      {BURST.map((b, i) => (
        <span
          key={i}
          className={`burst-bit ${b.round ? "rounded-full" : "rounded-[0.12rem]"}`}
          style={
            {
              "--bx": `calc(${b.x} * ${scale})`,
              "--by": `calc(${b.y} * ${scale})`,
              width: `${0.55 * scale}rem`,
              height: `${0.55 * scale}rem`,
              backgroundColor: b.color,
            } as CSSProperties
          }
        />
      ))}
    </span>
  );
}

/** A word that floats up and fades, over a fresh check. */
export function CheerPop({ text, className = "" }: { text: string; className?: string }) {
  return (
    <span
      className={`cheer-pop pointer-events-none absolute left-1/2 z-20 whitespace-nowrap rounded-full bg-white px-3 py-1 font-display text-small font-bold text-[#141a33] shadow-[0_0.5rem_1rem_-0.4rem_rgba(6,10,40,0.55)] ${className}`}
      role="status"
    >
      {text}
    </span>
  );
}

// Bubbles behind a card: big soft circles and small rings, drifting slowly.
const BUBBLES: Array<{ left: string; top: string; size: string; ring?: boolean; delay: string; opacity: number }> = [
  { left: "-6%", top: "-10%", size: "13rem", delay: "0s", opacity: 0.14 },
  { left: "78%", top: "62%", size: "16rem", delay: "-3s", opacity: 0.12 },
  { left: "58%", top: "-6%", size: "5rem", delay: "-1.5s", opacity: 0.16 },
  { left: "88%", top: "14%", size: "2.2rem", ring: true, delay: "-4s", opacity: 0.4 },
  { left: "6%", top: "78%", size: "3rem", ring: true, delay: "-2s", opacity: 0.35 },
  { left: "40%", top: "88%", size: "1.4rem", delay: "-5s", opacity: 0.3 },
  { left: "70%", top: "40%", size: "1rem", delay: "-2.5s", opacity: 0.32 },
  { left: "24%", top: "4%", size: "1.2rem", ring: true, delay: "-3.5s", opacity: 0.4 },
];

/** Soft floating bubbles behind a card's content (the card needs `relative`). */
export function FunBubbles() {
  return (
    <span className="pointer-events-none absolute inset-0 -z-10 overflow-hidden" aria-hidden>
      {BUBBLES.map((b, i) => (
        <span
          key={i}
          className="fun-bubble absolute rounded-full"
          style={{
            left: b.left,
            top: b.top,
            width: b.size,
            height: b.size,
            opacity: b.opacity,
            animationDelay: b.delay,
            ...(b.ring ? { boxShadow: "inset 0 0 0 0.3rem #ffffff" } : { backgroundColor: "#ffffff" }),
          }}
        />
      ))}
    </span>
  );
}
