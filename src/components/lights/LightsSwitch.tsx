"use client";

import { Lightbulb, LightbulbOff } from "lucide-react";
import { useLightsSwitch } from "@/hooks/useHub";

// The whole house's lights, one tap, in the bottom right corner of every page
// on a wide screen (the family asked for it there, 2026-12-13). A round button
// the size of Settings (2026-12-14 handoff: the bar needed the room): an amber
// bulb while any light is on, and a tap then turns every light off; a crossed
// bulb when all are off, and a tap turns them all on. It sends `on` or `off`,
// what its label says, never `toggle` (the label is from the cache). Reads
// what Hearth last knew (no Govee calls), so every open screen can show it.
// Hidden until the lights are connected.

export function LightsSwitch() {
  const { shown, anyOn, busy, toggle } = useLightsSwitch();
  if (!shown) return null;
  return (
    <button
      type="button"
      onClick={() => void toggle()}
      disabled={busy}
      aria-label={anyOn ? "Lights are on. Turn every light off" : "Lights are off. Turn every light on"}
      className={`dock flex size-[3.75rem] shrink-0 items-center justify-center rounded-full transition-[transform,opacity] active:scale-90 ${
        busy ? "opacity-70" : ""
      }`}
    >
      {anyOn ? (
        <Lightbulb className="size-6 text-[#ffc23d]" strokeWidth={2.4} aria-hidden />
      ) : (
        <LightbulbOff className="size-6 text-fg-soft" strokeWidth={2} aria-hidden />
      )}
    </button>
  );
}
