import type { GoveeDevice, GoveeState } from "./client";

// Pretend lights for development (HEARTH_LIGHTS_MOCK=1). Unlike the other
// mocks these keep their changes, in process memory, so the page can be tried
// end to end: switch a light off and it stays off until the server restarts.
// Names follow the household's real Govee lights (2026-12-08), one offline.

const RANGE = (min: number, max: number) => ({ range: { min, max } });

function device(device: string, name: string, sku: string, kelvin: [number, number]): GoveeDevice {
  return {
    sku,
    device,
    name,
    capabilities: {
      powerSwitch: {},
      brightness: RANGE(1, 100),
      colorRgb: RANGE(0, 16777215),
      colorTemperatureK: RANGE(kelvin[0], kelvin[1]),
    },
  };
}

const DEVICES: GoveeDevice[] = [
  device("AA:00:00:00:00:00:00:01", "Living room light", "H16B0", [1000, 10000]),
  device("AA:00:00:00:00:00:00:02", "Dining Room 1", "H600B", [2700, 6500]),
  device("AA:00:00:00:00:00:00:03", "Dining Room 2", "H600B", [2700, 6500]),
  device("AA:00:00:00:00:00:00:04", "Hallway", "H6008", [2000, 9000]),
  device("AA:00:00:00:00:00:00:05", "Master Bedroom 1", "H6008", [2000, 9000]),
  device("AA:00:00:00:00:00:00:06", "Master Bedroom 2", "H6008", [2000, 9000]),
  device("AA:00:00:00:00:00:00:07", "Master Bedroom 3", "H6008", [2000, 9000]),
  device("AA:00:00:00:00:00:00:08", "Bathroom", "H6008", [2000, 9000]),
];

const store = globalThis as unknown as { __hearthMockLights?: Map<string, GoveeState> };

function states(): Map<string, GoveeState> {
  if (!store.__hearthMockLights) {
    store.__hearthMockLights = new Map(
      DEVICES.map((d, i) => [
        d.device,
        {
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

export function mockDevices(): GoveeDevice[] {
  return DEVICES;
}

export function mockState(d: GoveeDevice): GoveeState {
  return { ...(states().get(d.device) ?? { online: false }) };
}

/** Apply a change the way Govee does: a color clears the white and the other way round. */
export function mockControl(d: GoveeDevice, instance: string, value: number): void {
  const s = { ...(states().get(d.device) ?? {}) };
  if (s.online === false) throw new Error("offline");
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
