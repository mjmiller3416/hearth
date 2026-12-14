"use client";

import { ON_LIGHT } from "@/components/ui/Avatar";
import { Check, Home, RotateCcw, Sparkles } from "lucide-react";
import { NameIcon } from "./choreIcons";
import { Burst, cheerFor, toneMap } from "./fun";
import type { Completion, Room } from "@/lib/tada/types";
import type { CleanSession } from "@/hooks/useHub";
import { colorVar } from "@/lib/calendar/palette";
import { dateFormat } from "@/lib/intl";
import { useTextOn } from "@/components/common/ColorProvider";
import { useTimeZone } from "@/components/common/TimeZone";
import { Button } from "@/components/ui/Button";

// The cleaning session's pieces (spec §4.2, D4): the room picker, the ONE task
// with its Done target, and done-today.
//
// D4 is the load-bearing rule here and it survives the redesign untouched: the
// session shows the single task Tada! picked and nothing about what's left. No
// queue, no count, no "up next", no progress. If a change to these components
// makes the amount of undone work visible, that change is wrong.

/** "Whole house" or one room. Each room's picture sits on its own candy color
 * (`toneMap`, decoration only: it says nothing about what's left). On a
 * wide screen they wrap (the family has nine rooms; a strip that scrolls
 * sideways hides most of them on the wall). */
export function RoomPicker({
  rooms,
  activeRoomId,
  onSelect,
}: {
  rooms: Room[];
  activeRoomId: string | null;
  onSelect: (roomId: string | null) => void;
}) {
  const pill = (active: boolean) =>
    `flex min-h-11 shrink-0 items-center gap-2 rounded-full pl-1.5 pr-4 text-small font-semibold leading-none transition-[background-color,transform] active:scale-95 ${
      active ? "bg-accent text-on-accent shadow-[0_0.5rem_1.2rem_-0.6rem_rgba(6,10,40,0.6)]" : "bg-fill text-fg"
    }`;
  const toneOf = toneMap(rooms.map((r) => r.name));
  const bubble = (active: boolean) =>
    `flex size-8 items-center justify-center rounded-full transition-transform ${active ? "scale-110" : ""}`;
  return (
    <div className="scroll-strip -mx-4 flex items-center gap-2 px-4 wide:mx-0 wide:flex-wrap wide:px-0" role="group" aria-label="Room">
      <button
        type="button"
        aria-pressed={activeRoomId === null}
        onClick={() => onSelect(null)}
        className={pill(activeRoomId === null)}
      >
        <span className={bubble(activeRoomId === null)} style={{ backgroundColor: "#ffc531", color: "#3a2600" }}>
          <Home className="size-[1.1rem]" strokeWidth={2.25} aria-hidden />
        </span>
        Whole house
      </button>
      {rooms.map((room) => {
        const active = room.id === activeRoomId;
        return (
          <button
            key={room.id}
            type="button"
            aria-pressed={active}
            onClick={() => onSelect(room.id)}
            className={pill(active)}
          >
            <span
              className={bubble(active)}
              style={{ backgroundColor: toneOf(room.name).bg, color: toneOf(room.name).ink }}
            >
              <NameIcon name={room.name} kind="room" className="size-[1.1rem]" strokeWidth={2.25} />
            </span>
            {room.name}
          </button>
        );
      })}
    </div>
  );
}

/**
 * The session itself: the one task, large and alone, with a single Done
 * target; then a brief cheer ("Sparkling!") with a burst and Undo; or a calm rest state. `compact` is the
 * Today card (the task on the left, Done on the right); the Chores page gives
 * it the room it deserves.
 */
