"use client";

import { useState, type ReactNode } from "react";
import { Minus, Plus, SlidersHorizontal, Trash2 } from "lucide-react";
import { useLightSchedules } from "@/hooks/useHub";
import { Button, Segmented, Toggle } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetFooter, SheetHeader } from "@/components/ui/Sheet";
import {
  ACTION_LABELS,
  clockLabel,
  daysLabel,
  isLightMode,
  type LightAction,
  type LightMode,
  type LightSchedule,
  type LightView,
} from "@/lib/govee/types";
import { LightModes } from "./LightModes";

// The lights' schedules, in a sheet from the Lights page: the list on the
// left, the one being made or changed on the right. The server runs them
// (src/lib/govee/schedules.ts), so no screen has to be open at the time.
// Everything is tapped (no keyboard): the time is steppers and AM/PM.

const ACTIONS: LightAction[] = ["off", "on", "work", "relax", "bedtime", "party"];

/**
 * What a schedule does, in its own words: "Lights off" rather than the page's "All
 * off", because a schedule can be for a few rooms (Mitchell via Penelope,
 * 2026-12-14, asked for a schedule that turns the lights off: "All off" next
 * to "Hallway, Bathroom" didn't read as that).
 */
const SCHEDULE_LABELS: Record<LightAction, string> = { ...ACTION_LABELS, on: "Lights on", off: "Lights off" };
const DAY_LETTERS = ["S", "M", "T", "W", "T", "F", "S"];
const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6];

type Draft = Omit<LightSchedule, "id"> & { id: string | null };

const NEW: Draft = { id: null, at: "20:00", days: EVERY_DAY, action: "relax", rooms: "all", enabled: true };

function whereLabel(rooms: string[] | "all"): string {
  return rooms === "all" ? "Whole house" : rooms.join(", ");
}

