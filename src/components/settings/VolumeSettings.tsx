"use client";

import { useRef, useState } from "react";
import { Volume1 } from "lucide-react";
import { Toggle } from "@/components/ui/Button";
import { useVolume } from "@/hooks/useHub";
import { clockLabel } from "@/lib/govee/types";
import { SOUND_KINDS, SOUND_LABELS, type SoundKind, type VolumeSchedule } from "@/lib/volume/types";

// Settings → Volume (the family's ask, 2026-12-13): the room's master level,
// a day and a night level for it, and an optional fixed level for timers and
// chimes, Penelope's voice and music. The puck's dial and "Penelope, louder"
// move the same master. The rules are in src/lib/volume/.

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
        <p className="text-body font-semibold text-fg">Master volume</p>
        <Level
          label="Master volume"
          value={levels.master}
          disabled={!connected}
          onCommit={(v) => void setMaster(v)}
        />
        <p className="text-small text-fg-faint">
          {connected
            ? "Everything follows it unless fixed below. The puck's dial and asking Penelope move it too."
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
            <p className="text-small text-fg-faint">The master moves to each level when it starts; the dial still turns it in between.</p>
          </>
        ) : (
          <p className="text-small text-fg-faint">Off: the master stays where it is set.</p>
        )}
      </section>

      <section className="page-keep space-y-1 border-t border-line pt-4">
        <p className="text-body font-semibold text-fg">
          Fixed levels <span className="font-normal text-fg-faint">(the same whatever the master is)</span>
        </p>
        {SOUND_KINDS.map((kind) => (
          <FixedRow key={kind} kind={kind} value={settings.fixed[kind]} master={levels.master} onChange={(v) => void save({ fixed: { [kind]: v } })} />
        ))}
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

function FixedRow({
  kind,
  value,
  master,
  onChange,
}: {
  kind: SoundKind;
  value: number | null;
  master: number | null;
  onChange: (value: number | null) => void;
}) {
  const fixed = value !== null;
  return (
    <div className="flex min-h-[3rem] flex-wrap items-center gap-x-3">
      <span className="flex-1 whitespace-nowrap text-body text-fg wide:w-48 wide:flex-none">{SOUND_LABELS[kind]}</span>
      {fixed ? (
        <span className="order-last flex basis-full wide:order-none wide:flex-1 wide:basis-auto">
          <Level label={`${SOUND_LABELS[kind]} level`} value={value} onCommit={onChange} />
        </span>
      ) : (
        <span className="hidden flex-1 text-small text-fg-faint wide:inline">Follows the master</span>
      )}
      <Toggle on={fixed} onChange={(on) => onChange(on ? (master ?? 50) : null)} label={`A fixed level for ${SOUND_LABELS[kind].toLowerCase()}`} />
    </div>
  );
}

/**
 * A level slider, 0 to 100. It moves at once under the finger and sends the
 * level a moment after the finger stops, so a drag is one change.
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
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const shown = drag ?? value ?? 0;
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
            setDrag(null);
          }, 450);
        }}
        className="lights-range min-w-0 flex-1"
        style={{ ["--fill" as string]: `${shown}%` }}
      />
      <span className="w-9 shrink-0 text-right text-body font-semibold tabular-nums text-fg">
        {value === null && drag === null ? "–" : shown}
      </span>
    </label>
  );
}
