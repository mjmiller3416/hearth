"use client";

import { useMemo, useRef, useState } from "react";
import {
  AlarmClock,
  Briefcase,
  Check,
  ChevronLeft,
  ChevronRight,
  Lightbulb,
  LightbulbOff,
  Moon,
  PartyPopper,
  Sofa,
  WifiOff,
  X,
  type LucideIcon,
} from "lucide-react";
import { useLights } from "@/hooks/useHub";
import { Page } from "@/components/ui/Page";
import { IconButton, Toggle } from "@/components/ui/Button";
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
//
// Along the top, three different kinds of thing that look different
// (handoff 2026-12-14): power for the whole house (one "All on | All off"
// control), the modes (Work, Relax, Bedtime, Dance party: bigger buttons, the active one
// filled and checked) and Schedules (a quiet link: it opens a sheet).
//
// Every card is compact: the room's name and switch, how bright it is, and a
// "Colors" button that opens the room's sheet. A lit room glows in its color;
// an off room is dim and says "Off". Lights on a plug (the Christmas lights)
// are named switches on the card. The room's sheet holds its whites and
// colors, then one row per bulb; a bulb's row opens that bulb on its own.

type Patch = Omit<LightsChange, "lights">;
type Change = (targets: LightView[], patch: Patch) => Promise<void>;
type RGB = [number, number, number];

/** Shades of white, in Kelvin. Each light keeps a white inside its own range. */
const WHITES: { label: string; kelvin: number }[] = [
  { label: "Warm", kelvin: 2700 },
  { label: "Soft", kelvin: 3500 },
  { label: "Neutral", kelvin: 4500 },
  { label: "Day", kelvin: 6500 },
];

const COLORS: { label: string; rgb: RGB }[] = [
  { label: "Red", rgb: [255, 0, 0] },
  { label: "Orange", rgb: [255, 110, 0] },
  { label: "Gold", rgb: [255, 190, 0] },
  { label: "Green", rgb: [0, 220, 70] },
  { label: "Teal", rgb: [0, 190, 170] },
  { label: "Blue", rgb: [0, 70, 255] },
  { label: "Purple", rgb: [140, 0, 255] },
  { label: "Pink", rgb: [255, 60, 160] },
];

/** Each mode's icon and the tint of its icon's chip (literal colors: the wall's WebView). */
const MODE_LOOK: Record<LightMode, { icon: LucideIcon; tint: string }> = {
  work: { icon: Briefcase, tint: "#bcd7ff" },
  relax: { icon: Sofa, tint: "#ffc46b" },
  bedtime: { icon: Moon, tint: "#c3b4ff" },
  party: { icon: PartyPopper, tint: "#ff8ad8" },
};

const css = ([r, g, b]: RGB) => `rgb(${r} ${g} ${b})`;
/** rgba() rather than `rgb(r g b / a)`: the gradients below must parse on the wall's older WebView. */
const rgba = ([r, g, b]: RGB, a: number) => `rgba(${r},${g},${b},${a})`;

/** True when dark text reads better than white on this color. */
function isLight([r, g, b]: RGB): boolean {
  return 0.299 * r + 0.587 * g + 0.114 * b > 165;
}

/** "On · 60%", "Off" or "Offline". */
function describe(light: LightView): string {
  if (!light.online) return "Offline";
  if (!light.on) return "Off";
  return light.brightness && !onlySwitches(light) ? `On · ${light.brightness}%` : "On";
}