export function LightSchedules({ rooms, lights, onClose }: { rooms: string[]; lights: LightView[]; onClose: () => void }) {
  const { state, schedules, save, error } = useLightSchedules(true);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  /** The mode being changed, in its own sheet; the schedule being made waits here meanwhile. */
  const [mode, setMode] = useState<LightMode | null>(null);

  const commit = async (next: LightSchedule[]) => {
    setSaving(true);
    const done = await save(next);
    setSaving(false);
    return done;
  };

  const saveDraft = async () => {
    if (!draft) return;
    // On or off is the list's switch, which still works while a schedule is
    // open here: saving the open one used to put back what it was when opened.
    const listed = draft.id ? schedules.find((s) => s.id === draft.id) : undefined;
    const one: LightSchedule = { ...draft, id: draft.id ?? `s${Date.now().toString(36)}`, enabled: listed?.enabled ?? draft.enabled };
    const next = draft.id ? schedules.map((s) => (s.id === draft.id ? one : s)) : [...schedules, one];
    next.sort((a, b) => a.at.localeCompare(b.at));
    if (await commit(next)) setDraft(null);
  };

  if (mode) return <LightModes lights={lights} start={mode} backLabel="Back to the schedules" onClose={() => setMode(null)} />;

  return (
    <Sheet label="Light schedules" onClose={onClose} size="xl">
      <SheetHeader title="Light schedules" subtitle="Hearth changes the lights at these times, even with no screen open." onClose={onClose} />
      <SheetBody className="wide:overflow-hidden">
        {/* minmax(0, …): a plain 1fr is never narrower than its longest line, so one
            schedule for seven rooms pushed the editor off the sheet (2026-12-31). */}
        <div className="grid grid-cols-1 gap-5 wide:h-full wide:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
          <div className="flex min-h-0 flex-col gap-2">
            {state.isLoading ? (
              <p className="text-body text-fg-soft">Loading…</p>
            ) : schedules.length === 0 ? (
              <p className="rounded-2xl bg-fill px-4 py-3 text-body text-fg-soft">No schedules yet. Make one on the right.</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {schedules.map((s) => (
                  <li key={s.id} className={`flex items-center gap-3 rounded-2xl px-4 py-2.5 ${draft?.id === s.id ? "bg-fill-2" : "bg-fill"}`}>
                    <button type="button" onClick={() => setDraft({ ...s })} className="min-w-0 flex-1 text-left">
                      <span className="block font-display text-lead font-medium text-fg">
                        {clockLabel(s.at)} · {SCHEDULE_LABELS[s.action]}
                      </span>
                      <span className="block truncate text-small text-fg-soft">
                        {daysLabel(s.days)} · {whereLabel(s.rooms)}
                      </span>
                    </button>
                    <Toggle
                      on={s.enabled}
                      label={`${clockLabel(s.at)} ${SCHEDULE_LABELS[s.action]} on`}
                      disabled={saving}
                      onChange={(enabled) => void commit(schedules.map((x) => (x.id === s.id ? { ...x, enabled } : x)))}
                    />
                  </li>
                ))}
              </ul>
            )}
            {!draft && (
              <Button variant="primary" className="self-start" onClick={() => setDraft({ ...NEW })}>
                <Plus className="size-5" aria-hidden />
                New schedule
              </Button>
            )}
            {error && <p className="text-body text-bad">{error}</p>}
          </div>

          {draft ? (
            <Editor draft={draft} rooms={rooms} onChange={setDraft} onChangeMode={setMode} />
          ) : (
            <p className="hidden self-center text-center text-body text-fg-soft wide:block">Tap a schedule to change it.</p>
          )}
        </div>
      </SheetBody>
      {draft && (
        <SheetFooter>
          {draft.id && (
            <Button
              variant="danger"
              disabled={saving}
              onClick={async () => {
                if (await commit(schedules.filter((s) => s.id !== draft.id))) setDraft(null);
              }}
            >
              <Trash2 className="size-5" aria-hidden />
              Delete
            </Button>
          )}
          <span className="flex-1" />
          <Button onClick={() => setDraft(null)} disabled={saving}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void saveDraft()} disabled={saving || draft.days.length === 0 || (draft.rooms !== "all" && draft.rooms.length === 0)}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </SheetFooter>
      )}
    </Sheet>
  );
}

