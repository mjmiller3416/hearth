import { mix, type Rgb } from "@/lib/fidgets/util";

// Colours for the fidget toys. In Drift a desk takes the first two colours of
// a named palette (drift/frontend/lib/drift/palettes.ts): the first paints most
// of each toy, the second sets a few parts apart (one arm of the wheel, the
// slider's bead, every other bump). In Hearth the toys are in the kid's own
// colour, so `deskColors` builds that pair from one colour instead. Drift's
// palettes stay as the fallback for a colour that can't be read.

/** Drift's presets: soft, mid-brightness colours on the dark tray. */
export const PALETTES = {
  ocean: { label: "Ocean", colors: [[56, 189, 248], [45, 212, 191], [129, 140, 248], [125, 211, 252]] },
  sunset: { label: "Sunset", colors: [[251, 146, 60], [244, 114, 182], [250, 204, 21], [248, 113, 113]] },
  forest: { label: "Forest", colors: [[74, 222, 128], [163, 230, 53], [45, 212, 191], [253, 224, 71]] },
  candy: { label: "Candy", colors: [[244, 114, 182], [192, 132, 252], [103, 232, 249], [253, 224, 71]] },
  moon: { label: "Moonlight", colors: [[226, 232, 240], [186, 198, 220], [148, 163, 184], [203, 213, 225]] },
} as const satisfies Record<string, { label: string; colors: readonly Rgb[] }>;

export type PaletteId = keyof typeof PALETTES;

/** The two colours a desk is drawn in. */
export interface DeskColors {
  color: Rgb;
  accent: Rgb;
}

const WHITE: Rgb = [255, 255, 255];
/** What a pale colour is dimmed towards: a blue-grey, like the darker half of Drift's Moonlight. */
const SHADE: Rgb = [110, 125, 160];
/** Dimmer than this and a toy is hard to make out on the dark tray (about 4:1 against it). */
const MIN_LUMINANCE = 0.16;
/** How far round the colour wheel the second colour sits, in degrees. Drift's own pairs are 30–60 apart. */
const ACCENT_TURN = 40;
/** Closer than this (in RGB) and two colours read as one. Drift's closest pair is about 60 apart. */
const TOO_ALIKE = 40;

/**
 * Read a colour as written in CSS: `#rgb`, `#rrggbb` (with or without alpha) or
 * `rgb(r, g, b)`. Anything else (a name, `hsl()`, an empty string) is null; the
 * canvas host turns those into one of these first.
 */
export function parseColor(text: string | null | undefined): Rgb | null {
  const value = (text ?? "").trim();
  const hex = /^#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.exec(value);
  if (hex) {
    const digits = hex[1].length <= 4 ? [...hex[1]].map((d) => d + d).join("") : hex[1];
    const n = parseInt(digits.slice(0, 6), 16);
    return [(n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff];
  }
  const rgb = /^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/i.exec(value);
  if (!rgb) return null;
  const channel = (s: string) => Math.min(255, Math.max(0, Math.round(Number(s))));
  const out: Rgb = [channel(rgb[1]), channel(rgb[2]), channel(rgb[3])];
  return out.some(Number.isNaN) ? null : out;
}

/** How bright a colour looks, 0 (black) to 1 (white): the WCAG relative luminance. */
export function luminance(c: Rgb): number {
  const channel = (v: number) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(c[0]) + 0.7152 * channel(c[1]) + 0.0722 * channel(c[2]);
}

/** The colour itself when it shows up on the dark tray, otherwise lightened just enough that it does. */
function legible(c: Rgb): Rgb {
  let out = c;
  for (let t = 0.1; luminance(out) < MIN_LUMINANCE && t <= 1; t += 0.1) out = mix(c, WHITE, t);
  return out;
}

/** The same colour moved `degrees` round the colour wheel, as strong and as light as before. */
function turnHue(c: Rgb, degrees: number): Rgb {
  const max = Math.max(c[0], c[1], c[2]);
  const min = Math.min(c[0], c[1], c[2]);
  const chroma = max - min;
  // A grey has no hue to turn.
  if (chroma === 0) return c;
  const sixth =
    max === c[0] ? ((c[1] - c[2]) / chroma) % 6 : max === c[1] ? (c[2] - c[0]) / chroma + 2 : (c[0] - c[1]) / chroma + 4;
  const hue = (((sixth * 60 + degrees) % 360) + 360) % 360;
  const x = chroma * (1 - Math.abs(((hue / 60) % 2) - 1));
  const [r, g, b] =
    hue < 60 ? [chroma, x, 0] : hue < 120 ? [x, chroma, 0] : hue < 180 ? [0, chroma, x] : hue < 240 ? [0, x, chroma] : hue < 300 ? [x, 0, chroma] : [chroma, 0, x];
  return [Math.round(r + min), Math.round(g + min), Math.round(b + min)];
}

/**
 * The pair of colours for a desk in one person's colour. The main colour is
 * theirs (lightened only if it is too dark to see on the tray); the second is
 * its neighbour on the colour wheel, whichever side is brighter, so green gets
 * gold and blue gets teal. A colour that can't be read falls back to a Drift palette.
 */
export function deskColors(own: Rgb | null, fallback: PaletteId = "forest"): DeskColors {
  if (!own) return { color: PALETTES[fallback].colors[0], accent: PALETTES[fallback].colors[1] };
  const color = legible(own);
  const before = turnHue(color, -ACCENT_TURN);
  const after = turnHue(color, ACCENT_TURN);
  let accent = legible(luminance(before) >= luminance(after) ? before : after);
  // A grey or near-grey barely changes when its hue turns: give it a paler
  // partner instead, or a dimmer one when it is already nearly white.
  if (Math.hypot(accent[0] - color[0], accent[1] - color[1], accent[2] - color[2]) < TOO_ALIKE) {
    accent = mix(color, luminance(color) > 0.5 ? SHADE : WHITE, 0.45);
  }
  return { color, accent };
}
