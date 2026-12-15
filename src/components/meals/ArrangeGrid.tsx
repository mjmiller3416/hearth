"use client";

import { useCallback, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import type { PlannedMeal } from "@/lib/spoon/types";
import { MealTile } from "./MealTile";

// The dinner plan while it is being arranged: each meal is dragged to its place
// with a finger (or a mouse), and the others slide out of its way as it goes.
// Replaced the earlier/later arrow buttons on 2026-12-14 (Mitchell: "rearranging
// them should be drag and drop; the way it's set up now is confusing").
//
// Pointer events rather than HTML drag and drop, which a touchscreen never
// fires. The dragged tile follows the finger through a transform set straight
// on its element (no React render per move); the order changes, through
// `onMove`, as soon as the finger is over another meal's tile, so what is shown
// is always what will be saved. The other tiles glide to their new slots
// (FLIP: remember where they were, then animate from there to where they are).
//
// The tiles stay in one DOM order for the whole time (by entry id) and take
// their places through CSS `order`: when React reordered the elements, the
// dragged one was moved in the DOM, which ends its pointer capture, and the drag
// stopped after the first swap.
//
// `data-no-swipe` keeps the Pager from taking a drag as a page turn, and
// `touch-none` keeps a phone from scrolling under it. A focused tile also moves
// with the arrow keys.

/** How long the other tiles take to glide to their new places, and the dropped one to its slot. */
const GLIDE_MS = 180;

/** Where a tile sits in the grid's own coordinates, transforms left out. */
interface Slot {
  left: number;
  top: number;
}

/** The drag in progress, kept in a ref: it changes on every pointer move. */
interface Drag {
  entryId: string;
  pointerId: number;
  /** Where in the tile the finger took hold, from its top-left corner. */
  grabX: number;
  grabY: number;
  /** The finger's latest position (client coordinates). */
  x: number;
  y: number;
}

/** A tile's untransformed position: offsetLeft/Top ignore transforms, unlike getBoundingClientRect. */
function slotOf(el: HTMLElement): Slot {
  return { left: el.offsetLeft, top: el.offsetTop };
}

export function ArrangeGrid({
  meals,
  today,
  onMove,
  style,
  className,
}: {
  meals: PlannedMeal[];
  /** Household-zone "now", for the day labels. */
  today: Date;
  /** Move a meal to a new 0-based place. */
  onMove: (meal: PlannedMeal, to: number) => void;
  /** The grid's layout, the same as the plan's when not arranging. */
  style: CSSProperties;
  className: string;
}) {
  const gridRef = useRef<HTMLDivElement>(null);
  const tiles = useRef(new Map<string, HTMLDivElement>());
  const drag = useRef<Drag | null>(null);
  // Every tile's slot just before a move, for the glide.
  const before = useRef<Map<string, Slot> | null>(null);
  // Only for the lifted look; the position itself never goes through state.
  const [lifted, setLifted] = useState<string | null>(null);
  // A DOM order that never changes; the place shown comes from `order`.
  const stable = useMemo(
    () => meals.map((meal, index) => ({ meal, index })).sort((a, b) => (a.meal.entryId < b.meal.entryId ? -1 : 1)),
    [meals],
  );

  /** Put the dragged tile under the finger, wherever its slot is now. */
  const follow = useCallback(() => {
    const d = drag.current;
    const grid = gridRef.current;
    const el = d ? tiles.current.get(d.entryId) : undefined;
    if (!d || !grid || !el) return;
    const box = grid.getBoundingClientRect();
    const slot = slotOf(el);
    const dx = d.x - d.grabX - (box.left + slot.left - grid.scrollLeft);
    const dy = d.y - d.grabY - (box.top + slot.top - grid.scrollTop);
    el.style.transition = "none";
    el.style.transform = `translate(${dx}px, ${dy}px) scale(1.04)`;
  }, []);

  /** Remember every tile's slot, so the next render can glide them from there. */
  const remember = () => {
    const map = new Map<string, Slot>();
    tiles.current.forEach((el, id) => map.set(id, slotOf(el)));
    before.current = map;
  };

  // After a move: the dragged tile is put back under the finger (its slot
  // changed), and every other tile that changed slot glides there.
  useLayoutEffect(() => {
    const prev = before.current;
    before.current = null;
    if (prev) {
      tiles.current.forEach((el, id) => {
        if (id === drag.current?.entryId) return;
        const was = prev.get(id);
        if (!was) return;
        const now = slotOf(el);
        const dx = was.left - now.left;
        const dy = was.top - now.top;
        if (!dx && !dy) return;
        el.style.transition = "none";
        el.style.transform = `translate(${dx}px, ${dy}px)`;
        void el.offsetWidth; // apply the start position before the glide begins
        el.style.transition = `transform ${GLIDE_MS}ms ease-out`;
        el.style.transform = "";
      });
    }
    follow();
  }, [meals, follow]);

  /** The meal whose tile is under the finger, other than the one being dragged. */
  const targetAt = (x: number, y: number, dragged: string): number => {
    const grid = gridRef.current;
    if (!grid) return -1;
    const box = grid.getBoundingClientRect();
    return meals.findIndex((m) => {
      if (m.entryId === dragged) return false;
      const el = tiles.current.get(m.entryId);
      if (!el) return false;
      const { left, top } = slotOf(el);
      const l = box.left + left - grid.scrollLeft;
      const t = box.top + top - grid.scrollTop;
      return x >= l && x <= l + el.offsetWidth && y >= t && y <= t + el.offsetHeight;
    });
  };

  const onPointerDown = (meal: PlannedMeal) => (e: PointerEvent<HTMLDivElement>) => {
    if (drag.current || (e.pointerType === "mouse" && e.button !== 0)) return;
    const el = e.currentTarget;
    const rect = el.getBoundingClientRect();
    el.setPointerCapture(e.pointerId);
    drag.current = {
      entryId: meal.entryId,
      pointerId: e.pointerId,
      grabX: e.clientX - rect.left,
      grabY: e.clientY - rect.top,
      x: e.clientX,
      y: e.clientY,
    };
    setLifted(meal.entryId);
    follow();
  };

  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d || d.pointerId !== e.pointerId) return;
    d.x = e.clientX;
    d.y = e.clientY;
    follow();
    const to = targetAt(d.x, d.y, d.entryId);
    const meal = meals.find((m) => m.entryId === d.entryId);
    if (to >= 0 && meal) {
      remember();
      onMove(meal, to);
    }
  };

  /** Let go: the tile glides into its slot. */
  const onPointerEnd = (e: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d || d.pointerId !== e.pointerId) return;
    drag.current = null;
    const el = tiles.current.get(d.entryId);
    if (el) {
      el.style.transition = `transform ${GLIDE_MS}ms ease-out`;
      el.style.transform = "";
    }
    setLifted(null);
  };

  /** Arrow keys move a focused tile a place earlier or later. */
  const onKeyDown = (meal: PlannedMeal, index: number) => (e: KeyboardEvent<HTMLDivElement>) => {
    const by = e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : 0;
    if (!by) return;
    e.preventDefault();
    const to = index + by;
    if (to < 0 || to >= meals.length) return;
    remember();
    onMove(meal, to);
  };

  return (
    <div
      ref={gridRef}
      role="list"
      aria-label="Dinner plan, in order"
      className={`relative ${className}`}
      style={style}
      data-no-swipe
    >
      {stable.map(({ meal, index }) => (
        <div
          key={meal.entryId}
          style={{ order: index }}
          ref={(el) => {
            if (el) tiles.current.set(meal.entryId, el);
            else tiles.current.delete(meal.entryId);
          }}
          role="listitem"
          tabIndex={0}
          aria-label={`${meal.name}, ${index + 1} of ${meals.length}. Drag, or use the arrow keys, to move it.`}
          className={`touch-none select-none rounded-[1.5rem] outline-offset-4 ${lifted === meal.entryId ? "relative z-10" : ""}`}
          onPointerDown={onPointerDown(meal)}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
          onLostPointerCapture={onPointerEnd}
          onKeyDown={onKeyDown(meal, index)}
        >
          <MealTile
            meal={meal}
            today={today}
            onOpen={() => {}}
            onCook={() => {}}
            arrange={{ index, lifted: lifted === meal.entryId }}
          />
        </div>
      ))}
    </div>
  );
}
