"use client";

import { useRef, useState } from "react";
import { Volume1 } from "lucide-react";
import { Toggle } from "@/components/ui/Button";
import { useVolume } from "@/hooks/useHub";
import { clockLabel } from "@/lib/govee/types";
import type { VolumeSchedule } from "@/lib/volume/types";

// Settings → Sound & music → Volume (2026-12-13): the room's one level, which the puck's dial
// is the main control for ("Penelope, louder" and this slider move it too), a
// day and a night level for it, and how loud a ringing timer is at least. The
// rules are in src/lib/volume/ (types.ts says why there are no other fixed
// levels).

/** Every half hour, for the schedule's two start times. */
const TIMES = Array.from({ length: 48 }, (_, i) => `${String(Math.floor(i / 2)).padStart(2, "0")}:${i % 2 ? "30" : "00"}`);

export function VolumeSettings() {
  const { volume, state, save, setMaster, error } = useVolume();
  if (!volume) {
    return <p className="text-body text-fg-soft">{state.error ? "Couldn't read the volume settings just now." : "Loading…"}</p>;
  }
  const { settings, levels, connected } = volume;
  const schedule = settings.schedule;
  const saveSchedule = (patch: Partial<VolumeSchedule>) => void save({ schedule: patch });

  return (
    <div className="space-y-4">
      <section className="page-keep space-y-1">
        <p className="text-body font-semibold text-fg">Room volume</p>
        <Level
          label="Room volume"
          value={levels.master}
          disabled={!connected}
          onCommit={(v) => void setMaster(v)}
        />
        <p className="text-small text-fg-faint">
          {connected
            ? "Everything in the room plays at this level. The puck's dial turns it too."
            : "The home server isn't connected to the wall's volume right now, so it can't be changed from here."}
        </p>
      </section>

      <section className="page-keep space-y-3 border-t border-line pt-4">
        <div className="flex items-center justify-between gap-3">
          <p className="text-body font-semibold text-fg">Daytime and night time</p>
          <Toggle on={schedule.enabled} onChange={(on) => saveSchedule({ enabled: on })} label="Change the volume on a schedule" />
        </div>
        {schedule.enabled ? (
          <>
            <ScheduleRow
              name="Daytime"
              at={schedule.dayAt}
              level={schedule.day}
              onAt={(dayAt) => saveSchedule({ dayAt })}
              onLevel={(day) => saveSchedule({ day })}
            />
            <ScheduleRow
              name="Night time"
              at={schedule.nightAt}
              level={schedule.night}
              onAt={(nightAt) => saveSchedule({ nightAt })}
              onLevel={(night) => saveSchedule({ night })}
            />
            <p className="text-small text-fg-faint">Sets the room&rsquo;s level at each time. The dial still turns it in between.</p>
          </>
        ) : (
          <p className="text-small text-fg-faint">Off: the volume stays where the dial leaves it.</p>
        )}
      </section>

      <section className="page-keep border-t border-line pt-4">
        <AlarmRow value={settings.alarm} master={levels.master} onChange={(alarm) => void save({ alarm })} />
      </section>

      {error ? (
        <p role="alert" className="text-small font-semibold text-bad">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function ScheduleRow({
  name,
  at,
  level,
  onAt,
  onLevel,
}: {
  name: string;
  at: string;
  level: number;
  onAt: (at: string) => void;
  onLevel: (level: number) => void;
}) {
  return (
    <div className="flex flex-col gap-1 wide:flex-row wide:items-center wide:gap-3">
      <label className="flex shrink-0 items-center gap-2 text-body text-fg">
        <span className="w-24">{name}</span>
        <select
          value={at}
          onChange={(e) => onAt(e.target.value)}
          className="rounded-xl bg-fill px-3 py-1.5 text-body font-semibold text-fg"
          aria-label={`${name} starts at`}
        >
          {TIMES.includes(at) ? null : <option value={at}>{clockLabel(at)}</option>}
          {TIMES.map((t) => (
            <option key={t} value={t}>
              {clockLabel(t)}
            </option>
          ))}
        </select>
      </label>
      <Level label={`${name} volume`} value={level} onCommit={onLevel} />
    </div>
  );
}

/**
 * "Timers never quieter than": the name and its switch on one row (the switch
 * used to wrap under the name), then its level once on.
 */
function AlarmRow({ value, master, onChange }: { value: number | null; master: number | null; onChange: (value: number | null) => void }) {
  const on = value !== null;
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-3">
        <span className="min-w-0 text-body font-semibold text-fg">Timers never quieter than</span>
        <Toggle on={on} onChange={(next) => onChange(next ? Math.max(60, master ?? 0) : null)} label="Turn timers up while they ring" />
      </div>
      {on && (
        <div className="flex">
          <Level label="Timers never quieter than" value={value} onCommit={onChange} />
        </div>
      )}
      <p className="text-small text-fg-faint">
        {on ? "A ringing timer turns the room up to this, then back." : "Off: timers ring at the room’s volume."}
      </p>
    </div>
  );
}

/** A level just sent keeps showing this long at most while the reading catches up. */
const SETTLE_MS = 6000;

/**
 * A level slider, 0 to 100. It moves at once under the finger and sends the
 * level a moment after the finger stops, so a drag is one change. What was
 * sent stays shown until the reading moves (the room's level is turned by the
 * home server and reported back a second or two later; the slider used to
 * jump back to the old level in between, then forward again).
 */
function Level({
  label,
  value,
  disabled = false,
  onCommit,
}: {
  label: string;
  value: number | null;
  disabled?: boolean;
  onCommit: (v: number) => void;
}) {
  const [drag, setDrag] = useState<number | null>(null);
  // The level just sent, and the reading it was sent over.
  const [sent, setSent] = useState<{ level: number; over: number | null } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const settle = useRef<ReturnType<typeof setTimeout> | null>(null);
  const settling = sent !== null && sent.over === value;
  const shown = drag ?? (settling ? sent.level : value) ?? 0;
  return (
    <label className={`flex min-w-0 flex-1 items-center gap-3 ${disabled ? "opacity-50" : ""}`}>
      <Volume1 className="size-6 shrink-0 text-fg-soft" aria-hidden />
      <input
        type="range"
        min={0}
        max={100}
        step={1}
        value={shown}
        disabled={disabled}
        aria-label={label}
        onChange={(e) => {
          const v = Number(e.target.value);
          setDrag(v);
          if (timer.current) clearTimeout(timer.current);
          timer.current = setTimeout(() => {
            timer.current = null;
            onCommit(v);
            setSent({ level: v, over: value });
            setDrag(null);
            if (settle.current) clearTimeout(settle.current);
            settle.current = setTimeout(() => setSent(null), SETTLE_MS);
          }, 450);
        }}
        className="lights-range min-w-0 flex-1"
        style={{ ["--fill" as string]: `${shown}%` }}
      />
      <span className="w-9 shrink-0 text-right text-body font-semibold tabular-nums text-fg">
        {value === null && drag === null && !settling ? "–" : shown}
      </span>
    </label>
  );
}
