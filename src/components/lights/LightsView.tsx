"use client";

import { useMemo, useRef, useState } from "react";
import { AlarmClock, Briefcase, Lightbulb, LightbulbOff, Moon, PartyPopper, Sofa, Sun, WifiOff, X, type LucideIcon } from "lucide-react";
import { useLights } from "@/hooks/useHub";
import { Page } from "@/components/ui/Page";
import { Toggle } from "@/components/ui/Button";
import { EmptyState, SourceGate } from "@/components/ui/Tile";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import {
  kelvinToRgb,
  MODES,
  onlySwitches,
  shortName,
  shownColor,
  type LightMode,
  type LightsChange,
  type LightView,
} from "@/lib/govee/types";
import { LightSchedules } from "./LightSchedules";

// The Lights page: the household's Govee lights, one card per room, all of
// them on the screen at once (the family asked for no scrolling, 2026-12-13).
//
// A room is the lights' names without their numbers ("Master Bedroom 1" to 3
// are one room), so naming lights in the Govee Home app is how rooms are made;
// a light whose name doesn't say its room gets one from LIGHT_ROOMS.
// Along the top: all on, all off, the modes (Work, Relax, Bedtime, Dance party)
// and the schedules. Each card switches and dims its room and sets a white or
// a color for it; its lights are chips along the bottom, and tapping one opens
// that light on its own (a light on a plug just switches). With more rooms
// than fit in two rows the cards drop their colors into a sheet ("Colors").

type Patch = Omit<LightsChange, "lights">;
type Change = (targets: LightView[], patch: Patch) => Promise<void>;

/** Shades of white, in Kelvin. Each light keeps a white inside its own range. */
const WHITES: { label: string; kelvin: number }[] = [
  { label: "Warm", kelvin: 2700 },
  { label: "Soft", kelvin: 3500 },
  { label: "Neutral", kelvin: 4500 },
  { label: "Day", kelvin: 6500 },
];

const COLORS: { label: string; rgb: [number, number, number] }[] = [
  { label: "Red", rgb: [255, 0, 0] },
  { label: "Orange", rgb: [255, 110, 0] },
  { label: "Gold", rgb: [255, 190, 0] },
  { label: "Green", rgb: [0, 220, 70] },
  { label: "Teal", rgb: [0, 190, 170] },
  { label: "Blue", rgb: [0, 70, 255] },
  { label: "Purple", rgb: [140, 0, 255] },
  { label: "Pink", rgb: [255, 60, 160] },
];

const MODE_ICONS: Record<LightMode, LucideIcon> = { work: Briefcase, relax: Sofa, bedtime: Moon, party: PartyPopper };

const css = ([r, g, b]: [number, number, number]) => `rgb(${r} ${g} ${b})`;

/** "On · 60%", "Off" or "Offline". */
function describe(light: LightView): string {
  if (!light.online) return "Offline";
  if (!light.on) return "Off";
  return light.brightness ? `On · ${light.brightness}%` : "On";
}

/** The rooms, in the order the Govee app lists their first light. */
function rooms(lights: LightView[]): { room: string; lights: LightView[] }[] {
  const out = new Map<string, LightView[]>();
  for (const l of lights) out.set(l.room, [...(out.get(l.room) ?? []), l]);
  return [...out].map(([room, list]) => ({ room, lights: list }));
}

/** Columns for the wide grid, so every room fits in at most two rows where it can. */
function columnsFor(count: number): number {
  if (count <= 2) return count;
  if (count <= 4) return 2;
  if (count <= 6) return 3;
  return 4;
}

type Open = { kind: "light"; id: string } | { kind: "room"; room: string } | { kind: "schedules" } | null;