export function CleanTask({
  session,
  compact = false,
}: {
  session: CleanSession;
  compact?: boolean;
}) {
  const textOn = useTextOn();
  const { task, justDone, adult, roomName, error, switching } = session;
  // A room was just picked and its task isn't in yet: what shows is still the
  // scope before it, so it is faded and its Done is off (the hook refuses it
  // too). Tapped in that moment, Done used to complete the other room's task.
  const waiting = switching ? "opacity-40 transition-opacity" : "";
  const color = adult?.color ?? null;
  const fill = color ? `var(${colorVar(color)})` : "var(--color-accent)";
  const onFill = color ? (textOn(color) === "dark" ? ON_LIGHT : "#ffffff") : "var(--color-on-accent)";
  // Keyed so each swap cross-fades in (spec §7).
  const key = justDone ? `done-${justDone.task.id}` : task ? `task-${task.id}` : `rest-${session.roomId ?? "all"}`;

  if (compact) {
    return (
      <div key={key} className={`animate-fade ${waiting}`}>
        <div className="flex items-center gap-4">
          <div className="min-w-0 flex-1">
            {justDone ? (
              <>
                <p className="text-tiny font-bold uppercase tracking-[0.14em] text-fg-soft">Nice.</p>
                <p className="font-display text-lead leading-tight text-fg-soft line-through">
                  {justDone.task.name}
                </p>
              </>
            ) : task ? (
              <>
                {task.room && (
                  <p className="text-tiny font-bold uppercase tracking-[0.14em] text-fg-soft">
                    {task.room}
                  </p>
                )}
                <h3 className="text-balance font-display text-big font-medium leading-tight text-fg">{task.name}</h3>
              </>
            ) : (
              <p className="flex items-center gap-2.5 font-display text-lead leading-tight text-fg">
                <Sparkles className="size-7 shrink-0 text-spark" strokeWidth={2} aria-hidden />
                All caught up.
              </p>
            )}
          </div>
          {justDone ? (
            <Button onClick={session.undo} disabled={!justDone.canUndo}>
              <RotateCcw className="size-4" strokeWidth={2.25} aria-hidden />
              Undo
            </Button>
          ) : task ? (
            <button
              type="button"
              onClick={session.complete}
              disabled={!adult || switching}
              aria-label={`Done: ${task.name}`}
              className="flex size-16 shrink-0 items-center justify-center rounded-full shadow-[0_0_0_3px_rgba(255,255,255,0.8)] transition-transform active:scale-90 disabled:opacity-50"
              style={{ backgroundColor: fill, color: onFill }}
            >
              <Check className="size-7" strokeWidth={3} aria-hidden />
            </button>
          ) : null}
        </div>
        {error && (
          <p className="pt-2 text-small text-bad" role="status">
            {error}
          </p>
        )}
      </div>
    );
  }

  return (
    <div
      key={key}
      className={`flex h-full animate-fade flex-col items-center justify-center gap-7 py-6 text-center ${waiting}`}
    >
      {justDone ? (
        <>
          <span className="relative">
            <span
              className="flex size-24 animate-pop items-center justify-center rounded-full shadow-[0_0_0_4px_rgba(255,255,255,0.8)] wide:size-32"
              style={{ backgroundColor: fill, color: onFill }}
            >
              <Check className="size-12 wide:size-16" strokeWidth={2.75} aria-hidden />
            </span>
            <Burst scale={2.6} />
          </span>
          <div>
            <p className="animate-pop font-display text-huge font-medium text-fg">
              {cheerFor(justDone.task.id, "clean")}
            </p>
            <p className="mt-1 text-balance text-body text-fg-soft">{justDone.task.name}</p>
          </div>
          <Button onClick={session.undo} disabled={!justDone.canUndo}>
            <RotateCcw className="size-4" strokeWidth={2.25} aria-hidden />
            Undo
          </Button>
        </>
      ) : task ? (
        <>
          <div className="flex flex-col items-center">
            {task.room && <RoomBadge room={task.room} rooms={session.rooms} />}
            <h3 className="text-balance font-display text-huge font-medium leading-tight text-fg wide:text-giant">
              {task.name}
            </h3>
          </div>
          {/* Disabled when the acting adult can't be resolved (HEARTH_ADULT_ID
              missing from TADA_MEMBERS): better visibly off than a dead tap. */}
          <button
            type="button"
            onClick={session.complete}
            disabled={!adult || switching}
            aria-label={`Done: ${task.name}`}
            className="group flex flex-col items-center gap-2.5 disabled:opacity-50"
          >
            <span className="relative flex items-center justify-center">
              <span
                className="done-glow absolute inset-0 rounded-full"
                style={{ backgroundColor: fill }}
                aria-hidden
              />
              <span
                className="relative flex size-24 items-center justify-center rounded-full shadow-[0_0_0_4px_rgba(255,255,255,0.85),0_1.5rem_3rem_-1rem_rgba(6,10,40,0.7)] transition-transform group-active:scale-95 wide:size-32"
                style={{ backgroundColor: fill, color: onFill }}
              >
                <Check className="size-12 wide:size-16" strokeWidth={2.75} aria-hidden />
              </span>
            </span>
            <span className="text-lead font-semibold text-fg">Done</span>
          </button>
        </>
      ) : (
        <>
          <span className="flex size-28 animate-pop items-center justify-center rounded-full bg-fill-2 wide:size-32">
            <Sparkles className="fun-wiggle size-16 text-spark" strokeWidth={1.5} aria-hidden />
          </span>
          <p className="text-balance font-display text-huge leading-tight text-fg">
            {roomName ? `All caught up in the ${roomName}.` : "All caught up."}
          </p>
        </>
      )}
      {error && (
        <p className="text-small text-bad" role="status">
          {error}
        </p>
      )}
    </div>
  );
}

