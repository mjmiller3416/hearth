import { fail, ok, type ActionResult } from "@/lib/action";
import { noteChanged } from "@/lib/ember/changes";
import {
  CAP,
  control,
  GoveeError,
  listDevices,
  listScenes,
  rangeOf,
  readState,
  type GoveeDevice,
  type GoveeScene,
  type GoveeState,
} from "./client";
import { goveeKey, lightsMockOn } from "./config";
import { mockControl, mockDevices, mockScenes, mockState } from "./mock";
import { readModeSetups, storeLightMode } from "./modes";
import {
  isLightAction,
  roomOf,
  settingFor,
  type LightAction,
  type LightMode,
  type LightsChangeResult,
  type LightsPayload,
  type LightView,
  type ModeSetup,
} from "./types";

// The Lights page: list the household's Govee lights and change them.
// SERVER-ONLY. Only the wall's routes run these; the ChatGPT connector has no
// light tools (Ember has its own, in the bridge on the home server).
//
// Govee's limits are per account and per light, and the Ember bridge spends
// from the same account. So: the device list is kept 10 minutes, each light's
// state 20 seconds (every screen shares it), and after a change Hearth
// remembers what it set instead of reading straight back (Govee can answer a
// read just after a change with the old values).
//
// Govee is slow to answer: a light's state takes 2 to 3.5 s and the device
// list 4 to 6 s (measured against the household's account 2026-12-14). Read
// four at a time, the twelve lights took 9 to 11 s, and the Lights page sat on
// its loading state for 13 s (Mitchell via Penelope, 2026-12-14: "so slowly it
// feels broken"). So reads go to every light at once (Govee's state limit is
// per light, not per account), the device list on hand is used while a new one
// is fetched behind it, and the screens' reads share one read in flight.
//
// A light added in the Govee app shows by itself (Mitchell, 2026-12-15: "anytime
// we add a new light to the house, I'd like it to auto update on the wall").
// Nothing in Hearth names the lights: the page is drawn from Govee's list. The
// list is fetched again once a minute while a Lights page is open and every ten
// minutes otherwise, and when it comes back different (a light added, removed,
// renamed or moved) every screen is told with its next timers poll and reads
// the lights again. Before this the list was only checked every ten minutes and
// nothing told the screens, so a new light took up to ten and a half minutes.

/** The device list is fetched again, behind whoever asked, once it is this old. */
const DEVICES_TTL_MS = 10 * 60_000;
/**
 * The same while a Lights page is open (its reads, every 30 s): a new light is
 * on the page about a minute after it is added in the Govee app. One call a
 * minute, against Govee's 30 a minute for the list.
 */
const DEVICES_PAGE_TTL_MS = 60_000;
const STATE_TTL_MS = 20_000;
/**
 * The bar's whole-house switch is on every page of every screen, so its reads
 * (`cached`) answer from what Hearth last knew and never wait on Govee. What it
 * knows is read again in the background once it is this old: Govee allows an
 * account about 10,000 calls a day, and a read is one call per light.
 */
const KNOWN_TTL_MS = 10 * 60_000;
/** Changes: at most this many lights at once. */
const PARALLEL = 4;
/** Reads: every light at once (the house has 12); this is only a ceiling. */
const READS_AT_ONCE = 24;

interface Cache {
  devices: { at: number; list: GoveeDevice[] } | null;
  states: Map<string, { at: number; state: GoveeState }>;
  /** Each model's own scenes (Govee's list is per model). */
  scenes?: Map<string, GoveeScene[]>;
  /** The mode last set through Hearth, until another change. In memory only. */
  mode?: { mode: LightMode; rooms: string[] | "all" } | null;
  /** A background re-read of every light is running. */
  refreshing?: boolean;
  /** A fresh device list on its way from Govee (one at a time). */
  devicesLoading?: Promise<GoveeDevice[]>;
  /** A full read for the screens on its way, which another screen's read joins. */
  reading?: Promise<LightView[]>;
  /**
   * How many times Hearth has changed each light. A read that began before a
   * change must not land after it and put the old state back: the page then
   * showed the light as it was for the next 20 to 30 seconds, and the next
   * tap went the wrong way.
   */
  changes?: Map<string, number>;
  /**
   * When each light's read last failed. A light that won't answer still
   * counts as looked at for `knownSnapshot`: without this, one unreadable
   * light sent every poll of the bar's switch (every 30 s, every wide screen)
   * into a full read of the house, about three times Govee's daily allowance.
   */
  failed?: Map<string, number>;
  /** When something other than Hearth last changed the lights, and the read that follows it. */
  elsewhereAt?: number;
  elsewhere?: Promise<void>;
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

/** Run `fn` over `items`, at most `limit` at a time, in order. */
async function each<T, R>(items: T[], fn: (item: T) => Promise<R>, limit = PARALLEL): Promise<R[]> {
  const out = new Array<R>(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i]);
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return out;
}

