"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Backpack, ChevronLeft, ChevronRight, Star, Video } from "lucide-react";
import { useHousehold } from "@/components/app/Household";
import { useTextOn } from "@/components/common/ColorProvider";
import { useTimeZone } from "@/components/common/TimeZone";
import { ON_LIGHT } from "@/components/ui/Avatar";
import { Button, IconButton } from "@/components/ui/Button";
import { AsOf, EmptyState, SourceGate, Tile } from "@/components/ui/Tile";
import { Page } from "@/components/ui/Page";
import { useSchoolWeek } from "@/hooks/useHub";
import { useIdleReset } from "@/hooks/useIdleReset";
import { useNow } from "@/hooks/useNow";
import { zonedNow } from "@/lib/calendar/dates";
import { colorVar } from "@/lib/calendar/palette";
import { dateFormat } from "@/lib/intl";
import { useMounted } from "@/lib/prefs";
import type { ScheduleActivity, ScheduleKid } from "@/lib/tandem/types";
import {
  addDays,
  hourLabel,
  isoDate,
  layoutLane,
  mondayOf,
  parseIsoDate,
  restingMonday,
  schoolTitle,
  shortTime,
  toMinutes,
  visibleHours,
  weekRangeLabel,
  weekdays,
  type PlacedActivity,
} from "@/lib/tandem/week";
import { SchoolDay } from "./SchoolDay";

// School: Lincoln's and Ollie's Monday–Friday week from Tandem. Read-only (like
// Meals, spec D6): adding, editing and copying weeks stays in Tandem.
//
//   wide   the whole week as an hour grid, a lane per kid in each day, so both
//          days can be compared across the room. A line marks the current time.
//   phone  one day at a time as a list, which is what a kid actually wants:
//          "what do I have today, and what's next".
//
// A kid's lens narrows both to that kid. The week is held as an OFFSET from the
// resting week (this week, or next week on a weekend), so a screen left here
// rolls over to the new week by itself.

export function SchoolView() {
  const timeZone = useTimeZone();
  const { lens } = useHousehold();
  const now = useNow(timeZone);
  const [offset, setOffset] = useState(0);
  // The day a phone shows; null follows today (or Monday on another week).
  const [pickedDay, setPickedDay] = useState<string | null>(null);

  // During SSR there is no clock: a placeholder Monday keeps the hooks in order,
  // and nothing is fetched until the first client render, which has the date.
  const mounted = useMounted();
  const today = now ? isoDate(now) : mounted ? isoDate(zonedNow(timeZone)) : "2000-01-03";
  const monday = addDays(restingMonday(today), offset * 7);
  const week = useSchoolWeek(monday);

  useIdleReset(
    useCallback(() => {
      setOffset(0);
      setPickedDay(null);
    }, []),
  );

  const data = week.data;
  const configured = data?.configured ?? false;
  // While a week switch is in flight, keep the old week on screen, faded.
  const switching = data !== null && data.weekStart !== monday;
  const days = weekdays(data?.weekStart ?? monday);
  const kids = (data?.kids ?? []).filter(
    (k) => !lens?.tandemChild || k.child === lens.tandemChild,
  );
  const activities = (data?.activities ?? []).filter(
    (a) => !lens?.tandemChild || a.child === lens.tandemChild,
  );
  const day = pickedDay && days.includes(pickedDay) ? pickedDay : days.includes(today) ? today : days[0];
  const nowMinutes = now ? now.getHours() * 60 + now.getMinutes() : null;

  const step = (dir: number) => {
    setOffset((o) => o + dir);
    setPickedDay(null);
  };

  return (
    <Page
      title="School"
      eyebrow={weekLabel(today, monday) ?? "Week of"}
      controls={
        <>
          <span className="font-display text-lead font-medium text-fg">{weekRangeLabel(monday)}</span>
          <span className="flex items-center gap-1">
            <IconButton label="Previous week" onClick={() => step(-1)}>
              <ChevronLeft className="size-6" strokeWidth={2.25} aria-hidden />
            </IconButton>
            {/* Named for the week it goes back to: on a weekend that is next
                week, and "This week", greyed out under a heading that said
                "Next week", read as a button that wouldn't work. */}
            <Button size="sm" onClick={() => { setOffset(0); setPickedDay(null); }} disabled={offset === 0}>
              {weekLabel(today, restingMonday(today)) ?? "This week"}
            </Button>
            <IconButton label="Next week" onClick={() => step(1)}>
              <ChevronRight className="size-6" strokeWidth={2.25} aria-hidden />
            </IconButton>
          </span>
        </>
      }
    >
      <SourceGate state={week} configured={configured} app="Tandem" what="The kids' school week" rows={5}>
        <div className={`wide:h-full ${switching ? "opacity-40 transition-opacity" : ""}`}>
          {/* Phone: day pills, then that day as a list. */}
          <div className="flex flex-col gap-4 wide:hidden">
            <div className="grid grid-cols-5 gap-1.5" role="group" aria-label="Day">
              {days.map((d) => {
                const date = parseIsoDate(d);
                const active = d === day;
                return (
                  <button
                    key={d}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setPickedDay(d)}
                    className={`flex flex-col items-center rounded-2xl py-2 leading-none transition-colors ${
                      active ? "bg-accent text-on-accent" : "dock text-fg-soft"
                    }`}
                  >
                    <span className="text-tiny font-semibold uppercase">
                      {date ? WEEKDAY_SHORT.format(date) : null}
                    </span>
                    <span className="mt-1 font-display text-lead">{date?.getDate()}</span>
                    <span
                      className={`mt-1 size-1.5 rounded-full ${d === today ? "bg-spark" : "bg-transparent"}`}
                      aria-hidden
                    />
                  </button>
                );
              })}
            </div>
            <Tile
              tone="glass"
              bodyClassName="pt-5"
              stamp={<AsOf isStale={week.isStale} lastUpdated={week.lastUpdated} />}
            >
              <SchoolDay
                kids={kids}
                activities={activities.filter((a) => a.day === day)}
                nowMinutes={day === today ? nowMinutes : null}
              />
            </Tile>
          </div>

          {/* Wide: the week grid. */}
          <div className="hidden h-full wide:block">
            {activities.length === 0 ? (
              <Tile tone="glass" className="h-full">
                <EmptyState icon={Backpack} title="Nothing scheduled this week">
                  Add activities in Tandem and they&rsquo;ll show up here.
                </EmptyState>
              </Tile>
            ) : (
              <WeekGrid
                days={days}
                kids={kids}
                activities={activities}
                today={today}
                nowMinutes={nowMinutes}
              />
            )}
          </div>
        </div>
      </SourceGate>
    </Page>
  );
}