/** A bulb's name inside its room: "Master Bedroom 2" → "Light 2", "Bathroom Vanity" stays itself. */
function bulbLabel(light: LightView): string {
  const short = shortName(light);
  return /^\d+$/.test(short) ? `Light ${short}` : short;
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

/** What the lit bulbs of a room show, in words: "Warm white", "Orange", "Mixed"; null when it can't be said. */
function colorName(lit: LightView[]): string | null {
  const shades = lit.filter((l) => !onlySwitches(l));
  if (shades.length === 0) return null;
  if (shades.every((l) => l.kelvin !== null)) {
    const white = WHITES.find((w) => shades.every((l) => Math.abs((l.kelvin as number) - w.kelvin) < 300));
    return white ? `${white.label} white` : "White";
  }
  if (shades.every((l) => l.rgb !== null)) {
    const keys = shades.map((l) => (l.rgb as number[]).join(","));
    if (keys.every((k) => k === keys[0])) return COLORS.find((c) => c.rgb.join(",") === keys[0])?.label ?? "Custom color";
  }
  return "Mixed";
}

/** The average brightness of a room's lit, dimmable lights (0 when none is lit). */
function roomLevel(dimmable: LightView[]): number {
  const lit = dimmable.filter((l) => l.on);
  return lit.length ? Math.round(lit.reduce((sum, l) => sum + (l.brightness ?? 100), 0) / lit.length) : 0;
}

type Open = { kind: "light"; id: string; room: string | null } | { kind: "room"; room: string } | { kind: "schedules" } | null;

export function LightsView() {
  const { state, configured, lights, mode, pendingMode, change, runMode, notice, clearNotice } = useLights();
  const [open, setOpen] = useState<Open>(null);
  const grouped = useMemo(() => rooms(lights), [lights]);
  const online = lights.filter((l) => l.online);
  const onCount = online.filter((l) => l.on).length;
  const cols = columnsFor(grouped.length);
  const close = () => setOpen(null);

  const openLight = open?.kind === "light" ? lights.find((l) => l.id === open.id) ?? null : null;
  const openRoom = open?.kind === "room" ? grouped.find((g) => g.room === open.room) ?? null : null;
  const activeMode = mode && mode.rooms === "all" ? mode.mode : null;
  const ready = configured && online.length > 0;
  // Which half of the power control is filled: only when the whole house agrees.
  const house = !ready ? null : onCount === online.length ? "on" : onCount === 0 ? "off" : null;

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
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
            <PowerControl house={house} disabled={!ready} pending={pendingMode} onRun={(action) => void runMode(action)} />
            <div
              role="group"
              aria-label="Modes"
              className="grid w-full gap-2 wide:flex wide:w-auto wide:items-center"
              style={{ gridTemplateColumns: `repeat(${MODES.length}, minmax(0, 1fr))` }}
            >
              {MODES.map((m) => (
                <ModeButton
                  key={m.mode}
                  label={m.label}
                  hint={m.hint}
                  look={MODE_LOOK[m.mode]}
                  active={activeMode === m.mode}
                  disabled={!ready}
                  busy={pendingMode === m.mode}
                  onClick={() => void runMode(m.mode)}
                />
              ))}
            </div>
            <button
              type="button"
              onClick={() => setOpen({ kind: "schedules" })}
              className="inline-flex min-h-12 items-center gap-1.5 rounded-full px-2 text-body font-semibold text-fg-soft underline-offset-4 active:text-fg hover:underline"
            >
              <AlarmClock className="size-5" aria-hidden />
              Schedules
              <ChevronRight className="size-5" aria-hidden />
            </button>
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
            // Rows take what they need up to a cap and the grid sits in the
            // middle, so two or three rooms don't stretch into empty cards.
            <div
              className="grid grid-cols-1 gap-3 wide:min-h-0 wide:flex-1 wide:content-center wide:grid-cols-[repeat(var(--cols),minmax(0,1fr))] wide:auto-rows-[minmax(0,18rem)] wide:gap-4"
              style={{ ["--cols" as string]: cols }}
            >
              {grouped.map((g) => (
                <RoomCard key={g.room} room={g.room} lights={g.lights} change={change} onOpenRoom={() => setOpen({ kind: "room", room: g.room })} />
              ))}
            </div>
          )}
        </SourceGate>
      </div>

      {openLight && (
        <Sheet label={openLight.name} onClose={close} size="md">
          <SheetHeader
            title={openLight.name}
            subtitle={describe(openLight)}
            onClose={close}
            leading={
              open?.kind === "light" && open.room ? (
                <IconButton label={`Back to ${open.room}`} variant="secondary" className="-ml-1 -mt-1" onClick={() => setOpen({ kind: "room", room: open.room as string })}>
                  <ChevronLeft className="size-6" strokeWidth={2.25} aria-hidden />
                </IconButton>
              ) : undefined
            }
          />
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
        <RoomSheet
          room={openRoom.room}
          lights={openRoom.lights}
          change={change}
          onClose={close}
          onOpenLight={(id) => setOpen({ kind: "light", id, room: openRoom.room })}
        />
      )}

      {open?.kind === "schedules" && <LightSchedules rooms={grouped.map((g) => g.room)} onClose={close} />}
    </Page>
  );
}