export function LightsView() {
  const { state, configured, lights, mode, pendingMode, change, runMode, notice, clearNotice } = useLights();
  const [open, setOpen] = useState<Open>(null);
  const grouped = useMemo(() => rooms(lights), [lights]);
  const online = lights.filter((l) => l.online);
  const onCount = online.filter((l) => l.on).length;
  const cols = columnsFor(grouped.length);
  // Past two rows on the wall the colors move into a sheet, so every card still fits.
  const dense = Math.ceil(grouped.length / Math.max(cols, 1)) > 2;
  const close = () => setOpen(null);

  const openLight = open?.kind === "light" ? lights.find((l) => l.id === open.id) ?? null : null;
  const openRoom = open?.kind === "room" ? grouped.find((g) => g.room === open.room) ?? null : null;
  const activeMode = mode && mode.rooms === "all" ? mode.mode : null;
  const ready = configured && online.length > 0;

  return (
    <Page
      title="Lights"
      eyebrow={
        configured && lights.length > 0
          ? `${onCount === 0 ? "All off" : `${onCount} of ${lights.length} on`}${activeMode ? ` · ${MODES.find((m) => m.mode === activeMode)?.label}` : ""}`
          : undefined
      }
      controls={
        configured ? (
          <div role="group" aria-label="The whole house" className="flex flex-wrap items-center gap-2">
            <ModeButton label="All on" icon={Lightbulb} disabled={!ready} busy={pendingMode === "on"} onClick={() => void runMode("on")} />
            <ModeButton label="All off" icon={LightbulbOff} disabled={!ready} busy={pendingMode === "off"} onClick={() => void runMode("off")} />
            <span aria-hidden className="mx-1 h-8 w-px bg-line-strong" />
            {MODES.map((m) => (
              <ModeButton
                key={m.mode}
                label={m.label}
                icon={MODE_ICONS[m.mode]}
                active={activeMode === m.mode}
                disabled={!ready}
                busy={pendingMode === m.mode}
                onClick={() => void runMode(m.mode)}
              />
            ))}
            <span aria-hidden className="mx-1 h-8 w-px bg-line-strong" />
            <ModeButton label="Schedules" icon={AlarmClock} onClick={() => setOpen({ kind: "schedules" })} />
          </div>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-3 wide:h-full wide:min-h-0">
        {notice && (
          <div role="status" className="flex shrink-0 items-center gap-3 rounded-2xl bg-bad-soft px-4 py-2.5 text-body text-bad">
            <span className="min-w-0 flex-1">{notice}</span>
            <button type="button" aria-label="Dismiss" onClick={clearNotice} className="shrink-0 p-1">
              <X className="size-5" aria-hidden />
            </button>
          </div>
        )}
        <SourceGate state={state} configured={configured} app="Govee" what="The house's lights" rows={4}>
          {lights.length === 0 ? (
            <EmptyState icon={Lightbulb} title="No lights yet">
              Lights added in the Govee Home app show here.
            </EmptyState>
          ) : (
            <div
              className="grid grid-cols-1 gap-3 wide:min-h-0 wide:flex-1 wide:grid-cols-[repeat(var(--cols),minmax(0,1fr))] wide:auto-rows-fr"
              style={{ ["--cols" as string]: cols }}
            >
              {grouped.map((g) => (
                <RoomCard
                  key={g.room}
                  room={g.room}
                  lights={g.lights}
                  change={change}
                  dense={dense}
                  onOpenLight={(id) => setOpen({ kind: "light", id })}
                  onOpenRoom={() => setOpen({ kind: "room", room: g.room })}
                />
              ))}
            </div>
          )}
        </SourceGate>
      </div>

      {openLight && (
        <Sheet label={openLight.name} onClose={close} size="md">
          <SheetHeader title={openLight.name} subtitle={describe(openLight)} onClose={close} />
          <SheetBody>
            {openLight.online ? (
              <div className="flex flex-col gap-5 pb-2">
                <div className="flex items-center justify-between gap-4 rounded-2xl bg-fill px-4 py-3">
                  <span className="text-lead font-semibold text-fg">{openLight.on ? "On" : "Off"}</span>
                  <Toggle on={openLight.on} label={`${openLight.name} on`} onChange={(on) => void change([openLight], { power: on })} />
                </div>
                <Controls lights={[openLight]} change={change} />
              </div>
            ) : (
              <Offline name={openLight.name} />
            )}
          </SheetBody>
        </Sheet>
      )}

      {openRoom && (
        <Sheet label={openRoom.room} onClose={close} size="md">
          <SheetHeader title={openRoom.room} subtitle="Whites and colors for the whole room" onClose={close} />
          <SheetBody>
            <div className="pb-2">
              <Controls lights={openRoom.lights.filter((l) => l.online)} change={change} />
            </div>
          </SheetBody>
        </Sheet>
      )}

      {open?.kind === "schedules" && <LightSchedules rooms={grouped.map((g) => g.room)} onClose={close} />}
    </Page>
  );
}

/** One of the buttons along the top. */
function ModeButton({
  label,
  icon: Icon,
  active = false,
  busy = false,
  disabled = false,
  onClick,
}: {
  label: string;
  icon: LucideIcon;
  active?: boolean;
  busy?: boolean;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      disabled={disabled || busy}
      onClick={onClick}
      className={`inline-flex min-h-12 items-center gap-2 rounded-full px-4 text-body font-semibold leading-none transition-[background-color,transform,opacity] active:scale-95 disabled:opacity-50 ${
        active ? "bg-accent text-on-accent" : "dock text-fg"
      } ${busy ? "animate-pulse" : ""}`}
    >
      <Icon className="size-5" aria-hidden />
      {label}
    </button>
  );
}

function Offline({ name }: { name: string }) {
  return (
    <EmptyState icon={WifiOff} title={`${name} is offline`} compact>
      Govee can&rsquo;t reach it. Check its wall switch or its Wi-Fi.
    </EmptyState>
  );
}

/** One room: its switch, brightness, whites and colors, and its lights as chips. */
function RoomCard({
  room,
  lights,
  change,
  dense,
  onOpenLight,
  onOpenRoom,
}: {
  room: string;
  lights: LightView[];
  change: Change;
  dense: boolean;
  onOpenLight: (id: string) => void;
  onOpenRoom: () => void;
}) {
  const online = lights.filter((l) => l.online);
  const anyOn = online.some((l) => l.on);
  const glow = online.map(shownColor).find((c) => c !== null) ?? null;
  const colorful = online.some((l) => l.can.color || l.can.kelvin);
  return (
    <section
      className="tile tile-glass flex min-h-0 flex-col gap-3 px-5 py-4"
      // A soft glow of the room's color in the corner: a gradient, not a blur filter (the wall's GPU).
      style={glow ? { backgroundImage: `radial-gradient(circle at 92% 0%, rgb(${glow[0]} ${glow[1]} ${glow[2]} / 0.35) 0%, transparent 55%)` } : undefined}
      aria-label={room}
    >
      <header className="flex shrink-0 items-center justify-between gap-3">
        <h2 className="flex min-w-0 items-center gap-2.5 text-fg">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-xl bg-fill-2">
            {anyOn ? <Lightbulb className="size-[1.15rem]" strokeWidth={2.25} aria-hidden /> : <LightbulbOff className="size-[1.15rem]" strokeWidth={2.25} aria-hidden />}
          </span>
          <span className="truncate font-display text-lead font-medium leading-none">{room}</span>
        </h2>
        {online.length > 0 && <Toggle on={anyOn} label={`${room} on`} onChange={(on) => void change(online, { power: on })} />}
      </header>

      {online.length === 0 ? (
        <Offline name={lights.length === 1 ? lights[0].name : room} />
      ) : (
        <div className="flex min-h-0 flex-1 flex-col justify-between gap-2.5">
          {dense ? (
            <div className="flex items-center gap-2">
              <div className="min-w-0 flex-1">
                <RoomBrightness lights={online} change={change} />
              </div>
              {colorful && (
                <button type="button" onClick={onOpenRoom} className="min-h-10 shrink-0 rounded-full bg-fill px-3.5 text-small font-semibold text-fg active:bg-fill-2">
                  Colors
                </button>
              )}
            </div>
          ) : (
            <Controls lights={online} change={change} />
          )}
          {lights.length > 1 && (
            <ul className="flex flex-wrap gap-1.5" aria-label={`${room}'s lights`}>
              {lights.map((l) => (
                <LightChip key={l.id} light={l} change={change} onOpen={() => onOpenLight(l.id)} />
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

/** One light inside its room's card: tap to open it, or (a light on a plug) to switch it. */
function LightChip({ light, change, onOpen }: { light: LightView; change: Change; onOpen: () => void }) {
  const color = shownColor(light);
  const plug = onlySwitches(light);
  const label = shortName(light);
  return (
    <li>
      <button
        type="button"
        aria-label={`${light.name}: ${describe(light)}${plug && light.online ? `. Tap to switch ${light.on ? "off" : "on"}` : ""}`}
        aria-pressed={plug ? light.on : undefined}
        disabled={!light.online && plug}
        onClick={() => (plug ? void change([light], { power: !light.on }) : onOpen())}
        className={`flex min-h-10 items-center gap-2 rounded-full px-3 text-small font-semibold transition-transform active:scale-95 ${
          light.on ? "bg-fill-2 text-fg" : "bg-fill text-fg-soft"
        } ${light.online ? "" : "opacity-50"}`}
      >
        <span
          aria-hidden
          className="size-3.5 shrink-0 rounded-full border-2 border-white/70"
          style={color ? { backgroundColor: css(color), boxShadow: `0 0 0.6rem ${css(color)}` } : undefined}
        />
        {label}
      </button>
    </li>
  );
}

/** The brightness of a room's dimmable lights, or nothing when none dims. */
function RoomBrightness({ lights, change }: { lights: LightView[]; change: Change }) {
  const dimmable = lights.filter((l) => l.can.brightness);
  if (dimmable.length === 0) return null;
  const lit = dimmable.filter((l) => l.on);
  const level = lit.length ? Math.round(lit.reduce((sum, l) => sum + (l.brightness ?? 100), 0) / lit.length) : 0;
  return (
    <Brightness
      value={level}
      label={lights.length === 1 ? `${lights[0].name} brightness` : "Brightness"}
      onCommit={(v) => void change(dimmable, { brightness: v })}
    />
  );
}

/** Brightness, whites and colors for one or more lights (all online). */
function Controls({ lights, change }: { lights: LightView[]; change: Change }) {
  const whites = lights.filter((l) => l.can.kelvin);
  const colored = lights.filter((l) => l.can.color);
  // The swatch that matches what every light here that has colors is showing, if they agree.
  const on = lights.filter((l) => l.on && !onlySwitches(l));
  const allKelvin = on.length > 0 && on.every((l) => l.kelvin !== null) ? on.map((l) => l.kelvin as number) : null;
  const allRgb = on.length > 0 && on.every((l) => l.rgb !== null) ? on.map((l) => (l.rgb as number[]).join(",")) : null;
  const sameRgb = allRgb && allRgb.every((v) => v === allRgb[0]) ? allRgb[0] : null;

  return (
    <div className="flex flex-col gap-2.5">
      <RoomBrightness lights={lights} change={change} />
      {whites.length > 0 && (
        <div role="group" aria-label="Whites" className="flex gap-1.5">
          {WHITES.map((w) => {
            const active = allKelvin !== null && allKelvin.every((k) => Math.abs(k - w.kelvin) < 300);
            return (
              <Swatch
                key={w.label}
                label={w.label}
                color={kelvinToRgb(w.kelvin)}
                active={active}
                onClick={() => void change(whites, { kelvin: w.kelvin })}
                wide
              />
            );
          })}
        </div>
      )}
      {colored.length > 0 && (
        <div role="group" aria-label="Colors" className="flex justify-between gap-1">
          {COLORS.map((c) => (
            <Swatch
              key={c.label}
              label={c.label}
              color={c.rgb}
              active={sameRgb === c.rgb.join(",")}
              onClick={() => void change(colored, { rgb: c.rgb })}
            />
          ))}
        </div>
      )}
    </div>
  );
}

/** A color to tap. Whites are pills with their name; colors are dots. */
function Swatch({
  label,
  color,
  active,
  onClick,
  wide = false,
}: {
  label: string;
  color: [number, number, number];
  active: boolean;
  onClick: () => void;
  wide?: boolean;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      title={label}
      onClick={onClick}
      className={`flex h-10 shrink items-center justify-center rounded-full border-2 text-small font-semibold text-night transition-transform active:scale-90 ${
        wide ? "min-w-0 flex-1 px-2" : "w-10"
      } ${active ? "border-fg ring-2 ring-fg ring-offset-2 ring-offset-transparent" : "border-white/60"}`}
      style={{ backgroundColor: css(color) }}
    >
      {wide ? label : null}
    </button>
  );
}

/**
 * A big brightness slider. It moves at once under the finger and sends the
 * level a moment after the finger stops, so a drag is one change to Govee, not
 * dozens (Govee allows about two a second per light).
 */
function Brightness({ value, label, onCommit }: { value: number; label: string; onCommit: (v: number) => void }) {
  const [drag, setDrag] = useState<number | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const shown = drag ?? value;
  return (
    <label className="flex items-center gap-3">
      <Sun className="size-6 shrink-0 text-fg-soft" aria-hidden />
      <input
        type="range"
        min={1}
        max={100}
        step={1}
        value={Math.max(1, shown)}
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
        style={{ ["--fill" as string]: `${Math.max(1, shown)}%` }}
      />
      <span className="w-12 shrink-0 text-right text-body font-semibold tabular-nums text-fg">{shown > 0 ? `${shown}%` : "Off"}</span>
    </label>
  );
}

