import { goveeBaseUrl, goveeKey } from "./config";

// Govee's developer API (the same one the Ember bridge uses). SERVER-ONLY.
//
// Checked against Govee's reference on 2026-12-08 (developer.govee.com), and
// against the household's own account the same night:
//
//   GET  /router/api/v1/user/devices   every device: sku, device (id), deviceName,
//                                      type, capabilities (with their ranges)
//   POST /router/api/v1/device/state   {requestId, payload: {sku, device}}
//   POST /router/api/v1/device/control {requestId, payload: {sku, device,
//                                      capability: {type, instance, value}}}
//
// Header `Govee-API-Key`. Limits: the device list 30 a minute per account;
// control 2 a second per light; state 30 a minute per light. Past them, 429.
// The key never leaves the server.

const TIMEOUT_MS = 10_000;

const DEVICES_PATH = "/router/api/v1/user/devices";
const STATE_PATH = "/router/api/v1/device/state";
const CONTROL_PATH = "/router/api/v1/device/control";
const LIGHT_TYPE = "devices.types.light";

export const CAP = {
  onOff: "devices.capabilities.on_off",
  range: "devices.capabilities.range",
  color: "devices.capabilities.color_setting",
} as const;

/** Something to tell the person, in words (shown on the page as it is). */
export class GoveeError extends Error {
  constructor(
    message: string,
    readonly status = 502,
  ) {
    super(message);
    this.name = "GoveeError";
  }
}

/** One light as Govee's device list describes it. */
export interface GoveeDevice {
  sku: string;
  device: string;
  name: string;
  /** capability instance → its parameters (ranges, options). */
  capabilities: Record<string, Record<string, unknown>>;
}

/** What Govee reports a light is doing right now. */
export interface GoveeState {
  online?: boolean;
  on?: boolean;
  brightness?: number;
  rgb?: [number, number, number];
  kelvin?: number;
}

interface GoveeBody {
  code?: number;
  msg?: string;
  message?: string;
  data?: unknown;
  payload?: { capabilities?: unknown };
}

async function send(path: string, init: { method: "GET" | "POST"; body?: unknown }): Promise<GoveeBody> {
  const key = goveeKey();
  if (!key) throw new GoveeError("The lights aren't set up.", 503);
  let res: Response;
  try {
    res = await fetch(goveeBaseUrl() + path, {
      method: init.method,
      headers: { "Govee-API-Key": key, "content-type": "application/json" },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (e) {
    console.error("[lights] Govee unreachable:", e instanceof Error ? `${e.name}: ${e.message}` : e);
    throw new GoveeError("Couldn't reach Govee just now.");
  }
  if (res.status === 429) throw new GoveeError("Govee says the lights were changed too often. Try again in a minute.", 429);
  if (res.status === 401 || res.status === 403) {
    console.error("[lights] Govee refused the API key:", res.status);
    throw new GoveeError("Govee refused Hearth's key for the lights.", 502);
  }
  let body: GoveeBody | null = null;
  try {
    body = (await res.json()) as GoveeBody;
  } catch {
    body = null;
  }
  const code = typeof body?.code === "number" ? body.code : null;
  if (!res.ok || (code !== null && code !== 200)) {
    const detail = body?.msg || body?.message;
    console.error("[lights] Govee refused:", res.status, code, detail ?? "");
    throw new GoveeError(`Govee refused that${detail ? `: ${String(detail).slice(0, 120)}` : ""}.`);
  }
  return body ?? {};
}

/** The account's lights. Other kinds of Govee device are left out. */
export async function listDevices(): Promise<GoveeDevice[]> {
  const body = await send(DEVICES_PATH, { method: "GET" });
  const out: GoveeDevice[] = [];
  for (const item of Array.isArray(body.data) ? body.data : []) {
    if (!item || typeof item !== "object") continue;
    const d = item as Record<string, unknown>;
    if (typeof d.sku !== "string" || typeof d.device !== "string") continue;
    const capabilities: GoveeDevice["capabilities"] = {};
    for (const cap of Array.isArray(d.capabilities) ? d.capabilities : []) {
      const c = cap as Record<string, unknown>;
      if (typeof c?.instance !== "string") continue;
      capabilities[c.instance] =
        c.parameters && typeof c.parameters === "object" ? (c.parameters as Record<string, unknown>) : {};
    }
    // A device with no type counts as a light when it has a light's controls.
    const isLight =
      d.type === LIGHT_TYPE || (d.type == null && ("brightness" in capabilities || "colorRgb" in capabilities));
    if (!isLight || !("powerSwitch" in capabilities)) continue;
    const name = typeof d.deviceName === "string" && d.deviceName.trim() ? d.deviceName.trim() : d.sku;
    out.push({ sku: d.sku, device: d.device, name, capabilities });
  }
  return out;
}

/** The [min, max] Govee gives for one control, or null when the light doesn't have it. */
export function rangeOf(device: GoveeDevice, instance: string): [number, number] | null {
  const params = device.capabilities[instance];
  if (!params) return null;
  const range = params.range as { min?: unknown; max?: unknown } | undefined;
  if (range && typeof range.min === "number" && typeof range.max === "number") return [range.min, range.max];
  return null;
}

/** One light's current state. */
export async function readState(device: GoveeDevice): Promise<GoveeState> {
  const body = await send(STATE_PATH, {
    method: "POST",
    body: { requestId: crypto.randomUUID(), payload: { sku: device.sku, device: device.device } },
  });
  const state: GoveeState = {};
  const caps = Array.isArray(body.payload?.capabilities) ? body.payload.capabilities : [];
  for (const cap of caps) {
    const c = cap as { instance?: unknown; state?: { value?: unknown } };
    const value = c?.state?.value;
    // Govee: an empty value means this control can't be read back.
    if (value === "" || value === null || value === undefined) continue;
    switch (c.instance) {
      case "online":
        state.online = Boolean(value);
        break;
      case "powerSwitch":
        state.on = value === 1;
        break;
      case "brightness":
        if (typeof value === "number") state.brightness = Math.round(value);
        break;
      case "colorRgb":
        if (typeof value === "number") state.rgb = [(value >> 16) & 255, (value >> 8) & 255, value & 255];
        break;
      case "colorTemperatureK":
        if (typeof value === "number" && value > 0) state.kelvin = Math.round(value);
        break;
    }
  }
  return state;
}

/** Change one thing on one light. */
export async function control(
  device: GoveeDevice,
  capability: string,
  instance: string,
  value: number,
): Promise<void> {
  await send(CONTROL_PATH, {
    method: "POST",
    body: {
      requestId: crypto.randomUUID(),
      payload: { sku: device.sku, device: device.device, capability: { type: capability, instance, value } },
    },
  });
}
