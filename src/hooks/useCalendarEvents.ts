"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRefetchOn } from "@/hooks/useHub";
import { useUpstream, type UpstreamState } from "@/hooks/useUpstream";
import { useMounted } from "@/lib/prefs";
import type { CalendarEvent, CalendarPayload, Member } from "@/lib/calendar/types";

// The calendar's events for a date range, with the optimistic layer every
// calendar write needs: a created or edited event shows at once and stays until
// the poll returns the same thing; a deleted one hides at once and comes back
// only if the delete fails. Used by the Calendar page and by Today, so adding
// an event from either lands the same way.

/** A local event shown over polled data until the poll catches up. */
interface Overlay {
  event: CalendarEvent;
  /** The pre-edit id to hide meanwhile (a time edit can change the id). */
  supersedes: string | null;
  /** When it was made (ms), so it can't outlive its purpose. */
  at: number;
}

// An overlay is a bridge of a few seconds, not a second source of truth. A
// screen stays open for days, so one that never retired would hide whatever
// happened to the event afterwards (moved or deleted from a phone). So:
//   - the poll has the event but disagrees: trust the overlay only this long
//     (a read that hasn't caught up with the write), then the calendar wins;
//   - the poll doesn't have the event at all: keep it this long (still on its
//     way, or outside the range on screen), then let it go.
const OVERLAY_SETTLE_MS = 30_000;
const OVERLAY_MAX_MS = 10 * 60_000;
/** How long "couldn't delete" stays up. */
const NOTICE_MS = 8_000;

/** Content signature: an overlay retires once the polled copy matches it. */
function eventSig(e: CalendarEvent): string {
  return [e.title, e.start, e.end, e.allDay, [...e.memberKeys].sort().join(","), e.countdown].join("|");
}

export interface CalendarEvents {
  state: UpstreamState<CalendarPayload>;
  configured: boolean;
  /** The taggable people, for the Assign control. */
  members: Member[];
  /** Polled events with local creates/edits/deletes applied. */
  events: CalendarEvent[];
  /** Whether events can be added (calendar connected and people configured). */
  canAdd: boolean;
  /**
   * True from asking for another range (the next month or week) until its
   * events arrive. `events` are still the range before it: right for the days
   * the two share and missing for the rest, so the view fades them.
   */
  switching: boolean;
  /** Something a write wants said (a delete that didn't take), or null. Clears itself. */
  notice: string | null;
  dismissNotice: () => void;
  created: (event: CalendarEvent) => void;
  edited: (event: CalendarEvent, old: CalendarEvent) => void;
  remove: (event: CalendarEvent) => void;
}

