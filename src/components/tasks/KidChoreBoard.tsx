"use client";

import type { CSSProperties } from "react";
import { Check, PartyPopper, RotateCcw, Sun } from "lucide-react";
import type { KidChore } from "@/lib/tada/types";
import type { ChoreRowState, KidChoreColumn } from "@/hooks/useHub";
import { colorVar } from "@/lib/calendar/palette";
import { useTextOn } from "@/components/common/ColorProvider";
import { ON_LIGHT } from "@/components/ui/Avatar";
import { NameIcon } from "./choreIcons";
import type { FunTone } from "./fun";
import { Burst, CheerPop, FunBubbles, cheerFor, toneMap } from "./fun";
import { Pager } from "@/components/ui/Pager";

// One kid's chores for today on the Chores page (spec §4.3, D5): a card in the
// kid's own color, what's left as big picture tiles to tap, and what's done
// below. Home keeps the slimmer `KidChoreList` in its tile; both read the same
// hook, so a chore checked off in one shows checked in the other.
//
// The ring around the initial is today's list filling up and nothing more: no
// streaks, stars, badges or scores. Tada! owns reward state (spec §4.3) and
// this screen neither shows nor sums it.
//
// Vibrant and fun (Mitchell via Penelope, 2026-12-13): each chore's picture
// sits on its own candy color (`toneMap`: an even rainbow per list), the
// tiles press down like buttons, a tapped chore bursts and gets a cheer, and
// bubbles drift behind the card. Decoration only (`fun.tsx`).
//
// Colors: the card is the member color as a solid fill with a literal white /
// black sheen over it (the wall's WebView once dropped gradients built from
// custom properties, so the variable is only ever the solid layer). Text on
// the card follows `useTextOn`; the chore tiles are `.paper`, so their text
// uses the ordinary contextual tokens.

/** The card's text color for a member color: dark on light colors, else white. */
function useInk(color: string): string {
  const textOn = useTextOn();
  return textOn(color) === "dark" ? ON_LIGHT : "#ffffff";
}

/** The initial inside a ring that fills as today's chores get done. */
function ProgressBadge({
  name,
  color,
  done,
  total,
  ink,
}: {
  name: string;
  color: string;
  done: number;
  total: number;
  ink: string;
}) {
  // Drawn in a 100-unit box so it scales with the rem-sized wrapper.
  const r = 44;
  const circumference = 2 * Math.PI * r;
  const share = total > 0 ? done / total : 0;
  return (
    <span className="relative flex size-16 shrink-0 items-center justify-center wide:size-[4.5rem]" aria-hidden>
      <svg viewBox="0 0 100 100" className="absolute inset-0 size-full -rotate-90">
        <circle cx="50" cy="50" r={r} fill="none" stroke={ink} strokeOpacity={0.22} strokeWidth="8" />
        <circle
          cx="50"
          cy="50"
          r={r}
          fill="none"
          stroke={ink}
          strokeWidth="8"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={circumference * (1 - share)}
          className="transition-[stroke-dashoffset] duration-700 ease-out"
        />
      </svg>
      {/* Keyed on the count, so the initial gives a little bounce at each check. */}
      <span
        key={done}
        className="flex size-[74%] animate-pop items-center justify-center rounded-full font-display text-big font-semibold leading-none"
        style={{ backgroundColor: ink, color: `var(${colorVar(color)})` }}
      >
        {name.slice(0, 1).toUpperCase()}
      </span>
    </span>
  );
}

