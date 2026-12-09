import { fail, ok, type ActionResult } from "@/lib/action";
import { CAP, control, GoveeError, listDevices, rangeOf, readState, type GoveeDevice, type GoveeState } from "./client";
import { goveeKey, lightsMockOn } from "./config";
import { mockControl, mockDevices, mockState } from "./mock";
import { roomOf, type LightsChangeResult, type LightsPayload, type LightView } from "./types";

// The Lights page: list the household's Govee lights and change them.
// SERVER-ONLY. Only the wall's routes run these; the ChatGPT connector has no
// light tools (Ember has its own, in the bridge on the home server).
//
// Govee's limits are per account and per light, and the Ember bridge spends
// from the same account. So: the device list is kept 10 minutes, each light's
// state 20 seconds (every screen shares it), at most 4 Govee calls at once, and
// after a change Hearth remembers what it set instead of reading straight back
// (Govee can answer a read just after a change with the old values).

const DEVICES_TTL_MS = 10 * 60_000;
const STATE_TTL_MS = 20_000;
const PARALLEL = 4;

interface Cache {
  devices: { at: number; list: GoveeDevice[] } | null;
  states: Map<string, { at: number; state: GoveeState }>;
}
const g = globalThis as unknown as { __hearthLights?: Cache };
function cache(): Cache {
  if (!g.__hearthLights) g.__hearthLights = { devices: null, states: new Map() };
  return g.__hearthLights;
}

const NOT_SET: LightsPayload = { configured: false, lights: [] };

function configured(): boolean {
  return lightsMockOn() || goveeKey() !== "";
}

/** Run `fn` over `items`, at most PARALLEL at a time, in order. */
async function each<T, R>(items: T[], fn: (item: T) => Promise<R>): Promise<R[]> {
  const out = new Array<R>(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i]);
    }
  }
  await Promise.all(Array.from({ length: Math.min(PARALLEL, items.length) }, worker));
  return out;
}

async function devices(refresh = false): Promise<GoveeDevice[]> {
  if (lightsMockOn()) return mockDevices();
  const c = cache();
  if (!refresh && c.devices && Date.now() - c.devices.at < DEVICES_TTL_MS) return c.devices.list;
  const list = await listDevices();
  c.devices = { at: Date.now(), list };
  return list;
}

async function stateOf(d: GoveeDevice): Promise<GoveeState> {
  if (lightsMockOn()) return mockState(d);
  const c = cache();
  const hit = c.states.get(d.device);
  if (hit && Date.now() - hit.at < STATE_TTL_MS) return hit.state;
  try {
    const state = await readState(d);
    c.states.set(d.device, { at: Date.now(), state });
    return state;
  } catch (e) {
    // One light that won't answer shouldn't blank the page: show its last
    // known state if there is one, else call it offline.
    console.error("[lights] state failed for one light:", e instanceof Error ? e.message : e);
    return hit?.state ?? { online: false };
  }
}

function view(d: GoveeDevice, s: GoveeState): LightView {
  return {
    id: d.device,
    name: d.name,
    room: roomOf(d.name),
    model: d.sku,
    online: s.online !== false,
    on: s.on === true,
    brightness: s.brightness ?? null,
    rgb: s.kelvin ? null : (s.rgb ?? null),
    kelvin: s.kelvin ?? null,
    can: {
      brightness: "brightness" in d.capabilities,
      color: "colorRgb" in d.capabilities,
      kelvin: "colorTemperatureK" in d.capabilities ? (rangeOf(d, "colorTemperatureK") ?? [2000, 9000]) : null,
    },
  };
}

async function snapshot(): Promise<LightView[]> {
  const list = await devices();
  const states = await each(list, stateOf);
  return list.map((d, i) => view(d, states[i]));
}

function goveeFail(e: unknown, what: string): ActionResult {
  if (e instanceof GoveeError) return fail(e.message, e.status);
  console.error(`[lights] ${what} failed:`, e instanceof Error ? e.message : e);
  return fail("Couldn't reach Govee just now.", 502);
}

/** GET /api/lights : every light with what it is doing now. */
export async function getLights(): Promise<ActionResult> {
  if (!configured()) return ok(NOT_SET);
  try {
    return ok({ configured: true, lights: await snapshot() } satisfies LightsPayload);
  } catch (e) {
    return goveeFail(e, "list");
  }
}

interface Change {
  instance: "powerSwitch" | "brightness" | "colorRgb" | "colorTemperatureK";
  capability: string;
  /** The value for one light (whites are clamped to that light's range). */
  value(d: GoveeDevice): number;
  /** What Hearth now believes about the light after the change. */
  apply(s: GoveeState, value: number): GoveeState;
}

function isByte(v: unknown): v is number {
  return typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= 255;
}

