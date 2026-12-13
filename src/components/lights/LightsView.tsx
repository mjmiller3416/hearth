"use client";

import { useMemo, useRef, useState } from "react";
import { ChevronRight, Lightbulb, LightbulbOff, Sun, WifiOff, X } from "lucide-react";
import { useLights } from "@/hooks/useHub";
import { Page } from "@/components/ui/Page";
import { Button, Toggle } from "@/components/ui/Button";
import { EmptyState, SourceGate, Tile } from "@/components/ui/Tile";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { kelvinToRgb, onlySwitches, shownColor, type LightsChange, type LightView } from "@/lib/govee/types";

// The Lights page: the household's Govee lights, one tile per room.
//
// A room is the lights' names without their numbers ("Master Bedroom 1" to 3
// are one room), so naming lights in the Govee Home app is how rooms are made;
// a light whose name doesn't say its room gets one from LIGHT_ROOMS.
// Each tile switches and dims its whole room and sets a white or a color for
// it; a room with several lights lists them, and tapping one opens that light
// on its own. Lights on a plug (the Christmas lights) only switch on and off,
// so theirs is a switch right in the list. Lights Govee can't reach are shown
// as offline and left alone.

type Patch = Omit<LightsChange, "lights">;
type Change = (targets: LightView[], patch: Patch) => Promise<void>;

