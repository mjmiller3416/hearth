"use client";

import { useState } from "react";
import { Flame, Sparkles } from "lucide-react";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { AsOf, SourceGate, Tile } from "@/components/ui/Tile";
import { useTadaWins, type CleanSession } from "@/hooks/useHub";
import { dateFormat } from "@/lib/intl";
import type { TadaBadge, TadaWins } from "@/lib/tada/types";
import { CleanTask } from "./CleanSession";
import { Pager } from "@/components/ui/Pager";

// Tada! on Maryann's own page: her one next task with its Done (the same
// guided session as the Cleaning tile and the Clean view), and around it what
// Tada! celebrates: the days in a row she has shown up, what she has done today
// and this week, and the badges she has earned.
//
// Spec D4 holds here exactly as in the Clean view: one task, never a list, and
// every number is something DONE. Nothing on this tile says or implies how much
// is left, and a streak that isn't running is simply not mentioned.

/** Badges shown on the tile itself; the rest are in the sheet. */
const BADGES_ON_TILE = 5;

function Chip({ children }: { children: React.ReactNode }) {
  return (
    <span className="flex items-center gap-1.5 whitespace-nowrap rounded-full bg-fill px-3 py-1.5 text-small font-semibold leading-none text-fg">
      {children}
    </span>
  );
}

/** "85 min" / "2 hours" of care this week. */
function careLabel(minutes: number): string {
  if (minutes < 90) return `${minutes} min`;
  const hours = Math.round((minutes / 60) * 2) / 2;
  return `${hours} hours`;
}

function BadgeSheet({ badges, onClose }: { badges: TadaBadge[]; onClose: () => void }) {
  return (
    <Sheet label="Your badges" onClose={onClose} size="md">
      <SheetHeader title="Your badges" subtitle="Earned in Tada!, and yours to keep." onClose={onClose} />
      <SheetBody>
        <ul className="flex flex-col gap-2">
          {badges.map((b) => (
            <li key={b.code} className="flex items-center gap-4 rounded-2xl bg-fill px-4 py-3">
              <span className="flex size-12 shrink-0 items-center justify-center rounded-full bg-fill-2 text-[1.6rem] leading-none">
                {b.emoji || "⭐"}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block font-display text-lead leading-tight text-fg">{b.name}</span>
                {b.description && <span className="block text-small text-fg-soft">{b.description}</span>}
              </span>
              <span className="shrink-0 text-tiny font-semibold text-fg-faint">
                {dateFormat({ month: "short", day: "numeric" }).format(new Date(b.earnedAt))}
              </span>
            </li>
          ))}
        </ul>
      </SheetBody>
    </Sheet>
  );
}

function Wins({ wins, onBadges }: { wins: TadaWins; onBadges: () => void }) {
  const week =
    wins.doneThisWeek > 0
      ? `${wins.doneThisWeek} ${wins.doneThisWeek === 1 ? "ta-da" : "ta-das"} this week` +
        (wins.minutesThisWeek > 0 ? `, ${careLabel(wins.minutesThisWeek)} of care` : "")
      : null;
  return (
    <>
      {(wins.streak > 1 || wins.doneToday > 0) && (
        <div className="flex flex-wrap gap-2">
          {wins.streak > 1 && (
            <Chip>
              <Flame className="size-4 text-spark" strokeWidth={2.5} aria-hidden />
              {wins.streak} days in a row
            </Chip>
          )}
          {wins.doneToday > 0 && (
            <Chip>
              <Sparkles className="size-4 text-spark" strokeWidth={2.5} aria-hidden />
              <span>
                {wins.doneToday} <span className="sr-only">{wins.doneToday === 1 ? "ta-da" : "ta-das"}</span> today
              </span>
            </Chip>
          )}
        </div>
      )}
      {(week || wins.badges.length > 0) && (
        <div className="mt-auto flex flex-col gap-2.5">
          {week && <p className="text-small leading-snug text-fg-soft">{week}</p>}
          {wins.badges.length > 0 && (
            <button
              type="button"
              onClick={onBadges}
              aria-label={`Your badges (${wins.badges.length})`}
              className="flex max-w-full shrink-0 items-center gap-1.5 self-start overflow-hidden rounded-full bg-fill py-1 pl-1 pr-3.5 transition-colors active:bg-fill-2"
            >
              {wins.badges.slice(0, BADGES_ON_TILE).map((b) => (
                <span
                  key={b.code}
                  title={b.name}
                  className="flex size-9 shrink-0 items-center justify-center rounded-full bg-fill-2 text-[1.15rem] leading-none"
                >
                  {b.emoji || "⭐"}
                </span>
              ))}
              <span className="shrink-0 pl-1 text-small font-semibold text-fg">Badges</span>
            </button>
          )}
        </div>
      )}
    </>
  );
}

/**
 * Her one next task with its Done, and her wins and badges under it: the
 * tile's content, which her own page's Right now panel shows instead of the
 * tile (2026-12-14 handoff).
 */
export function TadaNext({ session }: { session: CleanSession }) {
  const refreshKey = `${session.completions.length}:${session.justDone?.task.id ?? ""}`;
  const wins = useTadaWins(true, refreshKey).data?.wins ?? null;
  const [badgesOpen, setBadgesOpen] = useState(false);
  return (
    <div className="flex flex-col gap-3.5">
      <SourceGate
        state={session.state}
        configured={session.configured}
        app="Tada!"
        what="Your next task and your wins"
        rows={2}
        compact
      >
        <CleanTask session={session} compact />
        {wins && <Wins wins={wins} onBadges={() => setBadgesOpen(true)} />}
      </SourceGate>
      {badgesOpen && wins && <BadgeSheet badges={wins.badges} onClose={() => setBadgesOpen(false)} />}
    </div>
  );
}

export function TadaTile({ session, className = "" }: { session: CleanSession; className?: string }) {
  // Finishing (or undoing) a task here changes the numbers: ask again at once.
  const refreshKey = `${session.completions.length}:${session.justDone?.task.id ?? ""}`;
  const wins = useTadaWins(true, refreshKey).data?.wins ?? null;
  const [badgesOpen, setBadgesOpen] = useState(false);

  return (
    <Tile
      tone="ocean"
      title="Tada!"
      icon={Sparkles}
      watermark={Sparkles}
      href="/chores?view=clean"
      className={className}
      bodyClassName="flex flex-col"
      stamp={<AsOf isStale={session.state.isStale} lastUpdated={session.state.lastUpdated} />}
    >
      <Pager label="Tada pages" className="space-y-3.5">
        <SourceGate
          state={session.state}
          configured={session.configured}
          app="Tada!"
          what="Your next task and your wins"
          rows={2}
          compact
        >
          <CleanTask session={session} compact />
          {wins && <Wins wins={wins} onBadges={() => setBadgesOpen(true)} />}
        </SourceGate>
      </Pager>
      {badgesOpen && wins && <BadgeSheet badges={wins.badges} onClose={() => setBadgesOpen(false)} />}
    </Tile>
  );
}