/** "Mon", "Tue": one formatter for every day pill and column heading. */
const WEEKDAY_SHORT = dateFormat({ weekday: "short" }, "en-US");

/** "This week" / "Next week" / "Last week" relative to today, else null. */
function weekLabel(today: string, monday: string): string | null {
  const weeks = Math.round(
    ((parseIsoDate(monday)?.getTime() ?? 0) - (parseIsoDate(mondayOf(today))?.getTime() ?? 0)) /
      (7 * 86_400_000),
  );
  return { [-1]: "Last week", 0: "This week", 1: "Next week" }[weeks] ?? null;
}

// ── The week grid (wide) ────────────────────────────────────────────────────

const AXIS_WIDTH = "4.5rem";

// How long a tapped block stays open before it folds back by itself.
const BLOCK_OPEN_MS = 8000;

function WeekGrid({
  days,
  kids,
  activities,
  today,
  nowMinutes,
}: {
  days: string[];
  kids: ScheduleKid[];
  activities: ScheduleActivity[];
  today: string;
  nowMinutes: number | null;
}) {
  const [firstHour, lastHour] = visibleHours(activities);
  const hours = Array.from({ length: lastHour - firstHour + 1 }, (_, i) => firstHour + i);
  const columns = `${AXIS_WIDTH} repeat(${days.length}, minmax(0, 1fr))`;

  // Blocks are placed in pixels, so measure the body and follow its size.
  // The root font size comes along too: it scales with the viewport, and a
  // block needs to know how many lines of text fit inside it.
  const bodyRef = useRef<HTMLDivElement>(null);
  const [bodyHeight, setBodyHeight] = useState(0);
  const [rem, setRem] = useState(16);
  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el) return;
    const observer = new ResizeObserver(() => {
      setBodyHeight(el.clientHeight);
      setRem(parseFloat(getComputedStyle(document.documentElement).fontSize) || 16);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  // The one block tapped open to show its time and full name (a short block
  // has room for neither). Tapping it again, another block or anywhere else in
  // the grid closes it; so does BLOCK_OPEN_MS without a touch.
  const [openId, setOpenId] = useState<string | null>(null);
  useEffect(() => {
    if (!openId) return;
    const timer = window.setTimeout(() => setOpenId(null), BLOCK_OPEN_MS);
    return () => window.clearTimeout(timer);
  }, [openId]);
  const toggle = useCallback((id: string) => setOpenId((cur) => (cur === id ? null : id)), []);

  // A little room above the first hour and below the last, so a block that
  // starts or ends there isn't cut by the tile's rounded edge and the hour
  // labels at the ends sit inside the tile.
  const pad = rem * 0.75;
  const pxPerMin = Math.max(0, bodyHeight - 2 * pad) / ((lastHour - firstHour) * 60);
  const y = (minutes: number) => pad + (minutes - firstHour * 60) * pxPerMin;
  const nowInView =
    nowMinutes !== null && nowMinutes >= firstHour * 60 && nowMinutes <= lastHour * 60;

  return (
    <div className="tile tile-glass flex h-full flex-col" onClick={() => setOpenId(null)}>
      {/* Day headers, each with its lane labels */}
      <div className="grid shrink-0 border-b border-line" style={{ gridTemplateColumns: columns }}>
        <div />
        {days.map((day) => {
          const isToday = day === today;
          const date = parseIsoDate(day);
          return (
            <div
              key={day}
              className={`flex flex-col gap-1.5 border-l border-line px-3 pb-2.5 pt-3 ${isToday ? "bg-fill" : ""}`}
            >
              <div className="flex items-baseline justify-center gap-2">
                <span className="text-small font-semibold uppercase tracking-wide text-fg-soft">
                  {date ? WEEKDAY_SHORT.format(date) : null}
                </span>
                <span
                  className={`rounded-full px-2.5 py-0.5 font-display text-lead font-medium leading-none ${
                    isToday ? "bg-accent text-on-accent" : "text-fg"
                  }`}
                  aria-current={isToday ? "date" : undefined}
                >
                  {date?.getDate()}
                </span>
              </div>
              {kids.length > 1 && (
                <div className="grid gap-2" style={{ gridTemplateColumns: `repeat(${kids.length}, minmax(0, 1fr))` }}>
                  {kids.map((kid) => (
                    <span
                      key={kid.child}
                      className="flex items-center justify-center gap-1.5 truncate text-tiny font-semibold text-fg-soft"
                    >
                      <span
                        aria-hidden
                        className="size-2.5 shrink-0 rounded-full shadow-[0_0_0_1.5px_rgba(255,255,255,0.6)]"
                        style={{ backgroundColor: `var(${colorVar(kid.color)})` }}
                      />
                      {kid.name}
                    </span>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Body: hour axis, then a column per day split into a lane per kid */}
      <div ref={bodyRef} className="grid min-h-0 flex-1" style={{ gridTemplateColumns: columns }}>
        <div className="relative">
          {bodyHeight > 0 &&
            hours.map((hour) => (
              <span
                key={hour}
                className="absolute right-2.5 -translate-y-1/2 whitespace-nowrap text-tiny tabular-nums text-fg-faint"
                style={{ top: y(hour * 60) }}
              >
                {hourLabel(hour)}
              </span>
            ))}
        </div>

        {days.map((day) => {
          const past = day < today;
          const isToday = day === today;
          return (
            <div
              key={day}
              className={`relative grid border-l border-line ${isToday ? "bg-fill" : ""}`}
              style={{ gridTemplateColumns: `repeat(${Math.max(kids.length, 1)}, minmax(0, 1fr))` }}
            >
              {bodyHeight > 0 &&
                hours.map((hour) => (
                  <div
                    key={hour}
                    aria-hidden
                    className="pointer-events-none absolute inset-x-0 border-t border-line"
                    style={{ top: y(hour * 60) }}
                  />
                ))}
              {kids.map((kid, i) => (
                <div
                  key={kid.child}
                  role="group"
                  aria-label={`${kid.name}, ${day}`}
                  className={`relative ${i > 0 ? "border-l border-dashed border-line" : ""}`}
                >
                  {bodyHeight > 0 &&
                    layoutLane(
                      activities.filter((a) => a.day === day && a.child === kid.child),
                    ).map((item) => (
                      <Block
                        key={item.activity.id}
                        item={item}
                        kid={kid}
                        top={y(toMinutes(item.activity.start))}
                        height={(toMinutes(item.activity.end) - toMinutes(item.activity.start)) * pxPerMin}
                        rem={rem}
                        over={past || (isToday && nowMinutes !== null && nowMinutes >= toMinutes(item.activity.end))}
                        open={openId === item.activity.id}
                        onToggle={toggle}
                      />
                    ))}
                </div>
              ))}
              {/* The current time, across today's column, over the blocks. */}
              {isToday && nowInView && bodyHeight > 0 && (
                <div
                  aria-hidden
                  className="pointer-events-none absolute inset-x-0 z-10 flex -translate-y-1/2 items-center"
                  style={{ top: y(nowMinutes) }}
                >
                  <span className="-ml-1.5 size-3 shrink-0 rounded-full bg-spark shadow-[0_0_0_2px_rgba(0,0,0,0.25)]" />
                  <span className="h-[3px] flex-1 bg-spark shadow-[0_0_0_1px_rgba(0,0,0,0.2)]" />
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/**
 * One activity in a kid's lane. A tall block shows its name and time; a short
 * one shows the name alone. Tapping any block opens it: it rises above its
 * neighbours, grows to fit, and shows the full name and the time.
 */
function Block({
  item,
  kid,
  top,
  height,
  rem,
  over,
  open,
  onToggle,
}: {
  item: PlacedActivity;
  kid: ScheduleKid;
  top: number;
  height: number;
  /** The root font size in px, to know how many lines fit. */
  rem: number;
  /** Already over (an earlier day, or earlier today): faded back. */
  over: boolean;
  /** Tapped open: show everything, above whatever it overlaps. */
  open: boolean;
  onToggle: (id: string) => void;
}) {
  const textOn = useTextOn();
  const { activity, column, columns } = item;
  const color = `var(${colorVar(kid.color)})`;
  const h = Math.max(height - 3, rem);
  const range = `${shortTime(activity.start)} – ${shortTime(activity.end)}`;
  const { title, canceled, live } = schoolTitle(activity);
  // Two lines of stamp text plus padding need about 2.9rem; below that the
  // name alone, centered.
  const roomy = h >= rem * 2.9;
  const showRange = roomy || open;

  return (
    <button
      type="button"
      aria-label={`${title}, ${kid.name}, ${range}${live ? ", live lesson" : ""}${canceled ? ", canceled" : ""}${activity.important ? ", important" : ""}`}
      aria-expanded={open}
      onClick={(e) => {
        // The grid closes an open block on any tap; this one decides for itself.
        e.stopPropagation();
        onToggle(activity.id);
      }}
      className={`absolute flex flex-col overflow-hidden rounded-xl px-2.5 text-left leading-tight ${
        showRange ? "py-1.5" : "justify-center py-0"
      } ${open ? "z-20" : ""} ${canceled ? "opacity-40" : over && !open ? "opacity-55" : ""}`}
      style={{
        top: top + 1,
        // Open, it grows to fit its text but never shrinks below its slot.
        height: open ? undefined : h,
        minHeight: open ? h : undefined,
        left: `calc(${(column / columns) * 100}% + 3px)`,
        width: `calc(${100 / columns}% - 6px)`,
        // Every block is the kid's own color, solid: the week reads by color
        // from across the room. An important one adds a star and a white rim.
        backgroundColor: color,
        color: textOn(kid.color) === "dark" ? ON_LIGHT : "#ffffff",
        // Open, it also casts a shadow so it reads as lifted over its neighbours.
        boxShadow:
          [
            activity.important ? "0 0 0 2px rgba(255,255,255,0.9)" : "",
            open ? "0 0.5rem 1.5rem rgba(0,0,0,0.35)" : "",
          ]
            .filter(Boolean)
            .join(", ") || undefined,
      }}
    >
      <span className="flex min-w-0 items-center gap-1 text-tiny font-semibold">
        {activity.important && <Star className="size-3.5 shrink-0 fill-current" aria-hidden />}
        {live && <Video className="size-3.5 shrink-0" strokeWidth={2.5} aria-hidden />}
        <span className={`${open ? "break-words" : "truncate"} ${canceled ? "line-through decoration-2" : ""}`}>
          {title}
        </span>
      </span>
      {showRange && (
        <span className={`text-tiny tabular-nums ${open ? "" : "truncate opacity-80"}`}>
          {canceled ? `Canceled · ${range}` : range}
        </span>
      )}
    </button>
  );
}