/**
 * Power for the whole house: one control in two halves. A half is filled only
 * while the whole house is that way; each half sends what it says, never a
 * toggle (a toggle decided from a stale read once turned the house on).
 */
function PowerControl({
  house,
  disabled,
  pending,
  onRun,
}: {
  house: "on" | "off" | null;
  disabled: boolean;
  pending: string | null;
  onRun: (action: "on" | "off") => void;
}) {
  const half = (action: "on" | "off", label: string, Icon: LucideIcon) => {
    const filled = house === action;
    return (
      <button
        type="button"
        aria-pressed={filled}
        disabled={disabled || pending === action}
        onClick={() => onRun(action)}
        className={`inline-flex min-h-11 items-center gap-2 rounded-full px-4 text-body font-semibold leading-none transition-[background-color,transform,opacity] active:scale-95 disabled:opacity-50 ${
          filled ? "bg-white text-night" : "text-fg"
        } ${pending === action ? "animate-pulse" : ""}`}
      >
        <Icon className="size-5" aria-hidden />
        {label}
      </button>
    );
  };
  return (
    <div role="group" aria-label="Every light" className="dock inline-flex items-center gap-1 rounded-full p-1">
      {half("on", "All on", Lightbulb)}
      {half("off", "All off", LightbulbOff)}
    </div>
  );
}