/** A chore still to do: a candy button with its picture on its own color and a round check. */
function TodoTile({
  row,
  tone,
  index,
  dense,
  onComplete,
}: {
  row: ChoreRowState;
  tone: FunTone;
  /** Its place in the list: the tiles pop in one after another. */
  index: number;
  /** A long list: smaller tiles so a day's worth fits the wall without scrolling. */
  dense: boolean;
  onComplete: () => void;
}) {
  const { chore, error } = row;
  return (
    <li className="min-w-0 animate-pop" style={{ animationDelay: `${Math.min(index, 12) * 45}ms`, animationFillMode: "both" }}>
      <button
        type="button"
        onClick={onComplete}
        aria-label={`Complete: ${chore.name}`}
        className={`paper candy-press group flex w-full items-center gap-3.5 rounded-[1.4rem] px-3.5 text-left wide:gap-3.5 wide:px-3.5 ${
          dense ? "min-h-[4rem] py-2 wide:min-h-[4.25rem]" : "min-h-[4.75rem] py-3 wide:min-h-[6rem] wide:gap-4 wide:px-4"
        }`}
        style={{ "--candy-edge": tone.edge } as CSSProperties}
      >
        <span
          className={`flex shrink-0 -rotate-6 items-center justify-center rounded-2xl shadow-[inset_0_-0.22rem_0_rgba(0,0,0,0.16)] transition-transform group-active:rotate-0 group-active:scale-110 ${
            dense ? "size-11" : "size-12 wide:size-14"
          }`}
          style={{ backgroundColor: tone.bg, color: tone.ink }}
          aria-hidden
        >
          <NameIcon name={chore.name} kind="chore" className={dense ? "size-6" : "size-7 wide:size-8"} strokeWidth={2.25} />
        </span>
        <span
          className={`min-w-0 flex-1 text-balance font-display font-medium leading-snug text-fg ${dense ? "text-body" : "text-lead"}`}
        >
          {chore.name}
        </span>
        <span
          className={`flex shrink-0 items-center justify-center rounded-full transition-[transform,background-color] group-active:scale-90 ${
            dense ? "size-10" : "size-11 wide:size-12"
          }`}
          style={{ boxShadow: `inset 0 0 0 3px ${tone.edge}`, backgroundColor: `${tone.bg}26` }}
          aria-hidden
        >
          <Check
            className="size-6 opacity-0 transition-opacity group-hover:opacity-40 group-active:opacity-80"
            strokeWidth={3}
            style={{ color: tone.edge }}
          />
        </span>
      </button>
      {error && (
        <p className="px-2 pt-1 text-small font-semibold" role="status">
          {error}
        </p>
      )}
    </li>
  );
}

/**
 * A finished chore: a slim translucent pill, its check filled in the chore's
 * own color. Just done here (Undo showing): the check bursts and a cheer
 * floats up.
 */
function DoneChip({
  row,
  tone,
  ink,
  onUndo,
}: {
  row: ChoreRowState;
  tone: FunTone;
  ink: string;
  onUndo: () => void;
}) {
  const { chore, showUndo, canUndo, error } = row;
  return (
    <li className="min-w-0">
      <div
        className="flex min-h-12 min-w-0 items-center gap-2.5 rounded-full py-1.5 pl-1.5 pr-2"
        style={{ backgroundColor: ink === "#ffffff" ? "rgba(255,255,255,0.18)" : "rgba(20,26,51,0.12)" }}
      >
        <span className="relative shrink-0">
          <span
            className="flex size-9 animate-pop items-center justify-center rounded-full shadow-[0_0_0_2px_rgba(255,255,255,0.7)]"
            style={{ backgroundColor: tone.bg }}
            aria-hidden
          >
            <Check className="size-5" strokeWidth={3.25} style={{ color: tone.ink }} />
          </span>
          {showUndo && (
            <>
              <Burst />
              <CheerPop text={cheerFor(chore.id)} />
            </>
          )}
        </span>
        <NameIcon name={chore.name} kind="chore" className="size-5 shrink-0 opacity-70" />
        <span className="min-w-0 flex-1 truncate text-body font-medium line-through decoration-2 opacity-80">
          {chore.name}
        </span>
        {showUndo && (
          <button
            type="button"
            onClick={onUndo}
            disabled={!canUndo}
            aria-label={`Undo: ${chore.name}`}
            className="flex min-h-9 shrink-0 items-center gap-1.5 rounded-full px-3.5 text-small font-semibold active:scale-95 disabled:opacity-40"
            style={{ backgroundColor: ink, color: ink === "#ffffff" ? ON_LIGHT : "#ffffff" }}
          >
            <RotateCcw className="size-4" strokeWidth={2.5} aria-hidden />
            Undo
          </button>
        )}
      </div>
      {/* An Undo that didn't take: the chore is still done, and says why. */}
      {error && (
        <p className="px-3 pt-1 text-small font-semibold" role="status">
          {error}
        </p>
      )}
    </li>
  );
}

