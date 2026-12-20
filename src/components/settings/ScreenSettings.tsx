"use client";

import { useState, type ReactNode } from "react";
import { Minus, Plus } from "lucide-react";
import { useEmber } from "@/components/ember/Ember";
import { Button, IconButton, Segmented, Toggle } from "@/components/ui/Button";
import { FACE_SWITCH_ENABLED, NIGHT_END, NIGHT_START } from "@/lib/config";
import { setPref, useChosenWall, useDeviceClass, usePref } from "@/lib/prefs";
import {
  clockLabel,
  DEFAULT_SCREEN_SCHEDULE,
  formatScreenSchedule,
  parseScreenSchedule,
  SCREEN_SCHEDULE_STEP_MIN,
  shiftTime,
} from "@/lib/screenSchedule";
import { shortTime } from "@/lib/tandem/week";
import { FaceSwitchRow } from "./FaceSettings";
import { ScreenSpeakerSetting } from "./MusicSettings";

// Settings that belong to THIS screen (kept in this browser, see lib/prefs).
// What is changed day to day is the This screen card (`ThisScreenSettings`);
// what is set once per device (its kind, the speaker keeper) sits in Setup
// (`ScreenSetup`).

/** One time of day: its label above, a button either side to move it a quarter hour. */
function TimeStep({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <div className="page-keep rounded-2xl bg-fill px-3 py-2">
      <p className="text-small text-fg-soft">{label}</p>
      <div className="flex items-center gap-2">
        <IconButton
          label={`${label}: earlier`}
          variant="secondary"
          onClick={() => onChange(shiftTime(value, -SCREEN_SCHEDULE_STEP_MIN))}
        >
          <Minus className="size-5" strokeWidth={2.5} aria-hidden />
        </IconButton>
        <span className="min-w-0 flex-1 whitespace-nowrap text-center font-display text-lead tabular-nums text-fg">
          {clockLabel(value)}
        </span>
        <IconButton
          label={`${label}: later`}
          variant="secondary"
          onClick={() => onChange(shiftTime(value, SCREEN_SCHEDULE_STEP_MIN))}
        >
          <Plus className="size-5" strokeWidth={2.5} aria-hidden />
        </IconButton>
      </div>
    </div>
  );
}

/** A setting's row: its name (and one helper line) on the left, its control on the right. */
function Row({ name, help, children }: { name: string; help?: string | null; children: ReactNode }) {
  return (
    <div className="page-keep flex items-center justify-between gap-4">
      <div className="min-w-0">
        <p className="text-body text-fg">{name}</p>
        {help && <p className="text-small text-fg-faint">{help}</p>}
      </div>
      {children}
    </div>
  );
}

/**
 * This screen: appearance, the off hours, the face switch (walls) and "Play
 * music on this screen". Must fit one page of the wall at 1920×1080.
 */
export function ThisScreenSettings() {
  const theme = usePref("theme") ?? "auto";
  const device = useDeviceClass();
  const schedule = parseScreenSchedule(usePref("screenOff"));
  const bridge = useEmber().status?.configured ?? false;

  return (
    <div className="space-y-4">
      <div className="page-keep space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-body text-fg">Appearance</span>
          <Segmented
            label="Appearance"
            value={theme}
            onChange={(v) => setPref("theme", v === "auto" ? null : v)}
            options={[
              { value: "auto", label: "Auto" },
              { value: "light", label: "Light" },
              { value: "dark", label: "Evening" },
            ]}
          />
        </div>
        <p className="text-small text-fg-faint">
          {device === "wall"
            ? `Auto turns to Evening from ${shortTime(NIGHT_START)} PM to ${shortTime(NIGHT_END)} AM.`
            : "Auto follows this device's own light or dark setting."}
        </p>
      </div>

      <div className="space-y-2 border-t border-line pt-4">
        <Row
          name="Turn off on a schedule"
          help={schedule ? "Goes dark between these times. A touch wakes it." : "Stays on around the clock."}
        >
          <Toggle
            label="Turn this screen off on a schedule"
            on={schedule !== null}
            onChange={(on) => setPref("screenOff", on ? formatScreenSchedule(DEFAULT_SCREEN_SCHEDULE) : null)}
          />
        </Row>
        {schedule && (
          <div className="grid grid-cols-2 gap-2">
            <TimeStep
              label="Off at"
              value={schedule.off}
              onChange={(off) => setPref("screenOff", formatScreenSchedule({ ...schedule, off }))}
            />
            <TimeStep
              label="Back on at"
              value={schedule.on}
              onChange={(on) => setPref("screenOff", formatScreenSchedule({ ...schedule, on }))}
            />
          </div>
        )}
      </div>

      {/* Hidden while the face switch is off for everyone (FACE_SWITCH_ENABLED). */}
      {FACE_SWITCH_ENABLED && device === "wall" && bridge && (
        <div className="border-t border-line pt-4">
          <FaceSwitchRow />
        </div>
      )}

      <ScreenSpeakerSetting />
    </div>
  );
}