export function useCalendarEvents(start: string, end: string): CalendarEvents {
  const mounted = useMounted();
  const [overlays, setOverlays] = useState<Overlay[]>([]);
  const [pendingGroups, setPendingGroups] = useState<Set<string>>(() => new Set());
  const [pendingIds, setPendingIds] = useState<Set<string>>(() => new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (noticeTimer.current) clearTimeout(noticeTimer.current);
    },
    [],
  );
  const dismissNotice = useCallback(() => {
    if (noticeTimer.current) clearTimeout(noticeTimer.current);
    noticeTimer.current = null;
    setNotice(null);
  }, []);
  const say = useCallback((text: string) => {
    if (noticeTimer.current) clearTimeout(noticeTimer.current);
    setNotice(text);
    noticeTimer.current = setTimeout(() => setNotice(null), NOTICE_MS);
  }, []);

  const fetcher = useCallback(async (): Promise<CalendarPayload> => {
    const res = await fetch(`/api/calendar?start=${start}&end=${end}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`calendar ${res.status}`);
    return res.json();
  }, [start, end]);

  // Retire local state the poll now agrees with (see useUpstream's onData).
  const onData = useCallback((payload: CalendarPayload) => {
    const sigById = new Map(payload.events.map((e) => [e.id, eventSig(e)]));
    const now = Date.now();
    setOverlays((prev) => {
      const next = prev.filter((o) => {
        const polled = sigById.get(o.event.id);
        if (polled === undefined) return now - o.at < OVERLAY_MAX_MS;
        if (polled === eventSig(o.event)) return false;
        return now - o.at < OVERLAY_SETTLE_MS;
      });
      return next.length === prev.length ? prev : next;
    });
    const liveGroups = new Set(payload.events.map((e) => e.hearthGroupId).filter(Boolean));
    setPendingGroups((prev) => {
      const next = new Set([...prev].filter((g) => liveGroups.has(g)));
      return next.size === prev.size ? prev : next;
    });
    setPendingIds((prev) => {
      const next = new Set([...prev].filter((id) => sigById.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, []);

  // The range before stays up while another loads (`switching`): the people
  // and "connected" are the same for every range, and without it each turn of
  // the month would blank the page to its loading state.
  const state = useUpstream<CalendarPayload>(fetcher, {
    enabled: mounted,
    onData,
    cacheKey: `/api/calendar?start=${start}&end=${end}`,
    keepPrevious: true,
  });
  const { refetch, data } = state;

  // A new range (another month or week) fetches at once.
  useRefetchOn(`${start}|${end}`, refetch, mounted);

  const events = useMemo(() => {
    const base = data?.events ?? [];
    const hidden = new Set<string>();
    for (const o of overlays) {
      hidden.add(o.event.id);
      if (o.supersedes) hidden.add(o.supersedes);
    }
    return [...base.filter((e) => !hidden.has(e.id)), ...overlays.map((o) => o.event)].filter(
      (e) => !(e.hearthGroupId && pendingGroups.has(e.hearthGroupId)) && !pendingIds.has(e.id),
    );
  }, [data, overlays, pendingGroups, pendingIds]);

  const created = useCallback(
    (event: CalendarEvent) => {
      setOverlays((prev) => [
        ...prev.filter((o) => o.event.id !== event.id),
        { event, supersedes: null, at: Date.now() },
      ]);
      void refetch();
    },
    [refetch],
  );

  const edited = useCallback(
    (event: CalendarEvent, old: CalendarEvent) => {
      const supersedes = old.id === event.id ? null : old.id;
      setOverlays((prev) => [
        ...prev.filter((o) => o.event.id !== event.id && o.event.id !== old.id),
        { event, supersedes, at: Date.now() },
      ]);
      void refetch();
    },
    [refetch],
  );

  const remove = useCallback(
    (event: CalendarEvent) => {
      const gid = event.hearthGroupId;
      // A Hearth event deletes every copy by group id; any other (phone-made)
      // event deletes the single copy by its real calendar + event id.
      const body = gid ? { hearthGroupId: gid } : { calendarId: event.calendarId, eventId: event.id };
      const hide = (on: boolean) => {
        const update = (prev: Set<string>, key: string) => {
          const next = new Set(prev);
          if (on) next.add(key);
          else next.delete(key);
          return next;
        };
        if (gid) setPendingGroups((prev) => update(prev, gid));
        else setPendingIds((prev) => update(prev, event.id));
      };

      hide(true);
      setOverlays((prev) =>
        prev.filter((o) => (gid ? o.event.hearthGroupId !== gid : o.event.id !== event.id)),
      );
      fetch("/api/calendar/events", {
        method: "DELETE",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      })
        .then((res) => {
          // 404 is "that event no longer exists": deleted on a phone, or by a
          // tap before this one. Gone is what was asked for, so it stays hidden
          // and the refetch takes it off for good.
          if (!res.ok && res.status !== 404) throw new Error(`delete ${res.status}`);
        })
        .catch(() => {
          // The delete didn't take: show it again, and say so. The form has
          // closed by now, so without a word the event just came back
          // (2026-12-13).
          hide(false);
          say(`Couldn't delete "${event.title}". It's still on the calendar.`);
        })
        .finally(() => void refetch());
    },
    [refetch, say],
  );

  const members = data?.members ?? [];
  const configured = data?.configured ?? false;
  return {
    state,
    configured,
    members,
    events,
    canAdd: configured && members.length > 0,
    switching: state.isPrevious,
    notice,
    dismissNotice,
    created,
    edited,
    remove,
  };
}