// Confetti for the all-done card: a few fixed pieces, so it is the same on every
// render and costs nothing while the screen is off (data-screen pauses it).
const CONFETTI_TONES = ["#ffc531", "#ffffff", "#ff5d8f", "#2fb5ff", "#8fd43f", "#ff8a1f", "#8b5cf6", "#22c993"];
const CONFETTI: Array<{ left: string; delay: string; size: string; tone: string; round?: boolean }> = Array.from(
  { length: 18 },
  (_, i) => ({
    left: `${4 + ((i * 37) % 92)}%`,
    delay: `${((i * 0.53) % 3.2).toFixed(2)}s`,
    size: `${0.55 + ((i * 7) % 4) * 0.12}rem`,
    tone: CONFETTI_TONES[i % CONFETTI_TONES.length],
    round: i % 2 === 1,
  }),
);

/** Everything done: a cheer in place of the tiles. */
function AllDone({ name, color, ink }: { name: string; color: string; ink: string }) {
  return (
    <div className="relative flex min-h-[14rem] flex-col items-center justify-center gap-3 overflow-hidden rounded-[1.4rem] px-4 py-8 text-center">
      {CONFETTI.map((c, i) => (
        <span
          key={i}
          className={`confetti ${c.round ? "rounded-full" : "rounded-[0.15rem]"}`}
          style={{ left: c.left, width: c.size, height: c.size, backgroundColor: c.tone, animationDelay: c.delay }}
          aria-hidden
        />
      ))}
      <span
        className="relative flex size-24 animate-pop items-center justify-center rounded-full shadow-[0_1rem_2rem_-1rem_rgba(6,10,40,0.6)] wide:size-28"
        style={{ backgroundColor: ink, color: `var(${colorVar(color)})` }}
        aria-hidden
      >
        <PartyPopper className="fun-wiggle size-12 wide:size-14" strokeWidth={1.75} />
        <Burst scale={2.2} />
      </span>
      <p className="font-display text-huge font-medium leading-tight">All done, {name}!</p>
      <p className="text-lead opacity-85">Every chore is checked off. Time to play!</p>
    </div>
  );
}

/**
 * Whether the chore cards draw small. Real lists run to ten or more chores a
 * kid (2026-12-13): past six left on any card (twelve on a kid's own page),
 * every card's tiles shrink, so two kids' days fit the wall side by side and
 * read at one size.
 */
export function choreBoardsDense(columns: KidChoreColumn[], roomy = false): boolean {
  const most = Math.max(0, ...columns.map((c) => c.chores.filter((r) => !r.done).length));
  return most > (roomy ? 12 : 6);
}

