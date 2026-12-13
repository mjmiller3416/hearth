import { devicesFrom, type GoveeDevice, type GoveeState } from "./client";

// Pretend lights for development (HEARTH_LIGHTS_MOCK=1). Unlike the other
// mocks these keep their changes, in process memory, so the page can be tried
// end to end: switch a light off and it stays off until the server restarts.
// Names follow the household's real Govee devices (2026-12-13), one offline.
// They are written the way Govee's device list gives them and go through the
// same filter as the real list (`devicesFrom`): the Christmas lights are on a
// plug and count as a light, the fish tank's plug doesn't.

const RANGE = (min: number, max: number) => ({ range: { min, max, precision: 1 } });
const cap = (instance: string, parameters: object = {}) => ({ instance, parameters });

function light(device: string, deviceName: string, sku: string, kelvin: [number, number]) {
  return {
    sku,
    device,
    deviceName,
    type: "devices.types.light",
    capabilities: [
      cap("powerSwitch"),
      cap("brightness", RANGE(1, 100)),
      cap("colorRgb", RANGE(0, 16777215)),
      cap("colorTemperatureK", RANGE(kelvin[0], kelvin[1])),
      cap("lightScene"),
    ],
  };
}

function plug(device: string, deviceName: string) {
  return { sku: "H5083", device, deviceName, type: "devices.types.socket", capabilities: [cap("powerSwitch")] };
}

const DEVICES: GoveeDevice[] = devicesFrom([
  light("AA:00:00:00:00:00:00:01", "Living room light", "H16B0", [1000, 10000]),
  light("AA:00:00:00:00:00:00:02", "Dining Room 1", "H600B", [2700, 6500]),
  light("AA:00:00:00:00:00:00:03", "Dining Room 2", "H600B", [2700, 6500]),
  light("AA:00:00:00:00:00:00:04", "Hallway", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:05", "Master Bedroom 1", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:06", "Master Bedroom 2", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:07", "Master Bedroom 3", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:08", "Bathroom", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:11", "Bathroom Vanity 1", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:12", "Bathroom Vanity 2", "H6008", [2000, 9000]),
  light("AA:00:00:00:00:00:00:13", "Bathroom Vanity 3", "H6008", [2000, 9000]),
  plug("AA:00:00:00:00:00:00:09", "Christmas Lights"),
  plug("AA:00:00:00:00:00:00:10", "Fish Tank"),
]);

const store = globalThis as unknown as { __hearthMockLights?: Map<string, GoveeState> };

function states(): Map<string, GoveeState> {
  if (!store.__hearthMockLights) {
    store.__hearthMockLights = new Map(
      DEVICES.map((d, i): [string, GoveeState] => [
        d.device,
        // A plug reports whether it is on, and nothing else.
        !("brightness" in d.capabilities)
          ? { online: true, on: true }
          : {
              online: d.name !== "Hallway",
              on: i % 3 !== 2,
              brightness: 40 + ((i * 17) % 60),
              ...(i === 0 ? { rgb: [255, 120, 0] as [number, number, number] } : { kelvin: 2700 + i * 300 }),
            },
      ]),
    );
  }
  return store.__hearthMockLights;
}

/** Every mock bulb has the scene the dance party uses. */
export function mockScenes(): { name: string; value: Record<string, unknown> }[] {
  return [
    { name: "Party", value: { id: 1, paramId: 1 } },
    { name: "Dance Party", value: { id: 2, paramId: 2 } },
  ];
}

export function mockDevices(): GoveeDevice[] {
  return DEVICES;
}

export function mockState(d: GoveeDevice): GoveeState {
  return { ...(states().get(d.device) ?? { online: false }) };
}

/** Apply a change the way Govee does: a color clears the white and the other way round. */
export function mockControl(d: GoveeDevice, instance: string, value: number | Record<string, unknown>): void {
  const s = { ...(states().get(d.device) ?? {}) };
  if (s.online === false) throw new Error("offline");
  if (instance === "lightScene") {
    // A scene shows as on, with no single color or white.
    s.on = true;
    delete s.rgb;
    delete s.kelvin;
    states().set(d.device, s);
    return;
  }
  if (typeof value !== "number") throw new Error("bad value");
  if (instance === "powerSwitch") s.on = value === 1;
  if (instance === "brightness") s.brightness = value;
  if (instance === "colorRgb") {
    s.rgb = [(value >> 16) & 255, (value >> 8) & 255, value & 255];
    delete s.kelvin;
  }
  if (instance === "colorTemperatureK") {
    s.kelvin = value;
    delete s.rgb;
  }
  states().set(d.device, s);
}