/** The room a task is in, as a pill with its picture (the full session only). */
function RoomBadge({ room, rooms }: { room: string; rooms: Room[] }) {
  const tone = toneMap(rooms.map((r) => r.name))(room);
  return (
    <span className="mb-4 inline-flex items-center gap-2 rounded-full bg-fill py-1.5 pl-1.5 pr-4 text-small font-bold uppercase tracking-[0.14em] text-fg">
      <span
        className="flex size-8 items-center justify-center rounded-full"
        style={{ backgroundColor: tone.bg, color: tone.ink }}
      >
        <NameIcon name={room} kind="room" className="size-[1.1rem]" strokeWidth={2.25} />
      </span>
      {room}
    </span>
  );
}

/**
 * What's been finished today, newest first. A celebration, never a tally: no
 * total, no denominator, no progress bar (D4).
 */
export function DoneToday({ completions, rooms }: { completions: Completion[]; rooms: Room[] }) {
  const timeZone = useTimeZone();
  // One formatter for the whole list, not one built per row.
  const clock = dateFormat({ hour: "numeric", minute: "2-digit", timeZone });
  // The same colors the room pills use; a task with no room gets one from its name.
  const toneOf = toneMap(rooms.map((r) => r.name));
  if (completions.length === 0) {
    return <p className="text-body text-fg-soft">Nothing yet today. The first one lands here.</p>;
  }
  return (
    <ul className="flex flex-col gap-2">
      {completions.map((c) => {
        return (
          <li key={c.completionId} className="flex animate-rise items-center gap-3 rounded-2xl bg-fill py-2.5 pl-2.5 pr-3.5">
            <span className="relative shrink-0">
              <span
                className="flex size-11 -rotate-6 items-center justify-center rounded-xl shadow-[inset_0_-0.2rem_0_rgba(0,0,0,0.16)]"
                style={{ backgroundColor: toneOf(c.room ?? c.taskName).bg, color: toneOf(c.room ?? c.taskName).ink }}
                aria-hidden
              >
                {c.room ? (
                  <NameIcon name={c.room} kind="room" className="size-6" />
                ) : (
                  <Sparkles className="size-6" strokeWidth={2} aria-hidden />
                )}
              </span>
              <span
                className="absolute -bottom-1 -right-1 flex size-5 items-center justify-center rounded-full bg-white text-[#141a33] shadow-[0_0_0_2px_rgba(255,255,255,0.6)]"
                aria-hidden
              >
                <Check className="size-3.5" strokeWidth={3.5} />
              </span>
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-body font-medium text-fg">{c.taskName}</span>
              {c.room && <span className="block text-tiny text-fg-soft">{c.room}</span>}
            </span>
            <span className="shrink-0 text-tiny tabular-nums text-fg-soft">
              {clock.format(new Date(c.completedAt))}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