export function KidChoreBoard({
  column,
  onComplete,
  onUndo,
  roomy = false,
  dense: denseAll,
  className = "",
}: {
  column: KidChoreColumn;
  onComplete: (chore: KidChore) => void;
  onUndo: (chore: KidChore) => void;
  /** One kid on the whole page (their own lens): more tiles to a row. */
  roomy?: boolean;
  /**
   * Smaller tiles and text. The page decides it for every card at once
   * (`choreBoardsDense`), so two kids side by side get the same size of text
   * (it was bigger in one column than the other, UI handoff 2026-12-14).
   * Unset, the card decides from its own list.
   */
  dense?: boolean;
  className?: string;
}) {
  const { kid, chores } = column;
  const ink = useInk(kid.color);
  const todo = chores.filter((c) => !c.done);
  const done = chores.filter((c) => c.done);
  const allDone = chores.length > 0 && todo.length === 0;
  // Each kid's list gets an even rainbow, starting at a different color.
  const toneOf = toneMap(
    chores.map((c) => c.chore.name),
    kid.name.charCodeAt(0) || 0,
  );
  const dense = denseAll ?? choreBoardsDense([column], roomy);

  // Cheering along, never scoring: what's left, said brightly.
  const status =
    chores.length === 0
      ? "A free day!"
      : allDone
        ? "All done!"
        : todo.length === 1
          ? "Last one! You've got this."
          : done.length === 0
            ? `${todo.length} to go. Let's do this!`
            : done.length * 2 >= chores.length
              ? `Over halfway! ${todo.length} to go.`
              : `${todo.length} to go. Keep it up!`;

  const card: CSSProperties = {
    backgroundColor: `var(${colorVar(kid.color)})`,
    backgroundImage:
      "radial-gradient(120% 70% at 0% 0%, rgba(255,255,255,0.28) 0%, rgba(255,255,255,0) 60%), linear-gradient(180deg, rgba(0,0,0,0) 40%, rgba(0,0,0,0.16) 100%)",
    color: ink,
  };

  return (
    <section
      aria-label={`${kid.name}'s chores`}
      className={`tile flex min-h-0 min-w-0 flex-col ${className}`}
      style={card}
    >
      <FunBubbles />
      <header className="flex shrink-0 items-center gap-4 px-5 pb-3 pt-5 wide:px-6 wide:pt-6">
        <ProgressBadge name={kid.name} color={kid.color} done={done.length} total={chores.length} ink={ink} />
        <div className="min-w-0 flex-1">
          <h2 className="truncate font-display text-huge font-medium leading-none">{kid.name}</h2>
          <p className="mt-1.5 text-lead font-semibold opacity-85">{status}</p>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col px-4 pb-5 wide:px-5">
        {chores.length === 0 ? (
          // Not in the Pager: its content box is block layout, where `flex-1`
          // does nothing, and the free day sat at the top of the card instead
          // of in its middle.
          <div className="flex flex-1 flex-col items-center justify-center gap-3 py-10 text-center">
            <Sun className="size-16" strokeWidth={1.5} aria-hidden />
            <p className="font-display text-big font-medium">Nothing to do today.</p>
            <p className="text-body opacity-85">Enjoy it!</p>
          </div>
        ) : (
          <Pager label={`${kid.name}'s chore pages`} className="space-y-4">
            {allDone ? (
              <AllDone name={kid.name} color={kid.color} ink={ink} />
            ) : (
              <ul
                className={`grid ${dense ? "gap-2.5" : "gap-3"}`}
                style={{
                  gridTemplateColumns: `repeat(auto-fill, minmax(min(100%, ${roomy ? "17rem" : "15rem"}), 1fr))`,
                }}
              >
                {todo.map((row, index) => (
                  <TodoTile
                    key={row.chore.id}
                    row={row}
                    tone={toneOf(row.chore.name)}
                    index={index}
                    dense={dense}
                    onComplete={() => onComplete(row.chore)}
                  />
                ))}
              </ul>
            )}

            {done.length > 0 && (
              <div>
                <p className="mb-2 flex items-center gap-1.5 px-1 text-small font-bold uppercase tracking-[0.12em] opacity-80">
                  <Check className="size-4" strokeWidth={3} aria-hidden />
                  Done
                </p>
                <ul
                  className="grid gap-2"
                  style={{ gridTemplateColumns: `repeat(auto-fill, minmax(min(100%, 15rem), 1fr))` }}
                >
                  {done.map((row) => (
                    <DoneChip key={row.chore.id} row={row} tone={toneOf(row.chore.name)} ink={ink} onUndo={() => onUndo(row.chore)} />
                  ))}
                </ul>
              </div>
            )}
          </Pager>
        )}
      </div>
    </section>
  );
}
