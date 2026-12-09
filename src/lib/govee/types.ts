// The lights' shapes shared by the server (lib/govee) and the Lights page.
// Client-safe: types and pure helpers only.

/** One Govee light as the Lights page draws it. */
export interface LightView {
  /** Govee's device id (a MAC-like string). Stable for the light's life. */
  id: string;
  /** The name given in the Govee Home app, e.g. "Master Bedroom 2". */
  name: string;
  /** The room it belongs to: its name without a trailing number ("Master Bedroom"). */
  room: string;
  /** Govee's model code, e.g. "H6008". */
  model: string;
  /** False when Govee says the light can't be reached (switched off at the wall, no Wi-Fi). */
  online: boolean;
  on: boolean;
  /** 1 to 100, or null when Govee doesn't report it. */
  brightness: number | null;
  /** The color it shows, when it is in color mode. */
  rgb: [number, number, number] | null;
  /** The white it shows, in Kelvin, when it is in white mode. */
  kelvin: number | null;
  /** What it can do, and the Kelvin range it accepts (null: no whites). */
  can: { brightness: boolean; color: boolean; kelvin: [number, number] | null };
}

export interface LightsPayload {
  /** False when Hearth has no Govee key: the page says the lights aren't connected. */
  configured: boolean;
  lights: LightView[];
}

/** POST /api/lights: what to change, on which lights. Exactly one change per request. */
export interface LightsChange {
  /** Light ids, or "all". */
  lights: string[] | "all";
  power?: boolean;
  /** 1 to 100. */
  brightness?: number;
  /** A color, each 0 to 255. */
  rgb?: [number, number, number];
  /** A white, in Kelvin; kept inside each light's own range. */
  kelvin?: number;
}

/** The answer to a change: every light as it now is, and the ones Govee refused. */
export interface LightsChangeResult extends LightsPayload {
  failed: { id: string; name: string; error: string }[];
}

/** The room a light belongs to: "Master Bedroom 2" → "Master Bedroom". */
export function roomOf(name: string): string {
  const room = name.replace(/[\s#-]*\d+$/, "").trim();
  return room || name.trim();
}

/** An approximate screen color for a white of `kelvin` (for the swatch and the glow). */
export function kelvinToRgb(kelvin: number): [number, number, number] {
  // Tanner Helland's fit of the black-body curve, good enough for a swatch.
  const t = Math.min(Math.max(kelvin, 1000), 40000) / 100;
  const clamp = (v: number) => Math.round(Math.min(Math.max(v, 0), 255));
  const r = t <= 66 ? 255 : 329.698727446 * Math.pow(t - 60, -0.1332047592);
  const g = t <= 66 ? 99.4708025861 * Math.log(t) - 161.1195681661 : 288.1221695283 * Math.pow(t - 60, -0.0755148492);
  const b = t >= 66 ? 255 : t <= 19 ? 0 : 138.5177312231 * Math.log(t - 10) - 305.0447927307;
  return [clamp(r), clamp(g), clamp(b)];
}

/** The color a light is showing right now, for the page to draw (null when off or unknown). */
export function shownColor(light: LightView): [number, number, number] | null {
  if (!light.on) return null;
  if (light.kelvin) return kelvinToRgb(light.kelvin);
  if (light.rgb && light.rgb.some((v) => v > 0)) return light.rgb;
  return null;
}