/** The schedule being made or changed: time, days, what, where. */
function Editor({
  draft,
  rooms,
  onChange,
  onChangeMode,
}: {
  draft: Draft;
  rooms: string[];
  onChange: (d: Draft) => void;
  onChangeMode: (mode: LightMode) => void;
}) {
  const { action } = draft;
  const [h, m] = draft.at.split(":").map(Number);
  const pm = h >= 12;
  const hour12 = h % 12 === 0 ? 12 : h % 12;
  const setTime = (hour24: number, minute: number) =>
    onChange({ ...draft, at: `${String(((hour24 % 24) + 24) % 24).padStart(2, "0")}:${String(((minute % 60) + 60) % 60).padStart(2, "0")}` });
  const toggleDay = (d: number) =>
    onChange({ ...draft, days: draft.days.includes(d) ? draft.days.filter((x) => x !== d) : [...draft.days, d].sort() });
  const chosen = draft.rooms === "all" ? [] : draft.rooms;
  const toggleRoom = (r: string) =>
    onChange({ ...draft, rooms: chosen.includes(r) ? chosen.filter((x) => x !== r) : [...chosen, r] });

  return (
    <div className="flex flex-col gap-4 rounded-3xl bg-fill p-4">
      <div className="flex flex-wrap items-center gap-3">
        <Stepper label="Hour" value={String(hour12)} onLess={() => setTime(h - 1, m)} onMore={() => setTime(h + 1, m)} />
        <span className="font-display text-big text-fg">:</span>
        <Stepper
          label="Minute"
          value={String(m).padStart(2, "0")}
          onLess={() => setTime(h, m % 5 === 0 ? m - 5 : m - (m % 5))}
          onMore={() => setTime(h, m + 5 - (m % 5))}
        />
        <Segmented
          label="Morning or evening"
          value={pm ? "pm" : "am"}
          onChange={(v) => setTime(v === "pm" ? (h % 12) + 12 : h % 12, m)}
          options={[
            { value: "am", label: "AM" },
            { value: "pm", label: "PM" },
          ]}
        />
      </div>

      <Row label="Days">
        <div className="flex gap-1.5">
          {DAY_LETTERS.map((letter, d) => (
            <Chip key={d} label={DAY_NAMES[d]} active={draft.days.includes(d)} onClick={() => toggleDay(d)} round>
              {letter}
            </Chip>
          ))}
        </div>
        <div className="flex gap-1.5">
          <Chip label="Every day" active={draft.days.length === 7} onClick={() => onChange({ ...draft, days: EVERY_DAY })}>
            Every day
          </Chip>
          <Chip label="Weekdays" active={draft.days.join() === "1,2,3,4,5"} onClick={() => onChange({ ...draft, days: [1, 2, 3, 4, 5] })}>
            Weekdays
          </Chip>
          <Chip label="Weekends" active={draft.days.join() === "0,6"} onClick={() => onChange({ ...draft, days: [0, 6] })}>
            Weekends
          </Chip>
        </div>
      </Row>

      <Row label="Lights">
        <div className="flex flex-wrap gap-1.5">
          {ACTIONS.map((a) => (
            <Chip key={a} label={SCHEDULE_LABELS[a]} active={draft.action === a} onClick={() => onChange({ ...draft, action: a })}>
              {SCHEDULE_LABELS[a]}
            </Chip>
          ))}
          {isLightMode(action) && (
            <button
              type="button"
              onClick={() => onChangeMode(action)}
              className="inline-flex min-h-11 items-center gap-2 rounded-full px-2 text-small font-semibold text-fg-soft underline underline-offset-4 active:text-fg"
            >
              <SlidersHorizontal className="size-5" aria-hidden />
              Change what {ACTION_LABELS[action]} does
            </button>
          )}
        </div>
      </Row>

      <Row label="Where">
        <div className="flex flex-wrap gap-1.5">
          <Chip label="Whole house" active={draft.rooms === "all"} onClick={() => onChange({ ...draft, rooms: "all" })}>
            Whole house
          </Chip>
          {rooms.map((r) => (
            <Chip key={r} label={r} active={chosen.includes(r)} onClick={() => toggleRoom(r)}>
              {r}
            </Chip>
          ))}
        </div>
      </Row>
    </div>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-small font-semibold uppercase tracking-[0.1em] text-fg-soft">{label}</span>
      {children}
    </div>
  );
}

function Chip({
  label,
  active,
  onClick,
  round = false,
  children,
}: {
  label: string;
  active: boolean;
  onClick: () => void;
  round?: boolean;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      onClick={onClick}
      className={`flex min-h-11 items-center justify-center rounded-full text-small font-semibold transition-colors active:scale-95 ${
        round ? "w-11" : "px-4"
      } ${active ? "bg-accent text-on-accent" : "bg-fill-2 text-fg"}`}
    >
      {children}
    </button>
  );
}

function Stepper({ label, value, onLess, onMore }: { label: string; value: string; onLess: () => void; onMore: () => void }) {
  return (
    <div role="group" aria-label={label} className="flex items-center gap-1 rounded-full bg-fill-2 p-1">
      <button type="button" aria-label={`${label} earlier`} onClick={onLess} className="flex size-11 items-center justify-center rounded-full active:bg-fill">
        <Minus className="size-5 text-fg" aria-hidden />
      </button>
      <span className="w-12 text-center font-display text-big tabular-nums text-fg">{value}</span>
      <button type="button" aria-label={`${label} later`} onClick={onMore} className="flex size-11 items-center justify-center rounded-full active:bg-fill">
        <Plus className="size-5 text-fg" aria-hidden />
      </button>
    </div>
  );
}
