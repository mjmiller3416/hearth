// The room's volume: one level, set mostly with the puck's dial. Shared by the
// server, the screens and (in shape) the bridge's ember_bridge/volume.py.
// Client-safe.
//
// Every sound comes out of the wall tablet's Bluetooth speaker. The tablet's
// own media volume is the only real knob, and only the bridge can turn it
// (Fully Kiosk's Remote Admin on the home network). So:
//  - MASTER is the tablet's level: the puck's dial, "Penelope, louder", the
//    slider in Settings and the day/night schedule all set it, and the puck's
//    ring shows it (Mitchell, 2026-12-13: "the main source of volume control
//    should be the puck, with additional settings on the settings page").
//  - The one exception is `alarm`, "Timers never quieter than": while a timer
//    rings, the bridge holds the tablet at least that loud (`hardware` above
//    the master) and puts the master back after. Meanwhile each screen turns
//    its other sounds down to the master in the page (`gainFor`).
// Until that evening there were fixed levels for music and Penelope's voice
// too; they held the tablet up for good, so the dial moved only a pretend
// level and the music ignored it. Don't bring them back.

/** The kinds of sound a screen plays (each turned down in the page by `gainFor`). */
export type SoundKind = "chime" | "voice" | "music";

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
  /** A ringing timer is never quieter than this (0 to 100), or null to follow the master. */
  alarm: number | null;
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
  /** The bridge can reach the tablet's volume (it has asked within the last minute and a half). */
  connected: boolean;
  settings: VolumeSettings;
  levels: VolumeLevels;
  /** Which part of the schedule it is now, when the schedule is on. */
  period: "day" | "night" | null;
}

/** What every screen gets with its timers poll: enough to play each sound at its level. */
export interface ScreenVolume {
  master: number | null;
  hardware: number | null;
  /** "Timers never quieter than" (null: off). The screen knows itself when a timer rings. */
  alarm: number | null;
}

export const DEFAULT_VOLUME_SETTINGS: VolumeSettings = {
  schedule: { enabled: false, day: 60, night: 25, dayAt: "07:00", nightAt: "21:00" },
  alarm: null,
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
 * the master while the tablet sits at `hardware`. While a timer rings on this
 * screen (`ringing`) and a timer level is set, the tablet is (or is about to
 * be) at least that loud: the chime plays at the louder of the master and
 * `alarm`, everything else at the master, without waiting for the next poll
 * to report the tablet's new level. 1 when nothing is known.
 */
export function gainFor(kind: SoundKind, volume: ScreenVolume | null, ringing = false): number {
  if (!volume || volume.hardware == null || volume.master == null) return 1;
  const boosted = ringing && volume.alarm != null;
  const hardware = boosted ? Math.max(volume.hardware, volume.master, volume.alarm ?? 0) : volume.hardware;
  const wanted = boosted && kind === "chime" ? Math.max(volume.master, volume.alarm ?? 0) : volume.master;
  if (wanted >= hardware) return 1;
  if (wanted <= 0) return 0;
  return Math.min(1, Math.pow(10, (levelDb(wanted) - levelDb(hardware)) / 20));
}
