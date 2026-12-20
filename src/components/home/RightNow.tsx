"use client";

import type { CSSProperties, ReactNode } from "react";
import { BookOpen, CookingPot } from "lucide-react";
import { useTextOn } from "@/components/common/ColorProvider";
import { Button } from "@/components/ui/Button";
import { WeatherLine } from "@/components/weather/Weather";
import { ChristmasCountdown } from "@/components/app/Season";
import { colorVar } from "@/lib/calendar/palette";
import { dateFormat } from "@/lib/intl";
import type { HouseholdMember } from "@/lib/household";
import type { PlannedMeal } from "@/lib/spoon/types";
import type { WeatherPayload } from "@/lib/weather/types";

// "Right now": the left column of a personal page (2026-12-14 handoff, 2.1).
// The family view keeps the photo, the clock and dinner; under a lens that
// column becomes this panel in the person's own color, so the switch reads
// from across the room: a large greeting with their name, the clock, date and
// weather (smaller than on the family view), ONE next thing for them (on a
// white card, with its action), and dinner as one slim row.
//
// The color is a solid background-color with literal white/black washes on
// top (a gradient built from a member's CSS variable is what the wall's
// WebView once dropped). Text is dark on a light member color (`.paper`'s
// tokens) and white on a dark one (`.on-color`), as the color picker decided.

export function RightNow({
  member,
  greeting,
  instant,
  timeZone,
  weather,
  next,
  dinner,
  onOpenDinner,
  className = "",
}: {
  member: HouseholdMember;
  /** "Good evening, Mitchell". */
  greeting: string;
  /** The current instant (null before the clock is known). */
  instant: Date | null;
  timeZone?: string;
  weather: WeatherPayload | null;
  /** The one next thing, already chosen for this person and this hour. */
  next: ReactNode;
  /** Tonight's dinner, when one is planned. */
  dinner: PlannedMeal | null;
  /** Opens the recipe; left out (a kid's page) to show the name only. */
  onOpenDinner?: (meal: PlannedMeal) => void;
  className?: string;
}) {
  const textOn = useTextOn();
  const dark = textOn(member.color) === "dark";
  const style: CSSProperties = {
    backgroundColor: `var(${colorVar(member.color)})`,
    backgroundImage:
      "radial-gradient(120% 60% at 0% 0%, rgba(255,255,255,0.3) 0%, rgba(255,255,255,0) 62%), linear-gradient(180deg, rgba(0,0,0,0) 45%, rgba(0,0,0,0.18) 100%)",
  };
  const time = instant ? dateFormat({ hour: "numeric", minute: "2-digit", timeZone }).format(instant) : " ";
  const date = instant ? dateFormat({ weekday: "long", month: "long", day: "numeric", timeZone }).format(instant) : " ";

  return (
    <section
      aria-label={`Right now for ${member.name}`}
      className={`tile relative flex min-h-0 flex-col gap-4 p-5 wide:gap-5 wide:p-7 ${dark ? "paper" : "on-color"} ${className}`}
      style={style}
    >
      <div>
        <h1 className="text-balance font-display text-huge font-medium leading-[1.05] text-fg">{greeting}</h1>
        <p className="mt-2 flex flex-wrap items-baseline gap-x-3 font-display text-big text-fg">
          <span className="font-light tabular-nums">{time}</span>
          <span className="text-lead">{date}</span>
        </p>
        <WeatherLine weather={weather} className="mt-1 !text-lead" />
        <ChristmasCountdown />
      </div>

      <div className="paper min-h-0 shrink overflow-hidden rounded-[1.5rem] p-4 shadow-[0_0.75rem_2rem_-1rem_rgba(6,10,40,0.45)] wide:p-5">
        <p className="mb-2 text-tiny font-bold uppercase tracking-[0.14em] text-fg-faint">Right now</p>
        {next}
      </div>

      {dinner && (
        <div className="mt-auto flex shrink-0 items-center gap-3 rounded-2xl bg-fill py-2 pl-3 pr-2">
          <CookingPot className="size-5 shrink-0 text-fg-soft" strokeWidth={2.2} aria-hidden />
          <span className="min-w-0 flex-1">
            <span className="block text-tiny font-bold uppercase tracking-[0.12em] text-fg-soft">Tonight&rsquo;s dinner</span>
            <span className="block truncate text-body font-semibold text-fg">{dinner.name}</span>
          </span>
          {onOpenDinner && (
            <Button size="sm" onClick={() => onOpenDinner(dinner)}>
              <BookOpen className="size-4" strokeWidth={2.5} aria-hidden />
              Recipe
            </Button>
          )}
        </div>
      )}
    </section>
  );
}

/** One line of the next thing: a small label, the thing, and a detail under it. */
export function NextLine({
  eyebrow,
  title,
  detail,
  marker,
  action,
}: {
  eyebrow?: ReactNode;
  title: ReactNode;
  detail?: ReactNode;
  /** A dot or icon before the title (a notification's level). */
  marker?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="flex items-center gap-3">
      <div className="min-w-0 flex-1">
        {eyebrow && <p className="text-small font-semibold text-fg-soft">{eyebrow}</p>}
        <p className="flex items-center gap-2 font-display text-big font-medium leading-tight text-fg">
          {marker}
          <span className="line-clamp-2">{title}</span>
        </p>
        {detail && <p className="mt-0.5 line-clamp-2 text-body text-fg-soft">{detail}</p>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
}
