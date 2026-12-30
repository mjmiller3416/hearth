"use client";

import { useState } from "react";
import { ChevronLeft } from "lucide-react";
import { useLightModes } from "@/hooks/useHub";
import { Button, IconButton, Segmented } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetFooter, SheetHeader } from "@/components/ui/Sheet";
import { kelvinToRgb, MODES, settingFor, USUAL_MODES, type LightMode, type LightSetting, type LightView, type ModeSetup } from "@/lib/govee/types";
import { bulbLabel, COLORS, MODE_WHITES, placesOf, settingLabel, Swatch } from "./LightControls";

// What each mode does, changed by the family (Mitchell via Penelope,
// 2026-12-30: "change what the lights do for each mode. On or off,
// brightness"). Opened from the Lights page and from a schedule that uses a
// mode. The places are on the left (every light, each room, each light on a
// plug), and what the chosen place does on the right; a room with several
// bulbs can be set one bulb at a time. Nothing moves in the house while this
// is open: a mode does its new thing the next time it is used.

/** Every bulb at once, which also forgets what single bulbs had. */
const EVERY = "every";

export function LightModes({
  lights,
  start = "work",
  backLabel,
  onClose,
}: {
  lights: LightView[];
  /** The mode shown first. */
  start?: LightMode;
  /** Set when it was opened from another sheet: closing goes back there. */
  backLabel?: string;
  onClose: () => void;
}) {
  const { modes, loading, save, error } = useLightModes();
  const [mode, setMode] = useState<LightMode>(start);
  /** Changes not saved yet, per mode, so looking at another mode loses nothing. */
  const [drafts, setDrafts] = useState<Partial<Record<LightMode, ModeSetup>>>({});
  const [place, setPlace] = useState<string>(EVERY);
  /** One bulb of the chosen room, or null for the whole room. */
  const [bulb, setBulb] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const setup = drafts[mode] ?? modes?.[mode] ?? null;
  const places = placesOf(lights);
  const chosen = places.find((p) => p.key === place) ?? null;
  const bulbs = places.filter((p) => !p.plug).flatMap((p) => p.lights);
  const targets = chosen ? chosen.lights.filter((l) => bulb === null || l.id === bulb) : bulbs;
  const plug = chosen?.plug ?? false;
  /** On and off are all there is to choose: a plug, or the party (its colors are Govee's own). */
  const switchOnly = plug || mode === "party";
  const dirty = Object.keys(drafts) as LightMode[];

  const of = (l: LightView, isPlug: boolean) => settingFor(setup as ModeSetup, { id: l.id, plug: isPlug });
  const summary = (list: LightView[], isPlug: boolean) => {
    const words = new Set(list.map((l) => settingLabel(of(l, isPlug), isPlug || mode === "party")));
    return words.size === 1 ? [...words][0] : "Mixed";
  };

  /** Change part of what the chosen lights do; the rest of each light's setting stays its own. */
  const change = (patch: Partial<LightSetting>) => {
    if (!setup) return;
    const next: ModeSetup = { ...setup, lights: { ...setup.lights } };
    for (const l of targets) next.lights[l.id] = { ...of(l, plug), ...patch };
    // Every bulb: a bulb added to the house later does the same.
    if (!chosen) next.everywhere = { ...setup.everywhere, ...patch };
    setDrafts({ ...drafts, [mode]: next });
  };

  const saveAll = async () => {
    setSaving(true);
    let ok = true;
    for (const m of dirty) ok = ok && (await save(m, drafts[m] as ModeSetup));
    setSaving(false);
    if (ok) onClose();
  };

  const label = MODES.find((m) => m.mode === mode)?.label ?? "";
  const pick = (key: string) => {
    setPlace(key);
    setBulb(null);
  };

  return (
    <Sheet label="Change the light modes" onClose={onClose} size="xl">
      <SheetHeader
        title="Change the light modes"
        subtitle="The buttons, the schedules and Penelope all use these, from the next time a mode is used."
        onClose={onClose}
        leading={
          backLabel ? (
            <IconButton label={backLabel} variant="secondary" className="-ml-1 -mt-1" onClick={onClose}>
              <ChevronLeft className="size-6" strokeWidth={2.25} aria-hidden />
            </IconButton>
          ) : undefined
        }
      />
      <SheetBody>
        <div className="flex flex-col gap-4">
          <Segmented
            label="Mode"
            className="w-full max-w-full overflow-x-auto wide:w-auto wide:self-start"
            value={mode}
            onChange={setMode}
            options={MODES.map((m) => ({ value: m.mode, label: m.label }))}
          />
          {!setup ? (
            <p className="text-body text-fg-soft">{loading ? "Loading…" : "Couldn't read the modes just now."}</p>
          ) : (
            <div className="grid grid-cols-1 gap-5 wide:grid-cols-[1.1fr_1fr]">
              <div role="group" aria-label="Where" className="grid grid-cols-2 content-start gap-2">
                <PlaceButton name="Every light" detail={summary(bulbs, false)} active={!chosen} onClick={() => pick(EVERY)} wide />
                {places.map((p) => (
                  <PlaceButton key={p.key} name={p.name} detail={summary(p.lights, p.plug)} active={chosen?.key === p.key} onClick={() => pick(p.key)} />
                ))}
              </div>

              <section aria-label={`${chosen?.name ?? "Every light"} in ${label}`} className="flex min-w-0 flex-col gap-4 self-start rounded-3xl bg-fill p-4">
                <h3 className="font-display text-lead font-medium text-fg">
                  {chosen?.name ?? "Every light"} in {label}
                </h3>
                {chosen && chosen.lights.length > 1 && (
                  <div role="group" aria-label="Which light" className="flex flex-wrap gap-1.5">
                    <BulbChip active={bulb === null} onClick={() => setBulb(null)}>
                      Whole room
                    </BulbChip>
                    {chosen.lights.map((l) => (
                      <BulbChip key={l.id} active={bulb === l.id} onClick={() => setBulb(l.id)}>
                        {bulbLabel(l)}
                      </BulbChip>
                    ))}
                  </div>
                )}
                {targets.length > 0 && <SettingEditor settings={targets.map((l) => of(l, plug))} switchOnly={switchOnly} onChange={change} />}
                {mode === "party" && <p className="text-small text-fg-soft">The moving colors are Govee&rsquo;s own, so here a light is only on or off.</p>}
              </section>
            </div>
          )}
          {error && <p className="text-body text-bad">{error}</p>}
        </div>
      </SheetBody>
      <SheetFooter>
        <Button disabled={saving || !setup} onClick={() => setDrafts({ ...drafts, [mode]: USUAL_MODES[mode] })}>
          Reset {label}
        </Button>
        <span className="flex-1" />
        <Button onClick={onClose} disabled={saving}>
          Cancel
        </Button>
        <Button variant="primary" onClick={() => void saveAll()} disabled={saving || dirty.length === 0}>
          {saving ? "Saving…" : "Save"}
        </Button>
      </SheetFooter>
    </Sheet>
  );
}