/** Validate a change request: exactly one of power, brightness, rgb, kelvin. */
function parseChange(body: Record<string, unknown>): Change | string {
  const given = ["power", "brightness", "rgb", "kelvin"].filter((k) => body[k] !== undefined);
  if (given.length !== 1) return "Send one change: power, brightness, rgb or kelvin.";
  if (body.power !== undefined) {
    if (typeof body.power !== "boolean") return "power is true or false.";
    const on = body.power;
    return {
      instance: "powerSwitch",
      capability: CAP.onOff,
      value: () => (on ? 1 : 0),
      apply: (s) => ({ ...s, on }),
    };
  }
  if (body.brightness !== undefined) {
    const b = body.brightness;
    if (typeof b !== "number" || !Number.isInteger(b) || b < 1 || b > 100) return "brightness is a whole number from 1 to 100.";
    return {
      instance: "brightness",
      capability: CAP.range,
      value: () => b,
      apply: (s, v) => ({ ...s, brightness: v, on: true }),
    };
  }
  if (body.rgb !== undefined) {
    const rgb = body.rgb;
    if (!Array.isArray(rgb) || rgb.length !== 3 || !rgb.every(isByte)) return "rgb is three whole numbers from 0 to 255.";
    const [r, gr, b] = rgb as number[];
    return {
      instance: "colorRgb",
      capability: CAP.color,
      value: () => (r << 16) | (gr << 8) | b,
      apply: (s) => ({ ...s, rgb: [r, gr, b], kelvin: undefined, on: true }),
    };
  }
  const k = body.kelvin;
  if (typeof k !== "number" || !Number.isFinite(k) || k < 1000 || k > 10000) return "kelvin is a number from 1000 to 10000.";
  return {
    instance: "colorTemperatureK",
    capability: CAP.color,
    value: (d) => {
      const [lo, hi] = rangeOf(d, "colorTemperatureK") ?? [2000, 9000];
      return Math.round(Math.min(Math.max(k, lo), hi));
    },
    apply: (s, v) => ({ ...s, kelvin: v, rgb: undefined, on: true }),
  };
}

/**
 * POST /api/lights : change lights. Body `{ lights: [ids] | "all", power | brightness | rgb | kelvin }`.
 * Answers with every light as it now is, plus the ones that refused (offline, or Govee said no).
 */
export async function changeLights(body: unknown): Promise<ActionResult> {
  if (!configured()) return fail("The lights aren't set up.", 503);
  if (typeof body !== "object" || body === null) return fail("Send which lights and what to change.");
  const b = body as Record<string, unknown>;
  const change = parseChange(b);
  if (typeof change === "string") return fail(change);

  let list: GoveeDevice[];
  try {
    list = await devices();
  } catch (e) {
    return goveeFail(e, "list");
  }
  let targets: GoveeDevice[];
  if (b.lights === "all") {
    targets = list;
  } else if (Array.isArray(b.lights) && b.lights.length > 0 && b.lights.every((id) => typeof id === "string")) {
    const ids = new Set(b.lights as string[]);
    targets = list.filter((d) => ids.has(d.device));
    // A light added in the Govee app since the list was cached.
    if (targets.length < ids.size) {
      try {
        list = await devices(true);
      } catch (e) {
        return goveeFail(e, "list");
      }
      targets = list.filter((d) => ids.has(d.device));
    }
    if (targets.length < ids.size) return fail("One of those lights isn't on the Govee account any more.", 404);
  } else {
    return fail('Say which lights: a list of ids, or "all".');
  }
  const missing = targets.filter((d) => !(change.instance in d.capabilities));
  if (missing.length === targets.length) return fail(`${targets.length === 1 ? targets[0].name : "Those lights"} can't do that.`);
  const able = targets.filter((d) => change.instance in d.capabilities);

  const c = cache();
  const failed: LightsChangeResult["failed"] = missing.map((d) => ({ id: d.device, name: d.name, error: "It can't do that." }));
  await each(able, async (d) => {
    const value = change.value(d);
    try {
      // A brightness, white or color for a light that is off switches it on
      // first: Govee doesn't promise that the change alone lights it.
      const wasOff = change.instance !== "powerSwitch" && (await stateOf(d)).on !== true;
      if (lightsMockOn()) {
        try {
          if (wasOff) mockControl(d, "powerSwitch", 1);
          mockControl(d, change.instance, value);
        } catch {
          throw new GoveeError("That light is offline.");
        }
      } else {
        if (wasOff) await control(d, CAP.onOff, "powerSwitch", 1);
        await control(d, change.capability, change.instance, value);
        const before = c.states.get(d.device)?.state ?? {};
        c.states.set(d.device, { at: Date.now(), state: change.apply(before, value) });
      }
    } catch (e) {
      failed.push({ id: d.device, name: d.name, error: e instanceof GoveeError ? e.message : "Govee didn't answer." });
    }
  });
  if (missing.length === 0 && failed.length === able.length && failed.every((f) => f.error.startsWith("Govee says the lights were changed too often"))) {
    return fail(failed[0].error, 429);
  }
  try {
    const lights = await snapshot();
    return ok({ configured: true, lights, failed } satisfies LightsChangeResult);
  } catch (e) {
    return goveeFail(e, "list");
  }
}