/** A mode (Work, Relax, Bedtime, Dance party): bigger than the power control, and filled and checked while it is on. */
function ModeButton({
  label,
  hint,
  look,
  active,
  busy,
  disabled,
  onClick,
}: {
  label: string;
  hint: string;
  look: { icon: LucideIcon; tint: string };
  active: boolean;
  busy: boolean;
  disabled: boolean;
  onClick: () => void;
}) {
  const Icon = look.icon;
  return (
    <button
      type="button"
      aria-pressed={active}
      title={hint}
      disabled={disabled || busy}
      onClick={onClick}
      className={`relative flex min-h-14 flex-col items-center justify-center gap-1.5 rounded-2xl px-1.5 py-2 text-center text-small font-semibold leading-none transition-[background-color,transform,opacity] active:scale-95 disabled:opacity-50 wide:flex-row wide:gap-3 wide:py-1.5 wide:pl-1.5 wide:pr-5 wide:text-lead ${
        active ? "bg-white text-night shadow-[0_0.4rem_1.2rem_-0.4rem_rgba(6,10,40,0.6)]" : "dock text-fg"
      } ${busy ? "animate-pulse" : ""}`}
    >
      <span className="flex size-9 shrink-0 items-center justify-center rounded-xl text-night wide:size-11" style={{ backgroundColor: look.tint }}>
        <Icon className="size-6" strokeWidth={2.25} aria-hidden />
      </span>
      {label}
      {active && (
        <span aria-hidden className="absolute -right-1.5 -top-1.5 flex size-6 items-center justify-center rounded-full bg-[#3f5bff] text-white ring-2 ring-white">
          <Check className="size-4" strokeWidth={3} />
        </span>
      )}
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

/**
 * One room, compact: its name, what it shows and its switch; how bright it is
 * (or "Off"); "Colors" for its sheet; and any light on a plug as a named switch.
 */
function RoomCard({ room, lights, change, onOpenRoom }: { room: string; lights: LightView[]; change: Change; onOpenRoom: () => void }) {
  const online = lights.filter((l) => l.online);
  const bulbs = lights.filter((l) => !onlySwitches(l));
  const plugs = lights.filter(onlySwitches);
  const anyOn = online.some((l) => l.on);
  const glow = online.map(shownColor).find((c) => c !== null) ?? null;
  const colorful = online.some((l) => l.can.color || l.can.kelvin);
  const dimmable = online.filter((l) => l.can.brightness);
  const offline = lights.length - online.length;
  const sub = [
    anyOn ? colorName(online.filter((l) => l.on)) : null,
    bulbs.length > 1 ? `${bulbs.length} lights` : null,
    offline > 0 && online.length > 0 ? `${offline} offline` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <section
      className="tile tile-glass flex min-h-0 flex-col gap-3 px-5 py-4 wide:justify-between wide:py-5"
      // A lit room glows in its color from the corner, with a rim of it: a
      // gradient of literal colors over the glass, not a blur filter (the wall's
      // GPU). An off room is darker glass, so the two differ at a glance.
      style={
        anyOn && glow
          ? {
              backgroundImage: `radial-gradient(140% 120% at 100% 0%, ${rgba(glow, 0.7)} 0%, ${rgba(glow, 0.32)} 45%, ${rgba(glow, 0.12)} 100%)`,
              outline: `0.15rem solid ${rgba(glow, 0.85)}`,
              outlineOffset: "-0.15rem",
            }
          : { backgroundColor: "rgba(8, 10, 32, 0.74)" }
      }
      aria-label={room}
    >
      <header className="flex shrink-0 items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <span
            className={`flex size-11 shrink-0 items-center justify-center rounded-2xl ${anyOn && glow ? "" : "bg-fill text-fg-faint"}`}
            style={anyOn && glow ? { backgroundColor: css(glow), color: isLight(glow) ? "#141a33" : "#ffffff", boxShadow: `0 0 1.25rem ${rgba(glow, 0.8)}` } : undefined}
          >
            {anyOn ? <Lightbulb className="size-6" strokeWidth={2.25} aria-hidden /> : <LightbulbOff className="size-6" strokeWidth={2.25} aria-hidden />}
          </span>
          <div className="min-w-0">
            <h2 className={`truncate font-display text-big font-medium leading-tight ${anyOn ? "text-fg" : "text-fg-soft"}`}>{room}</h2>
            {sub && <p className="truncate text-small text-fg-soft">{sub}</p>}
          </div>
        </div>
        {online.length > 0 && <Toggle on={anyOn} label={`${room} on`} onChange={(on) => void change(online, { power: on })} />}
      </header>

      {online.length === 0 ? (
        <Offline name={lights.length === 1 ? lights[0].name : room} />
      ) : (
        <>
          {dimmable.length > 0 ? (
            <Brightness
              value={roomLevel(dimmable)}
              label={lights.length === 1 ? `${lights[0].name} brightness` : `${room} brightness`}
              onCommit={(v) => void change(dimmable, { brightness: v })}
              big
            />
          ) : (
            <p className={`font-display text-huge font-medium leading-none ${anyOn ? "text-fg" : "text-fg-faint"}`}>{anyOn ? "On" : "Off"}</p>
          )}
          {((colorful || bulbs.length > 1) || (plugs.length > 0 && lights.length > 1)) && (
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              {(colorful || bulbs.length > 1) && (
                <button
                  type="button"
                  onClick={onOpenRoom}
                  className="inline-flex min-h-11 items-center gap-2 rounded-full bg-fill pl-2 pr-3 text-small font-semibold text-fg active:bg-fill-2"
                >
                  <ColorDot color={anyOn ? glow : null} />
                  {colorful ? "Colors" : "Lights"}
                  <ChevronRight className="size-4 text-fg-soft" aria-hidden />
                </button>
              )}
              {/* A light on a plug switches and does nothing else: a named switch, never a chip. */}
              {lights.length > 1 &&
                plugs.map((p) => (
                  <div key={p.id} className="inline-flex min-h-11 items-center gap-3 rounded-full bg-fill py-1 pl-4 pr-1.5">
                    <span className={`text-small font-semibold ${p.on && p.online ? "text-fg" : "text-fg-soft"}`}>
                      {p.name}
                      {!p.online && <span className="font-normal"> · offline</span>}
                    </span>
                    <Toggle on={p.on && p.online} disabled={!p.online} label={`${p.name} on`} onChange={(on) => void change([p], { power: on })} />
                  </div>
                ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** The dot on a room's Colors button: what the room shows, or every color while it is off. */
function ColorDot({ color }: { color: RGB | null }) {
  return (
    <span
      aria-hidden
      className="size-7 shrink-0 rounded-full border-2 border-white/80"
      style={
        color
          ? { backgroundColor: css(color) }
          : {
              backgroundColor: "#ff6e00",
              backgroundImage: "conic-gradient(#ff0000, #ffbe00, #00dc46, #00beaa, #0046ff, #8c00ff, #ff3ca0, #ff0000)",
            }
      }
    />
  );
}

/** A room's sheet: its whites and colors on top, then each of its lights with its own switch. */
function RoomSheet({
  room,
  lights,
  change,
  onClose,
  onOpenLight,
}: {
  room: string;
  lights: LightView[];
  change: Change;
  onClose: () => void;
  onOpenLight: (id: string) => void;
}) {
  const online = lights.filter((l) => l.online && !onlySwitches(l));
  const lit = lights.filter((l) => l.online && l.on).length;
  const ordered = [...lights].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  return (
    <Sheet label={room} onClose={onClose} size="md">
      <SheetHeader title={room} subtitle={lit === 0 ? "Off" : `${lit} of ${lights.length} on`} onClose={onClose} />
      <SheetBody>
        <div className="flex flex-col gap-5 pb-2">
          {online.some((l) => l.can.color || l.can.kelvin) && <Controls lights={online} change={change} brightness={false} />}
          <section aria-label={`${room}'s lights`}>
            <h3 className="mb-2 text-small font-semibold uppercase tracking-[0.12em] text-fg-soft">Each light</h3>
            <ul className="space-y-2">
              {ordered.map((l) => (
                <BulbRow key={l.id} light={l} change={change} onOpen={() => onOpenLight(l.id)} />
              ))}
            </ul>
          </section>
        </div>
      </SheetBody>
    </Sheet>
  );
}

/** One light in its room's sheet: tap the row for its own controls, or its switch. A light on a plug only switches. */
function BulbRow({ light, change, onOpen }: { light: LightView; change: Change; onOpen: () => void }) {
  const color = shownColor(light);
  const plug = onlySwitches(light);
  const name = plug ? light.name : bulbLabel(light);
  const body = (
    <>
      <span
        aria-hidden
        className="size-6 shrink-0 rounded-full border-2 border-line-strong"
        style={color ? { backgroundColor: css(color), borderColor: css(color) } : undefined}
      />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-body font-semibold text-fg">{name}</span>
        <span className="block text-small text-fg-soft">{describe(light)}</span>
      </span>
    </>
  );
  return (
    <li className={`flex items-center gap-3 rounded-2xl bg-fill py-1.5 pl-4 pr-3 ${light.online ? "" : "opacity-60"}`}>
      {plug || !light.online ? (
        <div className="flex min-h-12 min-w-0 flex-1 items-center gap-3">{body}</div>
      ) : (
        <button type="button" onClick={onOpen} className="flex min-h-12 min-w-0 flex-1 items-center gap-3 text-left">
          {body}
          <ChevronRight className="size-5 shrink-0 text-fg-soft" aria-hidden />
        </button>
      )}
      <Toggle on={light.on && light.online} disabled={!light.online} label={`${light.name} on`} onChange={(on) => void change([light], { power: on })} />
    </li>
  );
}

/** Brightness (unless left out), whites and colors for one or more lights (all online). */
function Controls({ lights, change, brightness = true }: { lights: LightView[]; change: Change; brightness?: boolean }) {
  const whites = lights.filter((l) => l.can.kelvin);
  const colored = lights.filter((l) => l.can.color);
  const dimmable = lights.filter((l) => l.can.brightness);
  // The swatch that matches what every light here that has colors is showing, if they agree.
  const on = lights.filter((l) => l.on && !onlySwitches(l));
  const allKelvin = on.length > 0 && on.every((l) => l.kelvin !== null) ? on.map((l) => l.kelvin as number) : null;
  const allRgb = on.length > 0 && on.every((l) => l.rgb !== null) ? on.map((l) => (l.rgb as number[]).join(",")) : null;
  const sameRgb = allRgb && allRgb.every((v) => v === allRgb[0]) ? allRgb[0] : null;

  return (
    <div className="flex flex-col gap-3">
      {brightness && dimmable.length > 0 && (
        <Brightness
          value={roomLevel(dimmable)}
          label={lights.length === 1 ? `${lights[0].name} brightness` : "Brightness"}
          onCommit={(v) => void change(dimmable, { brightness: v })}
        />
      )}
      {whites.length > 0 && (
        <div role="group" aria-label="Whites" className="flex gap-2">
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

/** A color to tap. Whites are pills with their name; colors are dots. The chosen one carries a check mark. */
function Swatch({
  label,
  color,
  active,
  onClick,
  wide = false,
}: {
  label: string;
  color: RGB;
  active: boolean;
  onClick: () => void;
  wide?: boolean;
}) {
  const ink = isLight(color) ? "#141a33" : "#ffffff";
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      title={label}
      onClick={onClick}
      className={`relative flex shrink items-center justify-center rounded-full border-2 text-small font-semibold transition-transform active:scale-90 ${
        wide ? "h-11 min-w-0 flex-1 px-2" : "size-10 wide:size-12"
      } ${active ? "border-fg ring-2 ring-fg ring-offset-2 ring-offset-paper" : "border-line-strong"}`}
      style={{ backgroundColor: css(color), color: ink }}
    >
      {active &&
        (wide ? (
          // A white's pill keeps its name whole: its check sits on the corner.
          <span aria-hidden className="absolute -right-1.5 -top-1.5 flex size-6 items-center justify-center rounded-full bg-[#3f5bff] text-white ring-2 ring-paper">
            <Check className="size-4" strokeWidth={3} />
          </span>
        ) : (
          <Check className="size-6" strokeWidth={3} aria-hidden />
        ))}
      {wide ? <span className="truncate">{label}</span> : null}
    </button>
  );
}

/**
 * A brightness slider with its level beside it ("Off" while the lights are
 * off). It moves at once under the finger and sends the level a moment after
 * the finger stops, so a drag is one change to Govee, not dozens (Govee allows
 * about two a second per light). `big` is the room card's size: the level is
 * the card's headline.
 */
function Brightness({ value, label, onCommit, big = false }: { value: number; label: string; onCommit: (v: number) => void; big?: boolean }) {
  const [drag, setDrag] = useState<number | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const shown = drag ?? value;
  return (
    <label className={`flex items-center ${big ? "gap-4" : "gap-3"}`}>
      <span
        className={`shrink-0 font-display font-medium leading-none tabular-nums ${
          big ? `w-[4.5ch] text-huge ${shown > 0 ? "text-fg" : "text-fg-faint"}` : "w-[4ch] text-lead text-fg"
        }`}
      >
        {shown > 0 ? `${shown}%` : "Off"}
      </span>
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
        className={`lights-range min-w-0 flex-1 ${shown > 0 ? "" : "opacity-50"}`}
        style={{ ["--fill" as string]: `${shown > 0 ? shown : 0}%` }}
      />
    </label>
  );
}
