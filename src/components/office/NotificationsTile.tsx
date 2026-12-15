"use client";

import { Bell, BellRing, ExternalLink } from "lucide-react";
import { EmptyState, SourceGate, Tile } from "@/components/ui/Tile";
import { Pager } from "@/components/ui/Pager";
import type { UpstreamState } from "@/hooks/useUpstream";
import { useClock } from "@/hooks/useNow";
import { useDeviceClass } from "@/lib/prefs";
import type { NotificationLevel, NotificationsPayload, OfficeNotification } from "@/lib/office/types";

// Mission Control's notifications, on Mitchell's own page (spec D14's one
// exception to "no free text"; `lens.office` decides where it shows). Newest
// first: a level dot, the title, one soft line, how long ago.
//
// Read-only: the wall can't reach Mission Control, so nothing here dismisses;
// a notification leaves when Mission Control stops sending it. On his own
// devices (not the wall) an "Open" link goes to the Office when
// HEARTH_OFFICE_URL is set.
//
// `data-no-usage` on the whole tile: the record of use keeps a tapped
// control's first line of text, and this text must never land in it.

export const LEVEL_DOT: Record<NotificationLevel, string> = {
  urgent: "bg-bad",
  attention: "bg-spark",
  info: "bg-fg-faint",
};

const LEVEL_WORD: Record<NotificationLevel, string> = {
  urgent: "Urgent",
  attention: "Needs you",
  info: "For your information",
};

/** "now", "4 min", "2 hr", "3 days": how long ago, from the minute clock. */
export function agoLabel(iso: string, now: Date | null): string {
  if (!now) return "";
  const minutes = Math.max(0, Math.round((now.getTime() - Date.parse(iso)) / 60_000));
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hr`;
  const days = Math.round(hours / 24);
  return `${days} ${days === 1 ? "day" : "days"}`;
}

function Row({ note, now }: { note: OfficeNotification; now: Date | null }) {
  return (
    <li className="page-keep flex items-start gap-3 border-b border-line py-2.5 last:border-b-0">
      <span className={`mt-[0.45rem] size-2.5 shrink-0 rounded-full ${LEVEL_DOT[note.level]}`} aria-hidden />
      <span className="min-w-0 flex-1">
        <span className="sr-only">{LEVEL_WORD[note.level]}: </span>
        <span className="block truncate text-body font-semibold leading-snug text-fg">{note.title}</span>
        {note.body && <span className="block truncate text-small text-fg-soft">{note.body}</span>}
      </span>
      <span className="shrink-0 pt-0.5 text-tiny font-semibold tabular-nums text-fg-faint">{agoLabel(note.at, now)}</span>
    </li>
  );
}

export function NotificationsTile({
  feed,
  className = "",
}: {
  /** `useOfficeNotifications`, read once by the page (its Right now panel shows the newest too). */
  feed: UpstreamState<NotificationsPayload>;
  className?: string;
}) {
  const device = useDeviceClass();
  const now = useClock();
  const data = feed.data;
  const notes = data?.notifications ?? [];
  // Mission Control lives on the tailnet: his own devices reach it, the wall doesn't.
  const link = device !== "wall" ? (data?.openUrl ?? null) : null;
  const loud = notes.some((n) => n.level !== "info");

  return (
    <section data-no-usage className={`flex min-h-0 min-w-0 flex-col ${className}`}>
      <Tile
        tone="glass"
        title="Notifications"
        icon={loud ? BellRing : Bell}
        className="min-h-0 flex-1"
        bodyClassName="flex flex-col"
        stamp={
          data?.stale && data.receivedAt ? (
            <span className="text-tiny font-semibold text-fg-soft">as of {agoLabel(data.receivedAt, now)} ago</span>
          ) : undefined
        }
        action={
          link ? (
            <a
              href={link}
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-1 text-small font-semibold text-fg underline decoration-line-strong underline-offset-4"
            >
              Open
              <ExternalLink className="size-4" strokeWidth={2.5} aria-hidden />
            </a>
          ) : undefined
        }
      >
        <SourceGate
          state={feed}
          configured={data?.configured ?? false}
          app="Mission Control"
          what="Your notifications"
          rows={3}
          compact
        >
          {notes.length === 0 ? (
            <EmptyState icon={Bell} title="All caught up." compact>
              {data?.receivedAt ? null : "Mission Control hasn't sent any yet."}
            </EmptyState>
          ) : (
            <Pager label="Notification pages">
              <ul>
                {notes.map((n) => (
                  <Row key={n.id} note={n} now={now} />
                ))}
              </ul>
            </Pager>
          )}
        </SourceGate>
      </Tile>
    </section>
  );
}
