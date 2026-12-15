"use client";

import { useEffect, useState } from "react";
import { Check, GripVertical } from "lucide-react";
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
// from the wall) the tile shows its place in the line and a grip instead of
// "Cooked", a tap doesn't open it, and the tile is dragged to its new place
// (`ArrangeGrid`). The earlier/later arrow buttons it had first read as
// confusing on the wall (Mitchell, same evening).

/** The two-tap "Mark cooked" control. Disarms itself after a few seconds. */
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
      {/* "Mark cooked", as the recipe sheet says: a bare "Cooked" by a
          check read as a status, not a button (UI handoff, 2026-12-14). */}
      {armed ? "Sure?" : "Mark cooked"}
    </button>
  );
}

/** What a tile shows while the plan is being arranged. */
export interface ArrangeState {
  /** 0-based place among the meals showing. */
  index: number;
  /** True while this tile is the one under the finger. */
  lifted: boolean;
}

export function MealTile({
  meal,
  today,
  onOpen,
  onCook,
  index,
  arrange,
}: {
  meal: PlannedMeal;
  /** Household-zone "now", for the day label. */
  today: Date;
  /**
   * Its place in the plan (0 = next). Only the first undated meal is tagged
   * "Up next"; Enchanted Spoon's planner sets no dates, so every tile said it
   * (UI handoff, 2026-12-14). Unset counts as first.
   */
  index?: number;
  onOpen: () => void;
  onCook: () => void;
  /** Set while the plan is being arranged. */
  arrange?: ArrangeState;
}) {
  const day = planDay(meal.scheduledDate, today);
  const tonight = day.offset === 0;
  const place = arrange?.index ?? index ?? 0;
  // A dated meal says its day; an undated one is "Up next" only at the front.
  const tag = day.offset !== null ? (day.sub && !tonight ? `${day.label} · ${day.sub}` : day.label) : place === 0 ? day.label : null;
  const lead = tonight || (day.offset === null && place === 0);
  return (
    // "Cooked" is a sibling of the open button, not nested inside it.
    <div className="on-color relative">
      <button
        type="button"
        onClick={arrange ? undefined : onOpen}
        tabIndex={arrange ? -1 : undefined}
        aria-label={arrange ? meal.name : `Open ${meal.name}`}
        className={`relative block h-48 w-full overflow-hidden rounded-[1.5rem] text-left transition-[transform,box-shadow] wide:h-[13.5rem] ${
          arrange ? (arrange.lifted ? "cursor-grabbing shadow-float" : "cursor-grab shadow-tile") : "shadow-tile active:scale-[0.98]"
        }`}
      >
        <MealImage id={meal.mealId} name={meal.name} imageUrl={meal.imageUrl} iconClassName="size-20 -translate-y-[3.1rem] translate-x-[5.6rem] opacity-85" />
        <span className="absolute inset-0 bg-gradient-to-t from-black/85 via-black/35 via-50% to-transparent" aria-hidden />
        {tag && (
          <span
            className={`absolute left-3 top-3 rounded-full px-3 py-1.5 text-tiny font-bold uppercase leading-none tracking-wide ${
              lead ? "bg-spark text-night" : "bg-black/35 text-white"
            }`}
          >
            {tag}
          </span>
        )}
        {/* The name gets the tile's whole width; only the facts' row under it
            keeps clear of the button in the corner (the name used to stop
            short of it on both lines and cut off with room to spare). */}
        <span className="absolute inset-x-0 bottom-0 flex flex-col gap-1 px-4 pb-3.5 pt-4">
          <span className="line-clamp-2 font-display text-lead font-medium leading-tight text-white">
            {meal.name}
          </span>
          <span className="flex min-h-10 items-center pr-[8.5rem] wide:min-h-14">
            <MealMeta totalTime={meal.totalTime} sideDishCount={meal.sideDishCount} />
          </span>
        </span>
        {arrange && (
          // The arranging outline is drawn INSIDE the tile: a ring outside it
          // (box-shadow) was clipped by the Pager's overflow at the edges.
          <span
            className={`pointer-events-none absolute inset-0 rounded-[1.5rem] border-4 ${
              arrange.lifted ? "border-spark" : "border-white/70"
            }`}
            aria-hidden
          />
        )}
      </button>
      {arrange ? (
        <>
          <span
            className="pointer-events-none absolute right-3 top-3 flex size-9 items-center justify-center rounded-full bg-white font-display text-body font-semibold text-night"
            aria-hidden
          >
            {arrange.index + 1}
          </span>
          <span
            className="pointer-events-none absolute bottom-3 right-3 flex size-12 items-center justify-center rounded-full bg-white text-night shadow-tile wide:size-14"
            aria-hidden
          >
            <GripVertical className="size-7" strokeWidth={2.5} />
          </span>
        </>
      ) : (
        <CookedButton name={meal.name} onCook={onCook} className="absolute bottom-3.5 right-3" />
      )}
    </div>
  );
}
