"use client";

import { Lightbulb, LightbulbOff } from "lucide-react";
import { useLightsSwitch } from "@/hooks/useHub";

// The whole house's lights, one tap, in the bottom right corner of every page
// on a wide screen (the family asked for it there, 2026-12-13). Lit and amber
// while any light is on: a tap then turns every light off. Dark when all are
// off: a tap turns them all on. Reads what Hearth last knew (no Govee calls),
// so every open screen can show it. Hidden until the lights are connected.

export function LightsSwitch() {
  const { shown, anyOn, busy, toggle } = useLightsSwitch();
  if (!shown) return null;
  return (
    <button
      type="button"
      onClick={() => void toggle()}
      disabled={busy}
      aria-label={anyOn ? "Lights are on. Turn every light off" : "Lights are off. Turn every light on"}
      className={`flex h-[3.75rem] shrink-0 items-center gap-2 rounded-full pl-4 pr-5 text-small font-semibold leading-none transition-[background-color,transform,opacity] active:scale-95 ${
        anyOn ? "bg-[#ffc23d] text-night shadow-[0_0_1.5rem_rgba(255,194,61,0.55)]" : "dock text-fg-soft"
      } ${busy ? "opacity-70" : ""}`}
    >
      {anyOn ? <Lightbulb className="size-6" strokeWidth={2.4} aria-hidden /> : <LightbulbOff className="size-6" strokeWidth={2} aria-hidden />}
      {anyOn ? "All off" : "All on"}
    </button>
  );
}
