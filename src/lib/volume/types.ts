// The room's volume (the family's ask, 2026-12-13): one master level, a
// day/night schedule for it, and an optional fixed level for each kind of
// sound. Shared by the server, the screens and (in shape) the bridge's
// ember_bridge/volume.py. Client-safe.
//
// Every sound comes out of the wall tablet's Bluetooth speaker. The tablet's
// own media volume is the only real knob, and only the bridge can turn it
// (Fully Kiosk's Remote Admin on the home network). So:
//  - MASTER is the level the family sets: the puck's dial, "Penelope, louder",
//    the slider in Settings, and the schedule all move it.
//  - The tablet is set to the louder of the master and every fixed level
//    (`hardware`), so a fixed level can be louder than the master.
//  - Each screen then plays each kind of sound at its own level by turning it
//    down from `hardware` in the page (`gainFor`).

/** The kinds of sound that can have a fixed level. */
export type SoundKind = "chime" | "voice" | "music";

export const SOUND_KINDS: readonly SoundKind[] = ["chime", "voice", "music"];

export const SOUND_LABELS: Record<SoundKind, string> = {
  chime: "Timers and chimes",
  voice: "Penelope's voice",
  music: "Music",
};

export interface VolumeSchedule {
  enabled: boolean;
  /** Master level (0 to 100) from `dayAt`. */
  day: number;
  /** Master level (0 to 100) from `nightAt`. */
  night: number;
  /** "HH:MM", household time. */
  dayAt: string;
  nightAt: string;
}

export interface VolumeSettings {
  schedule: VolumeSchedule;
  /** A fixed level (0 to 100) per kind of sound, or null to follow the master. */
  fixed: Record<SoundKind, number | null>;
}

/** What the bridge last reported about the tablet. Null fields: never reported. */
export interface VolumeLevels {
  master: number | null;
  hardware: number | null;
  /** When it was reported (ISO). */
  at: string | null;
}

/** GET /api/volume. */
export interface VolumePayload {
  /** The bridge can reach the tablet's volume (it has reported within a few minutes). */
  connected: boolean;
  settings: VolumeSettings;
  levels: VolumeLevels;
  /** Which part of the schedule it is now, when the schedule is on. */
  period: "day" | "night" | null;
}

/** What every screen gets with its timers poll: enough to play each sound at its level. */
export interface ScreenVolume {
  fixed: VolumeSettings["fixed"];
  master: number | null;
  hardware: number | null;
}

export const DEFAULT_VOLUME_SETTINGS: VolumeSettings = {
  schedule: { enabled: false, day: 60, night: 25, dayAt: "07:00", nightAt: "21:00" },
  fixed: { chime: null, voice: null, music: null },
};

/**
 * Android's default media volume curve (AudioPolicy's DEFAULT_MEDIA_VOLUME_CURVE),
 * as decibels for a level 0 to 100. Levels are perceptual: half the slider is
 * not half the amplitude.
 */
export function levelDb(level: number): number {
  const p = Math.max(0, Math.min(100, level));
  if (p <= 0) return -96;
  const points: [number, number][] = [
    [1, -58],
    [20, -40],
    [60, -17],
    [100, 0],
  ];
  if (p <= points[0][0]) return points[0][1];
  for (let i = 1; i < points.length; i++) {
    const [x1, y1] = points[i];
    const [x0, y0] = points[i - 1];
    if (p <= x1) return y0 + ((p - x0) / (x1 - x0)) * (y1 - y0);
  }
  return 0;
}

/**
 * How much a screen turns one kind of sound down (0 to 1) so it is heard at
 * its own level while the tablet sits at `hardware`. 1 when nothing is known.
 */
export function gainFor(kind: SoundKind, volume: ScreenVolume | null): number {
  if (!volume || volume.hardware == null || volume.master == null) return 1;
  const wanted = volume.fixed[kind] ?? volume.master;
  if (wanted >= volume.hardware) return 1;
  if (wanted <= 0) return 0;
  return Math.min(1, Math.pow(10, (levelDb(wanted) - levelDb(volume.hardware)) / 20));
}

/** The loudest fixed level (0 when none): the tablet never goes below it. */
export function fixedFloor(fixed: VolumeSettings["fixed"]): number {
  return Math.max(0, ...SOUND_KINDS.map((k) => fixed[k] ?? 0));
}
