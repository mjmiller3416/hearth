// The lights' shapes shared by the server (lib/govee) and the Lights page.
// Client-safe: types and pure helpers only.

/** One Govee light as the Lights page draws it. */
export interface LightView {
  /** Govee's device id (a MAC-like string). Stable for the light's life. */
  id: string;
  /** The name given in the Govee Home app, e.g. "Master Bedroom 2". */
  name: string;
  /** The room it belongs to (`roomOf`): "Master Bedroom", or one from LIGHT_ROOMS. */
  room: string;
  /** Govee's model code, e.g. "H6008" (a bulb) or "H5083" (a plug with lights on it). */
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
  /** What it can do, and the Kelvin range it accepts (null: no whites). Lights on a plug can do none. */
  can: { brightness: boolean; color: boolean; kelvin: [number, number] | null };
}

/** True for lights on a plug: they switch on and off and nothing else. */
export function onlySwitches(light: LightView): boolean {
  return !light.can.brightness && !light.can.color && !light.can.kelvin;
}

export interface LightsPayload {
  /** False when Hearth has no Govee key: the page says the lights aren't connected. */
  configured: boolean;
  lights: LightView[];
  /** The mode last set through Hearth (until another change), so the page can show it. */
  mode?: { mode: LightMode; rooms: string[] | "all" } | null;
}

// ── Modes ───────────────────────────────────────────────────────────────────
// One tap for the whole house (or chosen rooms). Asked for by the family on
// 2026-12-13: work mode, relax mode, dance party, and a schedule for them.
// Bedtime added 2026-12-14 (Mitchell via Penelope: "relaxed, with the
// brightness set to 30 percent").

export type LightMode = "work" | "relax" | "bedtime" | "party";

/** What a schedule (or the page) can do: a mode, or every light on or off. */
export type LightAction = LightMode | "on" | "off";

export const MODES: { mode: LightMode; label: string }[] = [
  { mode: "work", label: "Work" },
  { mode: "relax", label: "Relax" },
  { mode: "bedtime", label: "Bedtime" },
  { mode: "party", label: "Dance party" },
];

export function isLightMode(v: unknown): v is LightMode {
  return MODES.some((m) => m.mode === v);
}

/** What a mode does to one light. A light that can't show part of it skips that part. */
export interface LightSetting {
  /** Switch it on, switch it off, or leave it however it is. */
  power: "on" | "off" | "leave";
  /** 1 to 100. Kept while the light is off in this mode, so turning it back on finds it. */
  brightness: number;
  /** The white it shows, in Kelvin; or null when it shows a color. */
  kelvin: number | null;
  /** The color it shows; or null when it shows a white. */
  rgb: [number, number, number] | null;
}

/**
 * What a mode does to the whole house. A light with nothing of its own (one
 * added later, too) gets `everywhere`, or `plugs` when all it can do is switch.
 * The dance party uses only the on/off part: its colors are Govee's own scene.
 */
export interface ModeSetup {
  everywhere: LightSetting;
  plugs: LightSetting["power"];
  /** Settings of single lights, by LightView.id. */
  lights: Record<string, LightSetting>;
}

const usual = (brightness: number, kelvin: number, plugs: ModeSetup["plugs"]): ModeSetup => ({
  everywhere: { power: "on", brightness, kelvin, rgb: null },
  plugs,
  lights: {},
});

/**
 * The modes until someone changes them on the Lights page. Relax and the party
 * switch the Christmas lights on; work and bedtime leave them. Bedtime is 30%
 * because Mitchell asked for that (2026-12-14). Penelope falls back on the same
 * when Hearth can't be asked: keep MODES in ember-bridge/ember_bridge/govee.py
 * in step (its tests compare the two).
 */
export const USUAL_MODES: Record<LightMode, ModeSetup> = {
  work: usual(100, 5000, "leave"),
  relax: usual(35, 2700, "on"),
  bedtime: usual(30, 2700, "leave"),
  party: usual(100, 2700, "on"),
};

