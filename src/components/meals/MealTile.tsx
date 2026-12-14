"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Check, ChevronLeft, ChevronRight } from "lucide-react";
import type { PlannedMeal } from "@/lib/spoon/types";
import { planDay } from "@/lib/spoon/format";
import { MealMeta } from "./MealCardPanel";
import { MealImage } from "./mealVisuals";

// One planned meal as a picture: the photo (or the meal's color and glyph) fills
// the tile, with the day, the name and the two facts that matter laid over it.
// Tapping opens the recipe. "Cooked" is the one write, and because it can't be
// undone from Hearth it takes two taps: the first arms it ("Sure?"), the second
// does it. A stray touch on the wall can't drop tonight's dinner off the plan.
//
// While the plan is being arranged (2026-12-14, so Maryann can reorder dinners
// from the wall) the tile shows its place in the line and two big buttons to
// move it earlier or later instead of "Cooked", and a tap doesn't open it.

/** The two-tap "Cooked" control. Disarms itself after a few seconds. */
export function CookedButton({
  name,
  onCook,
  className = "",
}: {
  name: string;
  onCook: () => void;
  className?: string;
}) {
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(false), 4000);
    return () => clearTimeout(t);
  }, [armed]);

  return (
    <button
      type="button"
      onClick={() => {
        if (armed) onCook();
        else setArmed(true);
      }}
      aria-label={armed ? `Confirm: ${name} is cooked` : `Mark ${name} cooked`}
      className={`flex min-h-10 items-center gap-1.5 rounded-full px-4 text-small font-semibold leading-none transition-colors active:scale-95 ${
        armed ? "bg-spark text-night" : "bg-white/25 text-white"
      } ${className}`}
    >
      <Check className="size-4" strokeWidth={3} aria-hidden />
      {armed ? "Sure?" : "Cooked"}
    </button>
  );
}

/** The arrange-mode controls a tile gets: its place and the two moves. */
export interface ArrangeControls {
  /** 0-based place among the meals showing. */
  index: number;
  count: number;
  onEarlier: () => void;
  onLater: () => void;
}

/** A round move button on a meal tile, big enough for a finger on the wall. */
function MoveButton({
  label,
  disabled,
  onClick,
  children,
}: {
  label: string;
  disabled: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      className="flex size-12 items-center justify-center rounded-full bg-white text-night shadow-tile transition-transform active:scale-90 disabled:opacity-30 wide:size-14"
    >
      {children}
    </button>
  );
}

export function MealTile({
  meal,
  today,
  onOpen,
  onCook,
  arrange,
}: {
  meal: PlannedMeal;
  /** Household-zone "now", for the day label. */
  today: Date;
  onOpen: () => void;
  onCook: () => void;
  /** Set while the plan is being arranged. */
  arrange?: ArrangeControls;
}) {
  const day = planDay(meal.scheduledDate, today);
  const tonight = day.offset === 0;
  return (
    // "Cooked" is a sibling of the open button, not nested inside it.
    <div className="on-color relative">
      <button
        type="button"
        onClick={arrange ? undefined : onOpen}
        tabIndex={arrange ? -1 : undefined}
        aria-label={arrange ? meal.name : `Open ${meal.name}`}
        className={`relative block h-48 w-full overflow-hidden rounded-[1.5rem] text-left shadow-tile transition-transform wide:h-[13.5rem] ${
          arrange ? "cursor-default ring-4 ring-white/70" : "active:scale-[0.98]"
        }`}
      >
        <MealImage id={meal.mealId} name={meal.name} imageUrl={meal.imageUrl} iconClassName="size-20 -translate-y-[3.1rem] translate-x-[5.6rem] opacity-85" />
        <span className="absolute inset-0 bg-gradient-to-t from-black/85 via-black/35 via-50% to-transparent" aria-hidden />
        <span
          className={`absolute left-3 top-3 rounded-full px-3 py-1.5 text-tiny font-bold uppercase leading-none tracking-wide ${
            tonight ? "bg-spark text-night" : "bg-black/35 text-white"
          }`}
        >
          {day.sub && !tonight ? `${day.label} · ${day.sub}` : day.label}
        </span>
        <span className="absolute inset-x-0 bottom-0 flex flex-col gap-1.5 p-4 pr-[7.25rem]">
          <span className="line-clamp-2 font-display text-lead font-medium leading-tight text-white">
            {meal.name}
          </span>
          <MealMeta totalTime={meal.totalTime} sideDishCount={meal.sideDishCount} />
        </span>
      </button>
      {arrange ? (
        <>
          <span
            className="absolute right-3 top-3 flex size-9 items-center justify-center rounded-full bg-white font-display text-body font-semibold text-night"
            aria-hidden
          >
            {arrange.index + 1}
          </span>
          <span className="absolute bottom-3 right-3 flex gap-2">
            <MoveButton
              label={`Move ${meal.name} earlier`}
              disabled={arrange.index === 0}
              onClick={arrange.onEarlier}
            >
              <ChevronLeft className="size-7" strokeWidth={3} aria-hidden />
            </MoveButton>
            <MoveButton
              label={`Move ${meal.name} later`}
              disabled={arrange.index === arrange.count - 1}
              onClick={arrange.onLater}
            >
              <ChevronRight className="size-7" strokeWidth={3} aria-hidden />
            </MoveButton>
          </span>
        </>
      ) : (
        <CookedButton name={meal.name} onCook={onCook} className="absolute bottom-3.5 right-3" />
      )}
    </div>
  );
}