/**
 * The account's lights. Once Hearth has a list it answers with it and, when
 * the list is older than DEVICES_TTL_MS, fetches a new one behind it for the
 * next caller: every caller used to wait the 4 to 6 s Govee takes, once every
 * ten minutes. `refresh` (an id Hearth doesn't know) waits for a new list.
 */
async function devices(refresh = false): Promise<GoveeDevice[]> {
  if (lightsMockOn()) return mockDevices();
  const c = cache();
  if (refresh || !c.devices) return fetchDevices(c);
  checkDevices(c, DEVICES_TTL_MS);
  return c.devices.list;
}

/** Fetch a new device list behind the caller when the one on hand is `maxAgeMs` old. */
function checkDevices(c: Cache, maxAgeMs: number): void {
  if (lightsMockOn() || !c.devices || Date.now() - c.devices.at < maxAgeMs) return;
  fetchDevices(c).catch((e) => console.error("[lights] background device list failed:", e instanceof Error ? e.message : e));
}

/**
 * Fetch the device list, joining a fetch already on its way. A list that
 * differs from the one before it is told to the screens (`listChanged`).
 */
function fetchDevices(c: Cache): Promise<GoveeDevice[]> {
  c.devicesLoading ??= (async () => {
    try {
      const before = c.devices?.list ?? null;
      const list = await listDevices();
      c.devices = { at: Date.now(), list };
      if (before) listChanged(c, before, list);
      return list;
    } finally {
      c.devicesLoading = undefined;
    }
  })();
  return c.devicesLoading;
}

/** Everything about a light that the page draws from the list: who it is, its name and what it can do. */
function listedAs(d: GoveeDevice): string {
  return JSON.stringify([d.device, d.sku, d.name, Object.keys(d.capabilities).sort(), rangeOf(d, "colorTemperatureK")]);
}

/**
 * Govee's list came back: when it isn't the one Hearth had (a light added in
 * the Govee app, removed, renamed, or in another place in the list, which is
 * the order of the rooms), forget what was known about lights that are gone
 * and stamp `lights`, so every screen reads the lights again with its next
 * timers poll instead of showing the old house until something else changes.
 */
function listChanged(c: Cache, before: GoveeDevice[], after: GoveeDevice[]): void {
  if (before.length === after.length && before.every((d, i) => listedAs(d) === listedAs(after[i]))) return;
  const was = new Map(before.map((d) => [d.device, d]));
  const now = new Set(after.map((d) => d.device));
  const added = after.filter((d) => !was.has(d.device)).map((d) => d.name);
  const removed = before.filter((d) => !now.has(d.device));
  const renamed = after.flatMap((d) => {
    const old = was.get(d.device);
    return old && old.name !== d.name ? [`${old.name} is now ${d.name}`] : [];
  });
  for (const d of removed) {
    c.states.delete(d.device);
    c.failed?.delete(d.device);
    c.changes?.delete(d.device);
  }
  const parts = [
    added.length ? `added ${added.join(", ")}` : "",
    removed.length ? `removed ${removed.map((d) => d.name).join(", ")}` : "",
    renamed.length ? `renamed ${renamed.join(", ")}` : "",
  ].filter(Boolean);
  console.log(`[lights] Govee's list changed: ${parts.join("; ") || "the order, or what a light can do"} (${after.length} lights)`);
  noteChanged(["lights"]);
}

async function stateOf(d: GoveeDevice): Promise<GoveeState> {
  if (lightsMockOn()) return mockState(d);
  const c = cache();
  const hit = c.states.get(d.device);
  if (hit && Date.now() - hit.at < STATE_TTL_MS) return hit.state;
  const changesBefore = c.changes?.get(d.device) ?? 0;
  try {
    const state = await readState(d);
    // Changed while this read was on its way: what the change set is newer.
    if ((c.changes?.get(d.device) ?? 0) !== changesBefore) return c.states.get(d.device)?.state ?? state;
    c.states.set(d.device, { at: Date.now(), state });
    c.failed?.delete(d.device);
    return state;
  } catch (e) {
    // One light that won't answer shouldn't blank the page: show its last
    // known state if there is one, else call it offline.
    console.error("[lights] state failed for one light:", e instanceof Error ? e.message : e);
    (c.failed ??= new Map()).set(d.device, Date.now());
    return c.states.get(d.device)?.state ?? { online: false };
  }
}