/** Shades of white, in Kelvin. Each light keeps a white inside its own range. */
const WHITES: { label: string; kelvin: number }[] = [
  { label: "Warm", kelvin: 2700 },
  { label: "Soft", kelvin: 3500 },
  { label: "Neutral", kelvin: 4500 },
  { label: "Daylight", kelvin: 6500 },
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

export function LightsView() {
  const { state, configured, lights, change, notice, clearNotice } = useLights();
  const [openId, setOpenId] = useState<string | null>(null);
  const grouped = useMemo(() => rooms(lights), [lights]);
  const online = lights.filter((l) => l.online);
  const onCount = online.filter((l) => l.on).length;
  const open = openId ? lights.find((l) => l.id === openId) ?? null : null;

  return (
    <Page
      title="Lights"
      eyebrow={configured && lights.length > 0 ? (onCount === 0 ? "All off" : `${onCount} of ${lights.length} on`) : undefined}
      controls={
        configured && online.length > 0 ? (
          <>
            <Button size="lg" variant="secondary" onClick={() => void change(online, { power: true })}>
              <Lightbulb className="size-6" aria-hidden />
              All on
            </Button>
            <Button size="lg" variant="secondary" onClick={() => void change(online, { power: false })}>
              <LightbulbOff className="size-6" aria-hidden />
              All off
            </Button>
          </>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-4 wide:h-full wide:min-h-0">
        {notice && (
          <div
            role="status"
            className="flex shrink-0 items-center gap-3 rounded-2xl bg-bad-soft px-4 py-3 text-body text-bad"
          >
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
            <div className="grid min-h-0 grid-cols-1 content-start gap-4 wide:auto-rows-max wide:grid-cols-3 wide:overflow-y-auto wide:pb-2">
              {grouped.map((g) => (
                <RoomTile key={g.room} room={g.room} lights={g.lights} change={change} onOpen={setOpenId} />
              ))}
            </div>
          )}
        </SourceGate>
      </div>
      {open && (
        <Sheet label={open.name} onClose={() => setOpenId(null)} size="md">
          <SheetHeader title={open.name} subtitle={describe(open)} onClose={() => setOpenId(null)} />
          <SheetBody>
            {open.online ? (
              <div className="flex flex-col gap-5 pb-2">
                <div className="flex items-center justify-between gap-4 rounded-2xl bg-fill px-4 py-3">
                  <span className="text-lead font-semibold text-fg">{open.on ? "On" : "Off"}</span>
                  <Toggle on={open.on} label={`${open.name} on`} onChange={(on) => void change([open], { power: on })} />
                </div>
                <Controls lights={[open]} change={change} />
              </div>
            ) : (
              <Offline name={open.name} />
            )}
          </SheetBody>
        </Sheet>
      )}
    </Page>
  );
}

function Offline({ name }: { name: string }) {
  return (
    <EmptyState icon={WifiOff} title={`${name} is offline`} compact>
      Govee can&rsquo;t reach it. Check its wall switch or its Wi-Fi.
    </EmptyState>
  );
}

/** One room: its switch, brightness, whites and colors, and its lights when there are several. */
function RoomTile({
  room,
  lights,
  change,
  onOpen,
}: {
  room: string;
  lights: LightView[];
  change: Change;
  onOpen: (id: string) => void;
}) {
  const online = lights.filter((l) => l.online);
  const anyOn = online.some((l) => l.on);
  const glow = online.map(shownColor).find((c) => c !== null) ?? null;
  return (
    <Tile
      tone="glass"
      title={room}
      icon={anyOn ? Lightbulb : LightbulbOff}
      action={
        online.length > 0 ? (
          <Toggle on={anyOn} label={`${room} on`} onChange={(on) => void change(online, { power: on })} />
        ) : undefined
      }
      className="relative overflow-hidden"
    >
      {glow && (
        <span
          aria-hidden
          className="pointer-events-none absolute -right-16 -top-16 -z-10 size-56 rounded-full opacity-40 blur-3xl"
          style={{ backgroundColor: css(glow) }}
        />
      )}
      <div className="relative flex flex-col gap-4">
        {online.length > 0 ? <Controls lights={online} change={change} /> : lights.length === 1 && <Offline name={lights[0].name} />}
        {lights.length > 1 && (
          <ul className="flex flex-col gap-1.5">
            {lights.map((l) => {
              const color = shownColor(l);
              const dot = (
                <span
                  aria-hidden
                  className="size-4 shrink-0 rounded-full border-2 border-white/70"
                  style={
                    color
                      ? { backgroundColor: css(color), boxShadow: `0 0 0.75rem ${css(color)}` }
                      : { backgroundColor: "transparent" }
                  }
                />
              );
              const name = <span className="min-w-0 flex-1 truncate text-body font-semibold text-fg">{l.name}</span>;
              // Lights on a plug have nothing to open: their one control is here.
              if (onlySwitches(l) && l.online) {
                return (
                  <li key={l.id} className="flex min-h-12 w-full items-center gap-3 rounded-2xl bg-fill px-3.5">
                    {dot}
                    {name}
                    <Toggle on={l.on} label={`${l.name} on`} onChange={(on) => void change([l], { power: on })} />
                  </li>
                );
              }
              return (
                <li key={l.id}>
                  <button
                    type="button"
                    onClick={() => onOpen(l.id)}
                    className={`flex min-h-12 w-full items-center gap-3 rounded-2xl bg-fill px-3.5 text-left active:scale-[0.98] ${l.online ? "" : "opacity-60"}`}
                  >
                    {dot}
                    {name}
                    <span className="shrink-0 text-small text-fg-soft">{describe(l)}</span>
                    <ChevronRight className="size-5 shrink-0 text-fg-faint" aria-hidden />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </Tile>
  );
}

/** Brightness, whites and colors for one or more lights (all online). */
function Controls({ lights, change }: { lights: LightView[]; change: Change }) {
  const dimmable = lights.filter((l) => l.can.brightness);
  // The level is the dimmable lights' own: lights on a plug have none.
  const lit = dimmable.filter((l) => l.on);
  const level = lit.length
    ? Math.round(lit.reduce((sum, l) => sum + (l.brightness ?? 100), 0) / lit.length)
    : 0;
  const whites = lights.filter((l) => l.can.kelvin);
  const colored = lights.filter((l) => l.can.color);
  // The swatch that matches what every light here that has colors is showing, if they agree.
  const on = lights.filter((l) => l.on && !onlySwitches(l));
  const allKelvin = on.length > 0 && on.every((l) => l.kelvin !== null) ? on.map((l) => l.kelvin as number) : null;
  const allRgb = on.length > 0 && on.every((l) => l.rgb !== null) ? on.map((l) => (l.rgb as number[]).join(",")) : null;
  const sameRgb = allRgb && allRgb.every((v) => v === allRgb[0]) ? allRgb[0] : null;

  return (
    <div className="flex flex-col gap-4">
      {dimmable.length > 0 && (
        <Brightness
          value={level}
          label={lights.length === 1 ? `${lights[0].name} brightness` : "Brightness"}
          onCommit={(v) => void change(dimmable, { brightness: v })}
        />
      )}
      {whites.length > 0 && (
        <div role="group" aria-label="Whites" className="flex flex-wrap gap-1.5">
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
        <div role="group" aria-label="Colors" className="flex flex-wrap gap-1.5">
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
      className={`flex h-11 shrink-0 items-center justify-center rounded-full border-2 text-small font-semibold text-night transition-transform active:scale-90 ${
        wide ? "px-3.5" : "w-11"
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
      <span className="w-12 shrink-0 text-right text-body font-semibold tabular-nums text-fg">
        {shown > 0 ? `${shown}%` : "Off"}
      </span>
    </label>
  );
}