/** On, off or left alone; then, for lights that come on, how bright and what white or color. */
function SettingEditor({ settings, switchOnly, onChange }: { settings: LightSetting[]; switchOnly: boolean; onChange: (patch: Partial<LightSetting>) => void }) {
  const first = settings[0];
  /** The value every chosen light agrees on, or null. */
  const same = <T,>(get: (s: LightSetting) => T): T | null => (settings.every((s) => String(get(s)) === String(get(first))) ? get(first) : null);
  const power = same((s) => s.power);
  const kelvin = same((s) => s.kelvin);
  const rgb = same((s) => s.rgb);
  const lit = settings.filter((s) => s.power === "on");
  const level = lit.length ? Math.round(lit.reduce((sum, s) => sum + s.brightness, 0) / lit.length) : first.brightness;
  return (
    <>
      <Segmented
        label="On or off"
        className="self-start !bg-fill-2"
        value={power ?? ("mixed" as LightSetting["power"])}
        onChange={(v) => onChange({ power: v })}
        options={[
          { value: "on", label: "On" },
          { value: "off", label: "Off" },
          { value: "leave", label: "Stays as it is" },
        ]}
      />
      {!switchOnly && lit.length > 0 && (
        <>
          <label className="flex items-center gap-3">
            <span className="w-[4ch] shrink-0 font-display text-lead font-medium tabular-nums text-fg">{level}%</span>
            <input
              type="range"
              min={1}
              max={100}
              step={1}
              value={level}
              aria-label="Brightness"
              onChange={(e) => onChange({ brightness: Number(e.target.value) })}
              className="lights-range min-w-0 flex-1"
              style={{ ["--fill" as string]: `${level}%` }}
            />
          </label>
          <div role="group" aria-label="Whites" className="flex gap-1.5">
            {MODE_WHITES.map((w) => (
              <Swatch key={w.label} label={w.label} color={kelvinToRgb(w.kelvin)} active={kelvin === w.kelvin} onClick={() => onChange({ kelvin: w.kelvin, rgb: null })} wide />
            ))}
          </div>
          <div role="group" aria-label="Colors" className="flex justify-between gap-1">
            {COLORS.map((c) => (
              <Swatch key={c.label} label={c.label} color={c.rgb} active={rgb?.join() === c.rgb.join()} onClick={() => onChange({ rgb: c.rgb, kelvin: null })} />
            ))}
          </div>
        </>
      )}
    </>
  );
}

/** A place on the left: its name and what the mode does there. */
function PlaceButton({ name, detail, active, onClick, wide = false }: { name: string; detail: string; active: boolean; onClick: () => void; wide?: boolean }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`flex min-h-14 min-w-0 flex-col justify-center rounded-2xl px-4 py-2 text-left transition-colors active:scale-[0.98] ${wide ? "col-span-2" : ""} ${
        active ? "bg-accent text-on-accent" : "bg-fill text-fg"
      }`}
    >
      <span className="w-full truncate text-body font-semibold">{name}</span>
      <span className={`w-full truncate text-small ${active ? "" : "text-fg-soft"}`}>{detail}</span>
    </button>
  );
}

function BulbChip({ active, onClick, children }: { active: boolean; onClick: () => void; children: string }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`min-h-11 rounded-full px-4 text-small font-semibold transition-colors active:scale-95 ${active ? "bg-accent text-on-accent" : "bg-fill-2 text-fg"}`}
    >
      {children}
    </button>
  );
}