/** What `setup` does to one light. */
export function settingFor(setup: ModeSetup, light: { id: string; plug: boolean }): LightSetting {
  return setup.lights[light.id] ?? (light.plug ? { ...setup.everywhere, power: setup.plugs } : setup.everywhere);
}

/** GET and PUT /api/lights/modes. */
export interface LightModesPayload {
  modes: Record<LightMode, ModeSetup>;
}

export const ACTION_LABELS: Record<LightAction, string> = {
  on: "All on",
  off: "All off",
  work: "Work",
  relax: "Relax",
  bedtime: "Bedtime",
  party: "Dance party",
};

export function isLightAction(v: unknown): v is LightAction {
  return typeof v === "string" && v in ACTION_LABELS;
}

/** POST /api/lights/mode: a mode or all on/off, for every room or some; or `toggle` (any on: all off, else all on). */
export interface LightsModeRequest {
  action: LightAction | "toggle";
  /** Room names (LightView.room), or "all". Default "all". */
  rooms?: string[] | "all";
}

// ── Schedules ───────────────────────────────────────────────────────────────

/** One scheduled change, run by the server at `at` on `days` in the household's timezone. */
export interface LightSchedule {
  id: string;
  /** "HH:MM", 24-hour, household time. */
  at: string;
  /** Days of the week it runs, 0 = Sunday. */
  days: number[];
  action: LightAction;
  rooms: string[] | "all";
  enabled: boolean;
}

export interface LightSchedulesPayload {
  schedules: LightSchedule[];
}

/** "7:30 AM" from "07:30". */
export function clockLabel(at: string): string {
  const [h, m] = at.split(":").map(Number);
  const hour = h % 12 === 0 ? 12 : h % 12;
  return `${hour}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}

const DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** "Every day", "Weekdays", "Weekends" or "Mon, Wed, Fri". */
export function daysLabel(days: number[]): string {
  const set = [...new Set(days)].sort();
  if (set.length === 7) return "Every day";
  if (set.join() === "1,2,3,4,5") return "Weekdays";
  if (set.join() === "0,6") return "Weekends";
  if (set.length === 0) return "Never";
  return set.map((d) => DAY_NAMES[d]).join(", ");
}

/** A light's name inside its room's card: "Master Bedroom 2" → "2", "Living room light" → "Light". */
export function shortName(light: { name: string; room: string }): string {
  const name = light.name.trim();
  if (!name.toLowerCase().startsWith(light.room.toLowerCase())) return name;
  const rest = name.slice(light.room.length).replace(/^[\s#-]+/, "").trim();
  if (!rest) return name;
  return rest.charAt(0).toUpperCase() + rest.slice(1);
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
  /** What a mode request did (a toggle says which way it went). */
  done?: LightAction;
}

/** True when a plug's name says lights are on it ("Christmas Lights", "Desk Lamp"). */
export function namesALight(name: string): boolean {
  return /\b(?:lights?|lamps?)\b/i.test(name);
}

/**
 * The room of a light whose name doesn't say it, by its name in lower case.
 * Ember picks lights by the same rooms ("turn off the living room lights"):
 * keep this in step with LIGHT_ROOMS in ember-bridge/ember_bridge/govee.py.
 */
export const LIGHT_ROOMS: Record<string, string> = {
  "christmas lights": "Living room",
};

/**
 * The room a light belongs to: LIGHT_ROOMS when its name is there, else its
 * name without a number or the word "light" at the end
 * ("Master Bedroom 2" → "Master Bedroom", "Living room light" → "Living room").
 */
export function roomOf(name: string): string {
  const tidy = name.trim().replace(/\s+/g, " ");
  const known = LIGHT_ROOMS[tidy.toLowerCase()];
  if (known) return known;
  const room = tidy.replace(/[\s#-]*\d+$/, "").trim() || tidy;
  // "Lamp" alone stays "Lamp": with the word gone there would be no room left.
  return room.replace(/\s+(?:lights?|lamps?)$/i, "").trim() || room;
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
  // Lights on a plug report no color: a warm glow says they are lit.
  if (onlySwitches(light)) return kelvinToRgb(2700);
  return null;
}
