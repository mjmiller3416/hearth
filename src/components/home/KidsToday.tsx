"use client";

import Link from "next/link";
import { Avatar } from "@/components/ui/Avatar";
import { colorVar } from "@/lib/calendar/palette";
import type { KidChoreColumn } from "@/hooks/useHub";

// The kids' chores at a glance (2026-12-14 handoff, 2.5): one row per kid, an
// avatar, the name, a ring that fills as chores get done, and "6 of 11". The
// whole row opens Chores. Used on the family view's Chores tile and on
// Maryann's page. Counts of what is DONE only (spec D4: no stars, no streaks).

function Ring({ done, total, color }: { done: number; total: number; color: string }) {
  const r = 15;
  const c = 2 * Math.PI * r;
  const part = total > 0 ? done / total : 0;
  return (
    <svg viewBox="0 0 36 36" className="size-10 shrink-0 -rotate-90" aria-hidden>
      <circle cx="18" cy="18" r={r} fill="none" stroke="currentColor" strokeOpacity="0.18" strokeWidth="5" />
      <circle
        cx="18"
        cy="18"
        r={r}
        fill="none"
        stroke={`var(${colorVar(color)})`}
        strokeWidth="5"
        strokeLinecap="round"
        strokeDasharray={`${c * part} ${c}`}
      />
    </svg>
  );
}

export function KidsToday({ columns }: { columns: KidChoreColumn[] }) {
  if (columns.length === 0) return <p className="py-2 text-body text-fg-soft">No chores set up.</p>;
  return (
    <ul className="flex flex-col gap-2">
      {columns.map(({ kid, chores }) => {
        const done = chores.filter((c) => c.done).length;
        const total = chores.length;
        const allDone = total > 0 && done === total;
        return (
          <li key={kid.id} className="page-keep">
            <Link
              href="/chores"
              aria-label={`${kid.name}: ${done} of ${total} chores done. Open Chores`}
              className="flex items-center gap-3 rounded-2xl bg-fill px-3 py-2 text-fg transition-colors active:bg-fill-2"
            >
              <Avatar name={kid.name} color={kid.color} size="md" />
              <span className="min-w-0 flex-1 truncate font-display text-lead font-medium">{kid.name}</span>
              <span className="shrink-0 text-body font-semibold tabular-nums text-fg-soft">
                {total === 0 ? "Free day" : allDone ? "All done!" : `${done} of ${total}`}
              </span>
              <Ring done={done} total={total} color={kid.color} />
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
