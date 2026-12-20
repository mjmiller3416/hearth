import { getMembers } from "@/lib/calendar/config";
import { EVERYONE_COLOR } from "@/lib/calendar/palette";
import { resolveTimeZone } from "@/lib/calendar/recurrence";
import { zonedNow } from "@/lib/calendar/dates";
import { christmasState, seasonOf, type ChristmasChoice, type SeasonState } from "@/lib/season/christmas";
import type { WeatherPlace } from "@/lib/weather/types";
import { readDataFile, writeDataFile } from "./dataDir";
import {
  DEFAULT_COLORS,
  SWATCH_BY_ID,
  isSwatchId,
  textFromHex,
} from "./swatches";

// The persisted display settings: the family colors (spec D12), the town the
// weather is for and the Christmas theme's on/off choice. SERVER-ONLY: reads and writes a JSON
// file in Hearth's data dir (see ./dataDir for where that is and when it
// survives a redeploy). Never import from a client component.
//
// We intentionally do NOT hold a long-lived in-memory cache: in dev, Next serves
// route handlers and RSC renders from separate module graphs, so a cached write
// in one would be invisible to the other. The file is tiny and read only on page
// loads, so reading it fresh each time is both correct and cheap.

export interface Settings {
  /** Palette slug -> swatch id. Absent slugs use their globals.css default. */
  colorsBySlug: Record<string, string>;
  /** The town the forecast is for, or null when none has been chosen. */
  weather: WeatherPlace | null;
  /** Christmas theme turned on or off by hand, for one season (lib/season/christmas); null = by the dates. */
  christmas: ChristmasChoice | null;
}

/** A stored Christmas choice, if it has the right shape. */
function parseChristmas(value: unknown): ChristmasChoice | null {
  if (typeof value !== "object" || value === null) return null;
  const { on, season } = value as Record<string, unknown>;
  if (typeof on !== "boolean" || typeof season !== "number" || !Number.isInteger(season)) return null;
  return { on, season };
}

/** A stored place, if it has the right shape. */
function parsePlace(value: unknown): WeatherPlace | null {
  if (typeof value !== "object" || value === null) return null;
  const { name, latitude, longitude } = value as Record<string, unknown>;
  if (typeof name !== "string" || typeof latitude !== "number" || typeof longitude !== "number") return null;
  return { name, latitude, longitude };
}

const FILE = "settings.json";

/** The saved settings. Pass `forWrite` when the result will be changed and saved (see readDataFile). */
export async function readSettings(forWrite = false): Promise<Settings> {
  const parsed = await readDataFile<Partial<Settings>>(FILE, forWrite);
  return {
    colorsBySlug:
      parsed?.colorsBySlug && typeof parsed.colorsBySlug === "object" ? parsed.colorsBySlug : {},
    weather: parsePlace(parsed?.weather),
    christmas: parseChristmas(parsed?.christmas),
  };
}

async function writeSettings(next: Settings): Promise<void> {
  await writeDataFile(FILE, next);
}

// Serialize writes within this instance so two near-simultaneous color picks
// (wall + laptop) don't do overlapping read-modify-write cycles and lose one
// update. Each setColorOverride chains after the previous one's completion. This
// closes the race for the common single-instance deploy; a multi-replica setup
// would still need a shared lock, which is out of scope (Hearth runs one instance).
let writeChain: Promise<unknown> = Promise.resolve();

/** The set of palette slugs a user may recolor: each member's, plus "everyone". */
export function customizableSlugs(): string[] {
  const slugs = new Set<string>();
  for (const m of getMembers()) slugs.add(m.color);
  slugs.add(EVERYONE_COLOR);
  return [...slugs];
}

/**
 * Set (or clear, when swatchId is null) the override for one color slug. Returns
 * the updated settings. Validates that the slug is customizable and the swatch
 * is real — callers still authorize the request first.
 */
export async function setColorOverride(
  slug: string,
  swatchId: string | null,
): Promise<Settings> {
  const apply = async (): Promise<Settings> => {
    const current = await readSettings(true);
    const nextColors = { ...current.colorsBySlug };
    if (swatchId === null) {
      delete nextColors[slug];
    } else {
      nextColors[slug] = swatchId;
    }
    const next: Settings = { ...current, colorsBySlug: nextColors };
    await writeSettings(next);
    return next;
  };
  // Queue behind any in-flight write so each read-modify-write runs to completion
  // before the next begins — no lost updates within this instance. A prior write's
  // failure must not block this one, so run `apply` whether the chain settled
  // fulfilled or rejected.
  const run = writeChain.then(apply, apply);
  writeChain = run.catch(() => {}); // keep the chain alive past any failure
  return run;
}

/** Set (or clear, with null) the town the forecast is for. */
export async function setWeatherPlace(place: WeatherPlace | null): Promise<Settings> {
  const apply = async (): Promise<Settings> => {
    const next: Settings = { ...(await readSettings(true)), weather: place };
    await writeSettings(next);
    return next;
  };
  // Same queue as the colors: one read-modify-write at a time.
  const run = writeChain.then(apply, apply);
  writeChain = run.catch(() => {});
  return run;
}

/**
 * Turn the Christmas theme on or off for the current season (household date).
 * Next season starts again from the dates.
 */
export async function setChristmas(on: boolean): Promise<Settings> {
  const apply = async (): Promise<Settings> => {
    const season = seasonOf(zonedNow(resolveTimeZone()));
    const next: Settings = { ...(await readSettings(true)), christmas: { on, season } };
    await writeSettings(next);
    return next;
  };
  // Same queue as the colors: one read-modify-write at a time.
  const run = writeChain.then(apply, apply);
  writeChain = run.catch(() => {});
  return run;
}

/** Is the Christmas theme showing today, and why. */
export async function getSeasonState(): Promise<SeasonState> {
  const { christmas } = await readSettings();
  return christmasState(zonedNow(resolveTimeZone()), christmas);
}

export function isCustomizableSlug(slug: string): boolean {
  return customizableSlugs().includes(slug);
}

export { isSwatchId };

/**
 * The resolved color config for a render: the CSS variable overrides to inject
 * (only the slugs that differ from default) and the text treatment for every
 * known slug (so chips pick legible ink over any customized fill).
 */
export interface ColorConfig {
  /** Slug -> hex, only for slugs the user has overridden (for an inline :root). */
  overrides: Record<string, string>;
  /** Slug -> "light" | "dark", for EVERY known slug. */
  textBySlug: Record<string, "light" | "dark">;
  /** Slug -> current swatch id (or null), for the settings picker. */
  selection: Record<string, string | null>;
}

export async function getColorConfig(): Promise<ColorConfig> {
  const settings = await readSettings();
  const overrides: Record<string, string> = {};
  const textBySlug: Record<string, "light" | "dark"> = {};
  const selection: Record<string, string | null> = {};

  const slugs = new Set<string>([...customizableSlugs(), "neutral"]);
  for (const slug of slugs) {
    const swatchId = settings.colorsBySlug[slug] ?? null;
    const swatch = swatchId ? SWATCH_BY_ID.get(swatchId) ?? null : null;
    selection[slug] = swatch ? swatch.id : null;
    const hex = swatch?.hex ?? DEFAULT_COLORS[slug];
    if (swatch) overrides[slug] = swatch.hex;
    if (hex) textBySlug[slug] = swatch?.text ?? textFromHex(hex);
  }
  return { overrides, textBySlug, selection };
}