type Kind = "auto" | "wall" | "personal";

/**
 * Setup → Screens: what kind of screen this is, keeping its Bluetooth speaker
 * awake (shared screens), and how to add another.
 *
 * Guard: on the screen that has been TOLD it is the wall (`useChosenWall`),
 * changing the kind asks first. Penelope speaks a puck's answers, the camera
 * switches pages and the room's volume is taken only there, and "Auto" clears
 * the stored value all of that needs.
 */
export function ScreenSetup() {
  const forced = (usePref("device") ?? "auto") as Kind;
  const device = useDeviceClass();
  const chosenWall = useChosenWall();
  const speakerAwake = usePref("speakerAwake") !== "off";
  const [pending, setPending] = useState<Kind | null>(null);

  const apply = (v: Kind) => {
    setPending(null);
    setPref("device", v === "auto" ? null : v);
  };

  return (
    <div className="space-y-4">
      <div className="page-keep space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-body text-fg">This screen is</span>
          <Segmented
            label="Screen type"
            value={pending ?? forced}
            onChange={(v) => (chosenWall && v !== "wall" ? setPending(v) : apply(v))}
            options={[
              { value: "auto", label: "Auto" },
              { value: "wall", label: "Shared" },
              { value: "personal", label: "Mine" },
            ]}
          />
        </div>
        {pending ? (
          <div className="space-y-2 rounded-2xl bg-fill px-4 py-3" role="alert">
            <p className="text-small text-fg">
              This is the wall. Changing this stops Penelope speaking here and the face switch.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="danger" onClick={() => apply(pending)}>
                Change it
              </Button>
              <Button size="sm" variant="primary" onClick={() => setPending(null)}>
                Keep it
              </Button>
            </div>
          </div>
        ) : (
          <p className="text-small text-fg-faint">
            {device === "wall"
              ? "Shared: goes back to Today when left alone and types with the on-screen keyboard."
              : "Mine: stays where you left it and remembers who's looking."}
            {forced === "auto" ? " Hearth guessed this." : ""}
          </p>
        )}
      </div>

      {device === "wall" && (
        <div className="border-t border-line pt-4">
          <Row
            name="Keep the speaker awake"
            help={speakerAwake ? "Stops a Bluetooth speaker switching itself off when it's quiet." : "Off: the speaker may switch itself off when it's quiet."}
          >
            <Toggle
              label="Keep the speaker awake"
              on={speakerAwake}
              onChange={(on) => setPref("speakerAwake", on ? null : "off")}
            />
          </Row>
        </div>
      )}

      <p className="page-keep border-t border-line pt-4 text-small text-fg-soft">
        To add a phone or tablet, open Hearth on it once with{" "}
        <code className="rounded-md bg-fill px-1.5 py-0.5 text-[0.9em]">/setup?token=…</code> after the address.
      </p>
    </div>
  );
}