/** What Hearth now believes about a light it has just changed. */
function believe(c: Cache, d: GoveeDevice, apply: (s: GoveeState) => GoveeState): void {
  c.states.set(d.device, { at: Date.now(), state: apply(c.states.get(d.device)?.state ?? {}) });
  (c.changes ??= new Map()).set(d.device, (c.changes.get(d.device) ?? 0) + 1);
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
  const states = await each(list, stateOf, READS_AT_ONCE);
  return list.map((d, i) => view(d, states[i]));
}

/**
 * A full read for the screens, shared: the page, the bar's switch on a fresh
 * start and a second screen asking at the same moment get one read, not one
 * each. Safe to join after a change, because `stateOf` hands back what a
 * change set over a read that began before it. Not for
 * `lightsChangedElsewhere`, which must read after the change it was told of.
 */
function sharedSnapshot(): Promise<LightView[]> {
  const c = cache();
  c.reading ??= (async () => {
    try {
      return await snapshot();
    } finally {
      c.reading = undefined;
    }
  })();
  return c.reading;
}

function goveeFail(e: unknown, what: string): ActionResult {
  if (e instanceof GoveeError) return fail(e.message, e.status);
  console.error(`[lights] ${what} failed:`, e instanceof Error ? e.message : e);
  return fail("Couldn't reach Govee just now.", 502);
}

/**
 * Every light as Hearth last knew it, without asking Govee unless a light has
 * never been read. Knowledge older than KNOWN_TTL_MS is refreshed in the
 * background for the next caller.
 */
async function knownSnapshot(): Promise<LightView[]> {
  const list = await devices();
  if (lightsMockOn()) return snapshot();
  const c = cache();
  // When each light was last looked at, whether or not it answered.
  const lookedAt = (d: GoveeDevice) => Math.max(c.states.get(d.device)?.at ?? 0, c.failed?.get(d.device) ?? 0);
  if (list.some((d) => lookedAt(d) === 0)) return sharedSnapshot();
  const oldest = Math.min(...list.map(lookedAt));
  if (Date.now() - oldest > KNOWN_TTL_MS && !c.refreshing) {
    c.refreshing = true;
    void sharedSnapshot()
      .catch((e) => console.error("[lights] background read failed:", e instanceof Error ? e.message : e))
      .finally(() => {
        c.refreshing = false;
      });
  }
  return list.map((d) => view(d, c.states.get(d.device)?.state ?? { online: false }));
}

/** How long after a change made elsewhere before Govee's own answer shows it. */
const ELSEWHERE_SETTLE_MS = 1500;

/**
 * The lights were changed by something other than Hearth: Penelope, whose
 * bridge talks to Govee itself. Read every light again, so the bar's switch
 * and the Lights page stop showing what was true before she was asked (after
 * "Penelope, lights off" the switch read "All off" for up to ten minutes,
 * 2026-12-13). Resolves once the read is done, for the caller to tell the
 * screens. Several changes close together are one read: each call puts the
 * read off, and a call during the read has it done once more.
 */
export async function lightsChangedElsewhere(): Promise<void> {
  if (!configured()) return;
  const c = cache();
  // A mode Hearth set is no longer what the house is doing.
  c.mode = null;
  c.elsewhereAt = Date.now();
  c.elsewhere ??= (async () => {
    try {
      for (;;) {
        const asked = c.elsewhereAt ?? 0;
        const wait = asked + ELSEWHERE_SETTLE_MS - Date.now();
        if (wait > 0) {
          await new Promise((resolve) => setTimeout(resolve, wait));
          continue;
        }
        // Known, but old: `stateOf` reads each one again.
        for (const [id, hit] of c.states) c.states.set(id, { at: 1, state: hit.state });
        await snapshot().catch((e) => console.error("[lights] read after a change elsewhere failed:", e instanceof Error ? e.message : e));
        if ((c.elsewhereAt ?? 0) === asked) return;
      }
    } finally {
      c.elsewhere = undefined;
    }
  })();
  await c.elsewhere;
}

/**
 * GET /api/lights : every light with what it is doing now. `cached` (the bar's
 * whole-house switch) answers from what Hearth last knew; see knownSnapshot.
 */
