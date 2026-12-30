"use client";

import { Briefcase, Check, Moon, PartyPopper, Sofa, type LucideIcon } from "lucide-react";
import { onlySwitches, shortName, type LightMode, type LightSetting, type LightView } from "@/lib/govee/types";

// What the Lights page and the sheet that changes the modes share: the whites
// and colors to tap, each mode's look, and the lights grouped into rooms.

export type RGB = [number, number, number];

/** Shades of white, in Kelvin. Each light keeps a white inside its own range. */
export const WHITES: { label: string; kelvin: number }[] = [
  { label: "Warm", kelvin: 2700 },
  { label: "Soft", kelvin: 3500 },
  { label: "Neutral", kelvin: 4500 },
  { label: "Day", kelvin: 6500 },
];

export const COLORS: { label: string; rgb: RGB }[] = [
  { label: "Red", rgb: [255, 0, 0] },
  { label: "Orange", rgb: [255, 110, 0] },
  { label: "Gold", rgb: [255, 190, 0] },
  { label: "Green", rgb: [0, 220, 70] },
  { label: "Teal", rgb: [0, 190, 170] },
  { label: "Blue", rgb: [0, 70, 255] },
  { label: "Purple", rgb: [140, 0, 255] },
  { label: "Pink", rgb: [255, 60, 160] },
];

/** The whites a mode can be set to: the page's, and the cool white Work has always had. */
export const MODE_WHITES: { label: string; kelvin: number }[] = [
  ...WHITES.slice(0, 3),
  { label: "Cool", kelvin: 5000 },
  ...WHITES.slice(3),
];

/** Each mode's icon and the tint of its icon's chip (literal colors: the wall's WebView). */
export const MODE_LOOK: Record<LightMode, { icon: LucideIcon; tint: string }> = {
  work: { icon: Briefcase, tint: "#bcd7ff" },
  relax: { icon: Sofa, tint: "#ffc46b" },
  bedtime: { icon: Moon, tint: "#c3b4ff" },
  party: { icon: PartyPopper, tint: "#ff8ad8" },
};

export const css = ([r, g, b]: RGB) => `rgb(${r} ${g} ${b})`;

/** True when dark text reads better than white on this color. */
export function isLight([r, g, b]: RGB): boolean {
  return 0.299 * r + 0.587 * g + 0.114 * b > 165;
}

/** A bulb's name inside its room: "Master Bedroom 2" → "Light 2", "Bathroom Vanity" stays itself. */
export function bulbLabel(light: LightView): string {
  const short = shortName(light);
  return /^\d+$/.test(short) ? `Light ${short}` : short;
}

/** The rooms, in the order the Govee app lists their first light. */
export function rooms(lights: LightView[]): { room: string; lights: LightView[] }[] {
  const out = new Map<string, LightView[]>();
  for (const l of lights) out.set(l.room, [...(out.get(l.room) ?? []), l]);
  return [...out].map(([room, list]) => ({ room, lights: list }));
}

/** The rows a mode can be set by: each room's bulbs, then each light on a plug by its own name. */
export function placesOf(lights: LightView[]): { key: string; name: string; plug: boolean; lights: LightView[] }[] {
  const bulbs = rooms(lights.filter((l) => !onlySwitches(l)));
  const plugs = lights.filter(onlySwitches);
  return [
    ...bulbs.map((r) => ({ key: `room:${r.room}`, name: r.room, plug: false, lights: r.lights })),
    ...plugs.map((l) => ({ key: `plug:${l.id}`, name: l.name, plug: true, lights: [l] })),
  ];
}

/** "Warm white" or "Orange": the nearest white, or the color's name. */
function shadeName(s: LightSetting): string {
  if (s.rgb) return COLORS.find((c) => c.rgb.join() === s.rgb?.join())?.label ?? "Custom color";
  const k = s.kelvin ?? 2700;
  const near = MODE_WHITES.reduce((a, b) => (Math.abs(b.kelvin - k) < Math.abs(a.kelvin - k) ? b : a));
  return `${near.label} white`;
}

/** A setting in words: "35% · Warm white", "On", "Off", "Stays as it is". `switchOnly`: on and off are all there is. */
export function settingLabel(s: LightSetting, switchOnly: boolean): string {
  if (s.power === "off") return "Off";
  if (s.power === "leave") return "Stays as it is";
  return switchOnly ? "On" : `${s.brightness}% · ${shadeName(s)}`;
}

/** A color to tap. Whites are pills with their name; colors are dots. The chosen one carries a check mark. */
export function Swatch({
  label,
  color,
  active,
  onClick,
  wide = false,
}: {
  label: string;
  color: RGB;
  active: boolean;
  onClick: () => void;
  wide?: boolean;
}) {
  const ink = isLight(color) ? "#141a33" : "#ffffff";
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      title={label}
      onClick={onClick}
      className={`relative flex shrink items-center justify-center rounded-full border-2 text-small font-semibold transition-transform active:scale-90 ${
        wide ? "h-11 min-w-0 flex-1 px-2" : "size-10 wide:size-12"
      } ${active ? "border-fg ring-2 ring-fg ring-offset-2 ring-offset-paper" : "border-line-strong"}`}
      style={{ backgroundColor: css(color), color: ink }}
    >
      {active &&
        (wide ? (
          // A white's pill keeps its name whole: its check sits on the corner.
          <span aria-hidden className="absolute -right-1.5 -top-1.5 flex size-6 items-center justify-center rounded-full bg-[#3f5bff] text-white ring-2 ring-paper">
            <Check className="size-4" strokeWidth={3} />
          </span>
        ) : (
          <Check className="size-6" strokeWidth={3} aria-hidden />
        ))}
      {wide ? <span className="truncate">{label}</span> : null}
    </button>
  );
}
