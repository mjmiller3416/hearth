import { fail, ok, type ActionResult } from "@/lib/action";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import { isLightMode, MODES, USUAL_MODES, type LightMode, type LightModesPayload, type LightSetting, type ModeSetup } from "./types";

// What each mode does, as the family set it (Mitchell via Penelope, 2026-12-30:
// "change what the lights do for each mode. On or off, brightness"). SERVER-ONLY.
//
// `light-modes.json` in the data dir holds only the modes someone changed; the
// rest are USUAL_MODES. The wall's buttons, the schedules and Penelope (through
// GET /api/ember/bridge/lights) all go by this one answer.

const FILE = "light-modes.json";
/** More lights than one house has: only a ceiling on what is stored. */
const MAX_LIGHTS = 100;

type Stored = { modes?: Partial<Record<LightMode, unknown>> };

function parsePower(v: unknown): v is LightSetting["power"] {
  return v === "on" || v === "off" || v === "leave";
}

/** One light's setting, or what is wrong with it. */
function parseSetting(value: unknown): LightSetting | string {
  if (typeof value !== "object" || value === null) return "Each light's setting is an object.";
  const v = value as Record<string, unknown>;
  if (!parsePower(v.power)) return "power is on, off or leave.";
  const b = v.brightness;
  if (typeof b !== "number" || !Number.isInteger(b) || b < 1 || b > 100) return "brightness is a whole number from 1 to 100.";
  const kelvin = v.kelvin ?? null;
  const rgb = v.rgb ?? null;
  if ((kelvin === null) === (rgb === null)) return "Send a white (kelvin) or a color (rgb), one of the two.";
  if (rgb !== null) {
    if (!Array.isArray(rgb) || rgb.length !== 3 || !rgb.every((n) => Number.isInteger(n) && n >= 0 && n <= 255)) {
      return "rgb is three whole numbers from 0 to 255.";
    }
    return { power: v.power, brightness: b, kelvin: null, rgb: [rgb[0], rgb[1], rgb[2]] };
  }
  if (typeof kelvin !== "number" || !Number.isInteger(kelvin) || kelvin < 1000 || kelvin > 10000) return "kelvin is a whole number from 1000 to 10000.";
  return { power: v.power, brightness: b, kelvin, rgb: null };
}

/** One mode's setup, or what is wrong with it. */
function parseSetup(value: unknown): ModeSetup | string {
  if (typeof value !== "object" || value === null) return "Send what the mode does.";
  const v = value as Record<string, unknown>;
  const everywhere = parseSetting(v.everywhere);
  if (typeof everywhere === "string") return everywhere;
  if (!parsePower(v.plugs)) return "plugs is on, off or leave.";
  if (typeof v.lights !== "object" || v.lights === null || Array.isArray(v.lights)) return "lights holds a setting per light id.";
  const entries = Object.entries(v.lights);
  if (entries.length > MAX_LIGHTS) return `At most ${MAX_LIGHTS} lights.`;
  const lights: [string, LightSetting][] = [];
  for (const [id, raw] of entries) {
    if (!id || id.length > 80) return "That isn't a light's id.";
    const one = parseSetting(raw);
    if (typeof one === "string") return one;
    lights.push([id, one]);
  }
  return { everywhere, plugs: v.plugs, lights: Object.fromEntries(lights) };
}

/** Every mode as it is now: the family's own where there is one, else the usual. */
export async function readModeSetups(): Promise<Record<LightMode, ModeSetup>> {
  const stored = (await readDataFile<Stored>(FILE))?.modes ?? {};
  const out = { ...USUAL_MODES };
  for (const { mode } of MODES) {
    if (stored[mode] === undefined) continue;
    const setup = parseSetup(stored[mode]);
    if (typeof setup === "string") console.error(`[lights] stored ${mode} mode ignored: ${setup}`);
    else out[mode] = setup;
  }
  return out;
}

/** GET /api/lights/modes */
export async function getLightModes(): Promise<ActionResult> {
  return ok({ modes: await readModeSetups() } satisfies LightModesPayload);
}

// One read-modify-write at a time, so two screens saving different modes keep both.
let writes: Promise<unknown> = Promise.resolve();

/** Save one mode's setup (`setup: null` puts the usual one back). Answers with every mode, or a refusal. */
export async function storeLightMode(body: unknown): Promise<{ mode: LightMode; result: ActionResult } | ActionResult> {
  if (typeof body !== "object" || body === null) return fail("Send { mode, setup }.");
  const { mode, setup } = body as Record<string, unknown>;
  if (!isLightMode(mode)) return fail("mode is one of work, relax, bedtime or party.");
  const parsed = setup === null ? null : parseSetup(setup);
  if (typeof parsed === "string") return fail(parsed);
  const job = writes.then(async () => {
    const modes = { ...((await readDataFile<Stored>(FILE, true))?.modes ?? {}) };
    if (parsed) modes[mode] = parsed;
    else delete modes[mode];
    await writeDataFile(FILE, { modes } satisfies Stored);
  });
  writes = job.catch(() => {});
  await job;
  return { mode, result: await getLightModes() };
}