export async function getLights(opts: { cached?: boolean } = {}): Promise<ActionResult> {
  if (!configured()) return ok(NOT_SET);
  try {
    // A Lights page is open: look for new lights more often (behind this read).
    if (!opts.cached) checkDevices(cache(), DEVICES_PAGE_TTL_MS);
    const lights = opts.cached ? await knownSnapshot() : await sharedSnapshot();
    return ok({ configured: true, lights, mode: cache().mode ?? null } satisfies LightsPayload);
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
  c.mode = null;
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
        believe(c, d, (s) => change.apply(s, value));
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
    return ok({ configured: true, lights, failed, mode: null } satisfies LightsChangeResult);
  } catch (e) {
    return goveeFail(e, "list");
  }
}

// ── Modes, all on/off and the whole-house switch ────────────────────────────

/** The scene the dance party asks each light for, best first. */
const PARTY_SCENES = ["dance party", "party", "disco"];
/** Bright colors for a light that has colors but no party scene. */
const PARTY_COLORS: [number, number, number][] = [
  [255, 0, 140],
  [140, 0, 255],
  [0, 200, 255],
  [255, 140, 0],
];

/** One call to Govee for one light, and what Hearth then believes about it. */
interface Step {
  capability: string;
  instance: string;
  value: number | Record<string, unknown>;
  apply: (s: GoveeState) => GoveeState;
}

const power = (on: boolean): Step => ({
  capability: CAP.onOff,
  instance: "powerSwitch",
  value: on ? 1 : 0,
  apply: (s) => ({ ...s, on }),
});
const level = (v: number): Step => ({
  capability: CAP.range,
  instance: "brightness",
  value: v,
  apply: (s) => ({ ...s, brightness: v, on: true }),
});
const white = (d: GoveeDevice, kelvin: number): Step => {
  const [lo, hi] = rangeOf(d, "colorTemperatureK") ?? [2000, 9000];
  const v = Math.round(Math.min(Math.max(kelvin, lo), hi));
  return { capability: CAP.color, instance: "colorTemperatureK", value: v, apply: (s) => ({ ...s, kelvin: v, rgb: undefined, on: true }) };
};
const color = ([r, gr, b]: [number, number, number]): Step => ({
  capability: CAP.color,
  instance: "colorRgb",
  value: (r << 16) | (gr << 8) | b,
  apply: (s) => ({ ...s, rgb: [r, gr, b], kelvin: undefined, on: true }),
});

/** The model's scene for the dance party, looked up once per model. */
async function partyScene(d: GoveeDevice): Promise<GoveeScene | null> {
  if (!("lightScene" in d.capabilities)) return null;
  const c = cache();
  if (!c.scenes) c.scenes = new Map();
  let scenes = c.scenes.get(d.sku);
  if (!scenes) {
    scenes = lightsMockOn() ? mockScenes() : await listScenes(d);
    c.scenes.set(d.sku, scenes);
  }
  for (const want of PARTY_SCENES) {
    const hit = scenes.find((sc) => sc.name.trim().toLowerCase() === want);
    if (hit) return hit;
  }
  return scenes.find((sc) => sc.name.toLowerCase().includes("party")) ?? null;
}

/** The calls that put one light into `action` (`setup`: what the mode does). Empty: leave it as it is. */
async function stepsFor(d: GoveeDevice, action: LightAction, setup: ModeSetup | null, index: number): Promise<Step[]> {
  const caps = d.capabilities;
  if (action === "on" || action === "off" || !setup) return [power(action !== "off")];
  const plug = !("brightness" in caps) && !("colorRgb" in caps) && !("colorTemperatureK" in caps);
  const want = settingFor(setup, { id: d.device, plug });
  if (want.power === "leave") return [];
  if (want.power === "off") return [power(false)];
  const steps: Step[] = [power(true)];
  if (plug) return steps;
  if (action !== "party") {
    if ("brightness" in caps) steps.push(level(want.brightness));
    if (want.rgb && "colorRgb" in caps) steps.push(color(want.rgb));
    else if (want.kelvin && "colorTemperatureK" in caps) steps.push(white(d, want.kelvin));
    return steps;
  }
  const scene = await partyScene(d).catch(() => null);
  if (scene) {
    steps.push({
      capability: CAP.scene,
      instance: "lightScene",
      value: scene.value,
      apply: (s) => ({ ...s, on: true, rgb: undefined, kelvin: undefined }),
    });
  } else if ("colorRgb" in caps) {
    if ("brightness" in caps) steps.push(level(100));
    steps.push(color(PARTY_COLORS[index % PARTY_COLORS.length]));
  }
  return steps;
}

/**
 * Put the lights of `rooms` (every light for "all") into `action`, or with
 * "toggle" switch them all off when any is on and all on when none is.
 * Shared by POST /api/lights/mode and the schedules.
 */
export async function runLightAction(action: LightAction | "toggle", rooms: string[] | "all" = "all"): Promise<ActionResult> {
  if (!configured()) return fail("The lights aren't set up.", 503);
  let list: GoveeDevice[];
  try {
    list = await devices();
  } catch (e) {
    return goveeFail(e, "list");
  }
  const wanted = rooms === "all" ? null : new Set(rooms.map((r) => r.trim().toLowerCase()));
  const inRooms = wanted ? list.filter((d) => wanted.has(roomOf(d.name).toLowerCase())) : list;
  if (inRooms.length === 0) return fail("There are no lights in those rooms.", 404);
  // A light last seen offline (switched off at the wall) is left out rather than reported as a failure.
  const c0 = cache();
  const known = (d: GoveeDevice) => (lightsMockOn() ? mockState(d) : c0.states.get(d.device)?.state);
  const targets = inRooms.filter((d) => known(d)?.online !== false);
  if (targets.length === 0) return fail("Those lights are offline.", 409);

  let chosen: LightAction;
  if (action === "toggle") {
    const states = await each(targets, stateOf, READS_AT_ONCE);
    chosen = states.some((s) => s.online !== false && s.on === true) ? "off" : "on";
  } else {
    chosen = action;
  }

  const setup = chosen === "on" || chosen === "off" ? null : (await readModeSetups())[chosen];
  const c = cache();
  const failed: LightsChangeResult["failed"] = [];
  await each(
    targets.map((d, i) => [d, i] as const),
    async ([d, i]) => {
      try {
        for (const step of await stepsFor(d, chosen, setup, i)) {
          if (lightsMockOn()) {
            try {
              mockControl(d, step.instance, step.value);
            } catch {
              throw new GoveeError("That light is offline.");
            }
          } else {
            await control(d, step.capability, step.instance, step.value);
            believe(c, d, step.apply);
          }
        }
      } catch (e) {
        failed.push({ id: d.device, name: d.name, error: e instanceof GoveeError ? e.message : "Govee didn't answer." });
      }
    },
  );
  c.mode = chosen === "on" || chosen === "off" ? null : { mode: chosen, rooms };
  console.log(`[lights] ${action === "toggle" ? `toggle → ${chosen}` : chosen} for ${rooms === "all" ? "every room" : rooms.join(", ")}${failed.length ? ` (${failed.length} failed)` : ""}`);
  if (failed.length === targets.length && failed.every((f) => f.error.startsWith("Govee says the lights were changed too often"))) {
    return fail(failed[0].error, 429);
  }
  try {
    const lights = await knownSnapshot();
    return ok({ configured: true, lights, failed, mode: c.mode, done: chosen } satisfies LightsChangeResult);
  } catch (e) {
    return goveeFail(e, "list");
  }
}

/** POST /api/lights/mode : `{action, rooms?}` (see LightsModeRequest). */
export async function setLightsMode(body: unknown): Promise<ActionResult> {
  if (typeof body !== "object" || body === null) return fail("Send the action as JSON.");
  const { action, rooms } = body as Record<string, unknown>;
  if (action !== "toggle" && !isLightAction(action)) return fail("action is one of on, off, work, relax, bedtime, party or toggle.");
  let where: string[] | "all" = "all";
  if (rooms !== undefined && rooms !== "all") {
    if (!Array.isArray(rooms) || rooms.length === 0 || rooms.length > 30 || !rooms.every((r) => typeof r === "string" && r.length <= 80)) {
      return fail('rooms is "all" or a list of room names.');
    }
    where = rooms as string[];
  }
  return runLightAction(action, where);
}

/**
 * PUT /api/lights/modes : `{mode, setup}`, `setup` null for the usual one. The
 * lights don't move: the new setup is used the next time the mode is. So a
 * house that was put in this mode before no longer counts as being in it.
 */
export async function saveLightMode(body: unknown): Promise<ActionResult> {
  const saved = await storeLightMode(body);
  if (!("mode" in saved)) return saved;
  const c = cache();
  if (c.mode?.mode === saved.mode) c.mode = null;
  console.log(`[lights] ${saved.mode} mode changed`);
  return saved.result;
}
