"use client";

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useUpstream, type UpstreamState } from "@/hooks/useUpstream";
import type { AmazonItem, AmazonListPayload } from "@/lib/amazon/types";
import { useMounted } from "@/lib/prefs";
import type {
  ChoresPayload,
  CompleteResult,
  Completion,
  DoneTodayPayload,
  KidChore,
  NextTaskPayload,
  Room,
  RoomsPayload,
  SessionTask,
  TadaMember,
  WinsPayload,
} from "@/lib/tada/types";
import type {
  AddShoppingItemResult,
  MealPlanPayload,
  PlannedMeal,
  ShoppingItem,
  ShoppingListPayload,
} from "@/lib/spoon/types";
import type { SchedulePayload } from "@/lib/tandem/types";
import type { PackagesPayload } from "@/lib/packages/types";
import type { NotificationsPayload, OfficePayload } from "@/lib/office/types";
import type { PhotosPayload } from "@/lib/photos/types";
import type { WeatherPayload } from "@/lib/weather/types";
import type {
  LightAction,
  LightMode,
  LightModesPayload,
  LightSchedule,
  LightSchedulesPayload,
  LightsChange,
  LightsChangeResult,
  LightsModeRequest,
  LightsPayload,
  LightView,
  ModeSetup,
} from "@/lib/govee/types";
import type { VolumePayload, VolumeSchedule } from "@/lib/volume/types";

// One hook per household source. Each owns its polling (on the stale-data
// contract in useUpstream) and its optimistic writes, so Today's cards and the
// full pages run the SAME logic and can't drift: a chore checked on Today and a
// chore checked on the Chores page are one code path to one route.
//
// Every write is optimistic and reverts on failure with a message for that row
// only; nothing here ever raises a global error (spec §6.2).

const JSON_HEADERS = { "content-type": "application/json" } as const;
/** How long a just-completed row keeps its Undo. */
const UNDO_WINDOW_MS = 4500;
/** How long a note stays on a row that has nothing left to tap (an Undo that didn't take). */
const ROW_NOTE_MS = 6000;
/**
 * How long a meal marked cooked here is believed over a plan that still lists
 * it (a read that hasn't caught up with the write). After that the plan wins:
 * a screen stays open for days, and this is a bridge, not a second truth.
 */
const COOKED_SETTLE_MS = 30_000;
/** How long after the last move (a drag's or a tap's) the plan's new order is saved. */
const ORDER_SAVE_DELAY_MS = 800;

/**
 * Put the entries named in `ids` into the slots they hold together in `list`, in
 * the order given; everything else stays where it is. The same rule Enchanted
 * Spoon applies to a reorder, so what the screen shows is what will be saved.
 */
function placeInOrder<T extends { entryId: string }>(list: T[], ids: string[]): T[] {
  const named = new Set(ids);
  const byId = new Map(list.map((m) => [m.entryId, m]));
  const moving = ids.filter((id) => byId.has(id))[Symbol.iterator]();
  return list.map((m) => (named.has(m.entryId) ? byId.get(moving.next().value as string)! : m));
}

/** True when `list` already has the entries named in `ids` in that order. */
function agreesWith(list: { entryId: string }[], ids: string[]): boolean {
  const named = new Set(ids);
  const seen = list.filter((m) => named.has(m.entryId)).map((m) => m.entryId);
  return seen.length === ids.length && seen.every((id, i) => id === ids[i]);
}

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new Error(`${url} ${res.status}`);
  return res.json() as Promise<T>;
}

/** Refetch when `key` changes (a new range, week or room), but not on mount. */
export function useRefetchOn(key: string, refetch: () => Promise<void>, enabled: boolean): void {
  const last = useRef<string | null>(null);
  useEffect(() => {
    if (!enabled) return;
    if (last.current !== null && last.current !== key) void refetch();
    last.current = key;
  }, [key, refetch, enabled]);
}

// ── School week (Tandem) ────────────────────────────────────────────────────

/** The kids' Monday–Friday week containing `monday`. */
export function useSchoolWeek(monday: string): UpstreamState<SchedulePayload> {
  const mounted = useMounted();
  const fetcher = useCallback(
    () => getJson<SchedulePayload>(`/api/schedule?week=${monday}`),
    [monday],
  );
  // The week before stays up while the next one loads: SchoolView fades it
  // (it tells the two apart by the payload's own `weekStart`).
  const state = useUpstream<SchedulePayload>(fetcher, {
    enabled: mounted,
    cacheKey: `/api/schedule?week=${monday}`,
    keepPrevious: true,
  });
  useRefetchOn(monday, state.refetch, mounted);
  return state;
}

// ── Kids' chores (Tada!) ────────────────────────────────────────────────────

interface ChoreOverride {
  done: boolean;
  completionId: string | null;
}

/** One chore as a row should draw it. */
export interface ChoreRowState {
  chore: KidChore;
  done: boolean;
  /** Just completed here: offer Undo for a few seconds. */
  showUndo: boolean;
  canUndo: boolean;
  error: string | null;
}

export interface KidChoreColumn {
  kid: TadaMember;
  /** Outstanding first, then done; stable within each group. */
  chores: ChoreRowState[];
}

export interface KidsChores {
  state: UpstreamState<ChoresPayload>;
  configured: boolean;
  columns: KidChoreColumn[];
  complete: (kidId: string, chore: KidChore) => void;
  undo: (kidId: string, chore: KidChore) => void;
}

/**
 * Today's chores per kid, with tap-to-complete and a brief Undo (spec D5, Q5).
 * Completion is optimistic: the row settles into done at once, the write goes
 * to Tada! attributed to that kid, and a failure puts the row back with a note.
 */
export function useKidsChores(): KidsChores {
  const mounted = useMounted();
  const [overrides, setOverrides] = useState<Map<string, ChoreOverride>>(new Map());
  const [undoWindow, setUndoWindow] = useState<Set<string>>(new Set());
  const [errors, setErrors] = useState<Map<string, string>>(new Map());
  const timers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const baseDone = useRef<Map<string, boolean>>(new Map());
  const windowRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    const all = timers.current;
    return () => all.forEach((t) => clearTimeout(t));
  }, []);

  // Drop an optimistic override once the poll agrees with it, but never while
  // the row is still in its Undo window (the override holds the completionId).
  const prune = useCallback(() => {
    setOverrides((prev) => {
      let changed = false;
      const next = new Map(prev);
      for (const [key, ov] of prev) {
        if (windowRef.current.has(key)) continue;
        if (baseDone.current.get(key) === ov.done) {
          next.delete(key);
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, []);

  const fetcher = useCallback(() => getJson<ChoresPayload>("/api/tasks/kids"), []);
  const state = useUpstream<ChoresPayload>(fetcher, {
    enabled: mounted,
    cacheKey: "/api/tasks/kids",
    onData: (payload) => {
      const map = new Map<string, boolean>();
      for (const col of payload.kids) {
        for (const c of col.chores) map.set(`${col.kid.id}:${c.id}`, c.done);
      }
      baseDone.current = map;
      prune();
    },
  });
  const { refetch } = state;

  const closeWindow = useCallback(
    (key: string) => {
      windowRef.current.delete(key);
      setUndoWindow(new Set(windowRef.current));
      prune();
    },
    [prune],
  );

  const clearError = useCallback((key: string) => {
    setErrors((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Map(prev);
      next.delete(key);
      return next;
    });
  }, []);

  /** Stop whatever this row was waiting on (its Undo window closing, a note clearing). */
  const stopTimer = useCallback((key: string) => {
    const timer = timers.current.get(key);
    if (timer) clearTimeout(timer);
    timers.current.delete(key);
  }, []);

  const complete = useCallback(
    async (kidId: string, chore: KidChore) => {
      const key = `${kidId}:${chore.id}`;
      stopTimer(key);
      clearError(key);
      setOverrides((prev) => new Map(prev).set(key, { done: true, completionId: null }));
      windowRef.current.add(key);
      setUndoWindow(new Set(windowRef.current));

      try {
        const res = await fetch("/api/tasks/complete", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ taskId: chore.id, memberId: kidId }),
        });
        if (!res.ok) throw new Error(`complete ${res.status}`);
        const { completionId } = (await res.json()) as CompleteResult;
        setOverrides((prev) => new Map(prev).set(key, { done: true, completionId }));
        void refetch();
        timers.current.set(key, setTimeout(() => closeWindow(key), UNDO_WINDOW_MS));
      } catch {
        // Revert this row only; the rest of the screen is untouched.
        setOverrides((prev) => {
          const next = new Map(prev);
          next.delete(key);
          return next;
        });
        closeWindow(key);
        setErrors((prev) => new Map(prev).set(key, "Didn't save. Tap to try again."));
      }
    },
    [refetch, closeWindow, clearError, stopTimer],
  );

  const undo = useCallback(
    async (kidId: string, chore: KidChore) => {
      const key = `${kidId}:${chore.id}`;
      const completionId = overrides.get(key)?.completionId;
      if (!completionId) return;
      stopTimer(key);
      clearError(key);
      // Optimistically return the row to outstanding until the poll agrees.
      // The row's window stays open until Tada! has answered, so `prune` leaves
      // this override alone meanwhile (closed first, it was pruned at once when
      // the completion's own refetch hadn't landed, and the row flipped back
      // and forth).
      setOverrides((prev) => new Map(prev).set(key, { done: false, completionId: null }));
      let undone = false;
      try {
        const res = await fetch("/api/tasks/undo", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ completionId, memberId: kidId }),
        });
        undone = res.ok;
      } catch {
        // Not undone, as far as this screen knows: handled below.
      }
      if (!undone) {
        // Tada! refused or couldn't be reached (2026-12-13: the answer was never
        // looked at, and the row then showed "to do" for as long as the page
        // stayed open while Tada! had it done). Let go of the guess, so the row
        // shows what the poll says, and say so on the row for a moment.
        setOverrides((prev) => {
          const next = new Map(prev);
          next.delete(key);
          return next;
        });
        setErrors((prev) => new Map(prev).set(key, "Couldn't undo that just now."));
        timers.current.set(key, setTimeout(() => clearError(key), ROW_NOTE_MS));
      }
      closeWindow(key);
      void refetch();
    },
    [overrides, refetch, closeWindow, clearError, stopTimer],
  );

  const columns = useMemo<KidChoreColumn[]>(() => {
    return (state.data?.kids ?? []).map((col) => {
      const rows = col.chores.map((chore): ChoreRowState => {
        const key = `${col.kid.id}:${chore.id}`;
        const ov = overrides.get(key);
        const done = ov?.done ?? chore.done;
        return {
          chore,
          done,
          showUndo: done && undoWindow.has(key),
          canUndo: (ov?.completionId ?? null) !== null,
          error: errors.get(key) ?? null,
        };
      });
      return {
        kid: col.kid,
        chores: [...rows.filter((r) => !r.done), ...rows.filter((r) => r.done)],
      };
    });
  }, [state.data, overrides, undoWindow, errors]);

  return {
    state,
    configured: state.data?.configured ?? false,
    columns,
    complete: (kidId, chore) => void complete(kidId, chore),
    undo: (kidId, chore) => void undo(kidId, chore),
  };
}

// ── Cleaning session (Tada!) ────────────────────────────────────────────────

interface CleanData {
  rooms: Room[];
  adult: TadaMember | null;
  configured: boolean;
  task: SessionTask | null;
  completions: Completion[];
}

export interface CleanSession {
  state: UpstreamState<CleanData>;
  configured: boolean;
  rooms: Room[];
  /** The adult whose session this is (the acting member for every completion). */
  adult: TadaMember | null;
  /** null = whole house. */
  roomId: string | null;
  setRoomId: (roomId: string | null) => void;
  roomName: string | null;
  /** The ONE task Tada! picked, or null when caught up. Never a queue (D4). */
  task: SessionTask | null;
  /**
   * True from picking a room until that room's pick arrives. `task` is still
   * the scope before it: show it faded, and it can't be completed.
   */
  switching: boolean;
  /** The task just completed here, lingering with its Undo. */
  justDone: { task: SessionTask; canUndo: boolean } | null;
  completions: Completion[];
  error: string | null;
  complete: () => void;
  undo: () => void;
  /** Back to whole-house, nothing lingering. */
  reset: () => void;
}

/**
 * Maryann's guided cleaning session (spec D4): one task at a time, optionally
 * scoped to a room, plus what she has finished today. Tada! picks the task;
 * this hook only renders the pick and writes the completion. There is no queue,
 * count or "up next" anywhere in this shape, on purpose.
 */
export function useCleanSession(): CleanSession {
  const mounted = useMounted();
  const [roomId, setRoomId] = useState<string | null>(null);
  const [completing, setCompleting] = useState<{ task: SessionTask; completionId: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const dwell = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (dwell.current) clearTimeout(dwell.current);
    },
    [],
  );

  const fetcher = useCallback(async (): Promise<CleanData> => {
    const roomQ = roomId ? `?room=${encodeURIComponent(roomId)}` : "";
    const [rooms, next, done] = await Promise.all([
      getJson<RoomsPayload>("/api/tasks/rooms"),
      getJson<NextTaskPayload>(`/api/tasks/next${roomQ}`),
      getJson<DoneTodayPayload>("/api/tasks/done-today"),
    ]);
    return {
      rooms: rooms.rooms,
      adult: rooms.adult,
      configured: rooms.configured,
      task: next.task,
      completions: done.completions,
    };
  }, [roomId]);

  // The scope before stays while a newly picked room loads: the rooms, the
  // adult and done-today are the same for every scope, so the panel doesn't
  // blank. Its task is not this room's, though (see `switching`).
  const state = useUpstream<CleanData>(fetcher, {
    enabled: mounted,
    cacheKey: `clean:${roomId ?? ""}`,
    keepPrevious: true,
  });
  const { refetch, data } = state;
  // Re-scope at once on a room change rather than waiting for the next poll.
  useRefetchOn(roomId ?? "", refetch, mounted);

  const adult = data?.adult ?? null;
  const task = data?.task ?? null;
  // Until the picked room's own answer is in, Done would complete a task from
  // the scope before it (2026-12-13), for as long as Tada! took or failed.
  const switching = state.isPrevious;

  const complete = useCallback(async () => {
    if (!task || !adult || switching) return;
    setError(null);
    setCompleting({ task, completionId: null });
    try {
      const res = await fetch("/api/tasks/complete", {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({ taskId: task.id, memberId: adult.id }),
      });
      if (!res.ok) throw new Error(`complete ${res.status}`);
      const { completionId } = (await res.json()) as CompleteResult;
      setCompleting({ task, completionId });
      void refetch(); // advance the session and land the completion in done-today
      dwell.current = setTimeout(() => setCompleting(null), UNDO_WINDOW_MS);
    } catch {
      setCompleting(null);
      setError("Couldn't save that just now. Tap Done to try again.");
    }
  }, [task, adult, switching, refetch]);

  const undo = useCallback(async () => {
    const c = completing;
    if (!c?.completionId || !adult) return;
    if (dwell.current) clearTimeout(dwell.current);
    setCompleting(null);
    setError(null);
    let undone = false;
    try {
      const res = await fetch("/api/tasks/undo", {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({ completionId: c.completionId, memberId: adult.id }),
      });
      undone = res.ok;
    } catch {
      // Not undone, as far as this screen knows: said below.
    }
    // The poll shows what Tada! really has either way; a refusal used to pass
    // without a word, and the task just stayed under "done today".
    if (!undone) setError("Couldn't undo that just now.");
    void refetch();
  }, [completing, adult, refetch]);

  const reset = useCallback(() => {
    setRoomId(null);
    setCompleting(null);
    setError(null);
  }, []);

  const rooms = data?.rooms ?? [];
  return {
    state,
    configured: data?.configured ?? false,
    rooms,
    adult,
    roomId,
    setRoomId,
    roomName: rooms.find((r) => r.id === roomId)?.name ?? null,
    task,
    switching,
    justDone: completing
      ? { task: completing.task, canUndo: completing.completionId !== null }
      : null,
    completions: data?.completions ?? [],
    error,
    complete: () => void complete(),
    undo: () => void undo(),
    reset,
  };
}

// ── Her wins (Tada!), for the tile on Maryann's own page ────────────────────

/**
 * What Tada! celebrates for her: streak, ta-das, badges. `refreshKey` changes
 * when she finishes something here, so the numbers follow at once. Only polled
 * while her page is the one on screen.
 */
export function useTadaWins(enabled: boolean, refreshKey: string): UpstreamState<WinsPayload> {
  const mounted = useMounted();
  const on = mounted && enabled;
  const fetcher = useCallback(() => getJson<WinsPayload>("/api/tasks/wins"), []);
  const state = useUpstream<WinsPayload>(fetcher, { enabled: on, cacheKey: "/api/tasks/wins" });
  useRefetchOn(refreshKey, state.refetch, on);
  return state;
}

// ── The Office (Mission Control's staff), for the tile on Mitchell's page ───

/** The Office at a glance. Mission Control sends a new summary about once a minute. */
export function useOffice(enabled: boolean): UpstreamState<OfficePayload> {
  const mounted = useMounted();
  const fetcher = useCallback(() => getJson<OfficePayload>("/api/office"), []);
  return useUpstream<OfficePayload>(fetcher, { enabled: mounted && enabled, intervalMs: 30_000, cacheKey: "/api/office" });
}

/**
 * Mission Control's notifications, for the tile on Mitchell's page. Polled a
 * little faster than the glance: Mission Control pushes on every change.
 */
export function useOfficeNotifications(enabled: boolean): UpstreamState<NotificationsPayload> {
  const mounted = useMounted();
  const fetcher = useCallback(() => getJson<NotificationsPayload>("/api/office/notifications"), []);
  return useUpstream<NotificationsPayload>(fetcher, {
    enabled: mounted && enabled,
    intervalMs: 20_000,
    cacheKey: "/api/office/notifications",
  });
}

// ── Packages on the way (spec D19) ───────────────────────────────────────────

/** Packages read from Mitchell's mail on the home server, for his own page. */
export function usePackages(enabled: boolean): UpstreamState<PackagesPayload> {
  const mounted = useMounted();
  const fetcher = useCallback(() => getJson<PackagesPayload>("/api/packages"), []);
  return useUpstream<PackagesPayload>(fetcher, {
    enabled: mounted && enabled,
    intervalMs: 60_000,
    cacheKey: "/api/packages",
  });
}

// ── Weather (Open-Meteo, for the town chosen in Settings) ───────────────────

/** How often a screen asks for the forecast (the server keeps it ten minutes). */
const WEATHER_REFRESH_MS = 10 * 60_000;

/** The forecast. `data.configured` is false until a town is chosen. */
export function useWeather(): UpstreamState<WeatherPayload> {
  const mounted = useMounted();
  const fetcher = useCallback(() => getJson<WeatherPayload>("/api/weather"), []);
  return useUpstream<WeatherPayload>(fetcher, { enabled: mounted, intervalMs: WEATHER_REFRESH_MS, cacheKey: "/api/weather" });
}

// ── Family photos (kept by Hearth itself) ───────────────────────────────────

/** The photos Home cycles through. The list changes rarely, so it polls slowly. */
export function usePhotos(): UpstreamState<PhotosPayload> {
  const mounted = useMounted();
  const fetcher = useCallback(() => getJson<PhotosPayload>("/api/photos"), []);
  return useUpstream<PhotosPayload>(fetcher, { enabled: mounted, intervalMs: 10 * 60_000, cacheKey: "/api/photos" });
}

// ── Meal plan (Enchanted Spoon) ─────────────────────────────────────────────

export interface MealPlan {
  state: UpstreamState<MealPlanPayload>;
  configured: boolean;
  /** Every entry on the plan, cooked or not. */
  all: PlannedMeal[];
  /** What still shows: not cooked, and not just marked cooked here. */
  meals: PlannedMeal[];
  error: string | null;
  /** Mark one plan entry cooked. No undo: restoring lives in Enchanted Spoon. */
  cook: (meal: PlannedMeal) => void;
  /**
   * Move one meal to a new place (0-based) among the meals showing; the ones in
   * between shift over by one. The screen changes at once; the order is saved a
   * moment after the last move (a drag makes several on its way).
   */
  moveTo: (meal: PlannedMeal, to: number) => void;
  /** Save a waiting new order now (the "Done" button, the idle reset). */
  saveOrder: () => void;
  clearError: () => void;
}

export function useMealPlan(): MealPlan {
  const mounted = useMounted();
  // Entries dropped by a "Mark cooked" tap (and when, ms), until the plan itself
  // reports them cooked.
  const [hidden, setHidden] = useState<Map<string, number>>(new Map());
  const [error, setError] = useState<string | null>(null);
  // The order moved to here (entry ids, top to bottom) and when it was last
  // touched or saved, until a read of the plan agrees or it has disagreed for
  // long enough to be believed (the same bridge as `hidden`).
  const [order, setOrder] = useState<{ ids: string[]; at: number } | null>(null);
  // The order still to be sent, its timer, and how many saves are on the way.
  const unsaved = useRef<string[] | null>(null);
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const saving = useRef(0);

  const fetcher = useCallback(() => getJson<MealPlanPayload>("/api/meals"), []);
  const state = useUpstream<MealPlanPayload>(fetcher, {
    enabled: mounted,
    cacheKey: "/api/meals",
    // A meal marked cooked here stays hidden until a read of the plan agrees
    // (cooked, or gone), or has disagreed for long enough to be believed. It
    // used to come back as soon as the refetch after the write settled, even
    // when that refetch had failed or been overtaken, with its Cooked button,
    // asking to be marked again (2026-12-13).
    onData: (payload) => {
      const waiting = new Set(payload.meals.filter((m) => !m.isCompleted).map((m) => m.entryId));
      const now = Date.now();
      setHidden((prev) => {
        const next = new Map([...prev].filter(([id, at]) => waiting.has(id) && now - at < COOKED_SETTLE_MS));
        return next.size === prev.size ? prev : next;
      });
      // A new order is let go once the plan shows it, or once nothing is left to
      // send and the plan has disagreed for longer than a save takes to show.
      const settled = !unsaved.current && saving.current === 0;
      setOrder((prev) => {
        if (!prev) return prev;
        const uncooked = payload.meals.filter((m) => !m.isCompleted);
        if (agreesWith(uncooked, prev.ids.filter((id) => waiting.has(id)))) return settled ? null : prev;
        return settled && now - prev.at > COOKED_SETTLE_MS ? null : prev;
      });
    },
  });
  const { refetch } = state;

  const unhide = useCallback((entryId: string) => {
    setHidden((prev) => {
      if (!prev.has(entryId)) return prev;
      const next = new Map(prev);
      next.delete(entryId);
      return next;
    });
  }, []);

  const cook = useCallback(
    async (meal: PlannedMeal) => {
      setError(null);
      const at = Date.now();
      setHidden((prev) => new Map(prev).set(meal.entryId, at)); // vanish at once
      try {
        const res = await fetch("/api/meals/complete", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ entryId: meal.entryId }),
        });
        if (!res.ok) throw new Error(`complete ${res.status}`);
        void refetch(); // `onData` lets go of the entry once the plan says cooked
      } catch {
        // It didn't take: put the meal back, with its button, and say so.
        unhide(meal.entryId);
        setError(`Couldn't mark ${meal.name} cooked just now. Try again.`);
      }
    },
    [refetch, unhide],
  );

  const all = useMemo(() => state.data?.meals ?? [], [state.data]);
  const meals = useMemo(() => {
    const showing = all.filter((m) => !m.isCompleted && !hidden.has(m.entryId));
    return order ? placeInOrder(showing, order.ids) : showing;
  }, [all, hidden, order]);

  /**
   * Send the waiting order. One sender at a time: a move made while a save is on
   * its way is picked up by that sender's next turn round the loop, so saves
   * reach Enchanted Spoon in the order they were made.
   */
  const saveOrder = useCallback(async () => {
    if (saveTimer.current) clearTimeout(saveTimer.current);
    saveTimer.current = null;
    if (saving.current > 0) return;
    saving.current += 1;
    try {
      while (unsaved.current) {
        const ids = unsaved.current;
        unsaved.current = null;
        const res = await fetch("/api/meals/order", {
          method: "PUT",
          headers: JSON_HEADERS,
          body: JSON.stringify({ entryIds: ids }),
        });
        if (res.status === 409) {
          // A meal left the plan on another screen: nothing moved. Show the plan as it is.
          unsaved.current = null;
          setOrder(null);
          setError("The dinner plan changed somewhere else, so here it is again. Move them once more.");
        } else if (!res.ok) {
          throw new Error(`order ${res.status}`);
        } else {
          setOrder((prev) => (prev ? { ...prev, at: Date.now() } : prev));
        }
      }
    } catch {
      unsaved.current = null;
      setOrder(null);
      setError("Couldn't save the new order just now. Try again.");
    } finally {
      saving.current -= 1;
      void refetch();
    }
  }, [refetch]);

  const moveTo = useCallback(
    (meal: PlannedMeal, to: number) => {
      const ids = meals.map((m) => m.entryId);
      const from = ids.indexOf(meal.entryId);
      if (from < 0 || to < 0 || to >= ids.length || to === from) return;
      ids.splice(to, 0, ...ids.splice(from, 1));
      setError(null);
      setOrder({ ids, at: Date.now() });
      unsaved.current = ids;
      if (saveTimer.current) clearTimeout(saveTimer.current);
      saveTimer.current = setTimeout(() => void saveOrder(), ORDER_SAVE_DELAY_MS);
    },
    [meals, saveOrder],
  );

  const flushOrder = useCallback(() => void saveOrder(), [saveOrder]);

  // Leaving the page doesn't lose a move: send what is waiting.
  useEffect(
    () => () => {
      if (saveTimer.current) clearTimeout(saveTimer.current);
      if (unsaved.current) void saveOrder();
    },
    [saveOrder],
  );

  return {
    state,
    configured: state.data?.configured ?? false,
    all,
    meals,
    error,
    cook: (meal) => void cook(meal),
    moveTo,
    saveOrder: flushOrder,
    clearError: () => setError(null),
  };
}

// ── Shopping list (Enchanted Spoon) ─────────────────────────────────────────

/** The line shown after an add. */
export interface AddNotice {
  tone: "ok" | "info" | "error";
  text: string;
}

export interface ShoppingList {
  state: UpstreamState<ShoppingListPayload>;
  configured: boolean;
  /** Still-needed items only (checked-off ones stay in Enchanted Spoon). */
  needed: ShoppingItem[];
  adding: boolean;
  notice: AddNotice | null;
  /** Lower-cased name of the item just added, for a highlight. */
  fresh: string | null;
  /** Add one item by name. Resolves true when it was sent. */
  add: (name: string) => Promise<boolean>;
  clearNotice: () => void;
}

function noticeFor(result: AddShoppingItemResult): AddNotice {
  switch (result.status) {
    case "already_listed":
      return { tone: "info", text: `${result.name} is already on the list.` };
    case "reactivated":
      return { tone: "ok", text: `${result.name} is back on the list.` };
    default:
      return { tone: "ok", text: `Added ${result.name}.` };
  }
}

export function useShoppingList(): ShoppingList {
  const mounted = useMounted();
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState<AddNotice | null>(null);
  const [fresh, setFresh] = useState<string | null>(null);

  const fetcher = useCallback(() => getJson<ShoppingListPayload>("/api/shopping"), []);
  const state = useUpstream<ShoppingListPayload>(fetcher, { enabled: mounted, cacheKey: "/api/shopping" });
  const { refetch } = state;

  const add = useCallback(
    async (raw: string): Promise<boolean> => {
      const name = raw.trim();
      if (!name || adding) return false;
      setAdding(true);
      setNotice(null);
      try {
        const res = await fetch("/api/shopping/items", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ name }),
        });
        if (!res.ok) throw new Error(`add ${res.status}`);
        const result = (await res.json()) as AddShoppingItemResult;
        setNotice(noticeFor(result));
        setFresh(result.name.toLowerCase());
        // Not waited for: the field is free for the next item as soon as this
        // one is in (see AddItemBar, which gives the text back on a failure).
        void refetch();
        return true;
      } catch {
        // Named, because the field may already hold the next item by now.
        setNotice({ tone: "error", text: `Couldn't add ${name} just now. Try again.` });
        return false;
      } finally {
        setAdding(false);
      }
    },
    [adding, refetch],
  );

  const needed = useMemo(
    () => (state.data?.items ?? []).filter((i) => !i.have),
    [state.data],
  );

  return {
    state,
    configured: state.data?.configured ?? false,
    needed,
    adding,
    notice,
    fresh,
    add,
    clearNotice: useCallback(() => {
      setNotice(null);
      setFresh(null);
    }, []),
  };
}

// ── The Amazon list (Hearth's own, spec D20) ────────────────────────────────

export interface AmazonShelf {
  state: UpstreamState<AmazonListPayload>;
  items: AmazonItem[];
  /** A phone is texting the list to Amazon. */
  texting: boolean;
  /** Say yes to texting one, or to texting it again. */
  approve: (id: string) => Promise<void>;
  /** What went wrong with the last "Done" or yes, in words, or null. */
  error: string | null;
  /** Take one off. It leaves the list at once and comes back if that failed. */
  remove: (id: string) => Promise<void>;
  /** Save the product a name means. Resolves with what is wrong, or null when saved. */
  choose: (id: string, link: string) => Promise<string | null>;
}

export function useAmazonList(): AmazonShelf {
  const mounted = useMounted();
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const fetcher = useCallback(() => getJson<AmazonListPayload>("/api/amazon"), []);
  const state = useUpstream<AmazonListPayload>(fetcher, { enabled: mounted, cacheKey: "/api/amazon" });
  const { refetch } = state;

  const remove = useCallback(async (id: string) => {
    setError(null);
    setGone((ids) => new Set(ids).add(id));
    try {
      const res = await fetch(`/api/amazon/items/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!res.ok) throw new Error(`remove ${res.status}`);
      // An id is never used again, so it can stay in `gone`.
      void refetch();
    } catch {
      setGone((ids) => new Set([...ids].filter((i) => i !== id)));
      setError("That didn't save. Try again.");
    }
  }, [refetch]);

  const approve = useCallback(async (id: string) => {
    setError(null);
    try {
      const res = await fetch(`/api/amazon/items/${encodeURIComponent(id)}`, { method: "POST" });
      if (!res.ok) throw new Error(`approve ${res.status}`);
      await refetch();
    } catch {
      setError("That didn't save. Try again.");
    }
  }, [refetch]);

  const choose = useCallback(async (id: string, link: string): Promise<string | null> => {
    try {
      const res = await fetch(`/api/amazon/items/${encodeURIComponent(id)}`, {
        method: "PUT",
        headers: JSON_HEADERS,
        body: JSON.stringify({ link }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { error?: string } | null;
        return body?.error ?? "That didn't save. Try again.";
      }
      await refetch();
      return null;
    } catch {
      return "That didn't save. Try again.";
    }
  }, [refetch]);

  const items = useMemo(() => (state.data?.items ?? []).filter((i) => !gone.has(i.id)), [state.data, gone]);
  return { state, items, texting: state.data?.texting ?? false, error, remove, approve, choose };
}

// ── Lights (Govee) ──────────────────────────────────────────────────────────

/** True while the page is on screen. The lights poll only then: Govee's limits are tight. */
function usePageVisible(): boolean {
  return useSyncExternalStore(
    (notify) => {
      document.addEventListener("visibilitychange", notify);
      return () => document.removeEventListener("visibilitychange", notify);
    },
    () => document.visibilityState === "visible",
    () => false,
  );
}

/** What a light will look like once `patch` lands, drawn at once (optimistic). */
function predict(light: LightView, patch: Omit<LightsChange, "lights">): Partial<LightView> {
  if (patch.power !== undefined) return { on: patch.power };
  if (patch.brightness !== undefined) return { brightness: patch.brightness, on: true };
  if (patch.rgb !== undefined) return { rgb: patch.rgb, kelvin: null, on: true };
  if (patch.kelvin !== undefined && light.can.kelvin) {
    const [lo, hi] = light.can.kelvin;
    return { kelvin: Math.round(Math.min(Math.max(patch.kelvin, lo), hi)), rgb: null, on: true };
  }
  return {};
}

/**
 * The household's Govee lights: polled every 30 s while the page is visible,
 * with optimistic changes. A change that Govee refuses snaps back and leaves a
 * message naming the light.
 *
 * A full read asks Govee about every light and takes a few seconds, so until
 * the first one lands the page shows what Hearth last knew (`?cached=1`, the
 * bar's switch's read, answered from memory). Before this the page sat on its
 * loading state for up to 13 s on the wall (Mitchell via Penelope, 2026-12-14).
 */
export function useLights() {
  const mounted = useMounted();
  const visible = usePageVisible();
  const fetcher = useCallback(() => getJson<LightsPayload>("/api/lights"), []);
  const fresh = useUpstream<LightsPayload>(fetcher, { enabled: mounted && visible, intervalMs: 30_000, cacheKey: "/api/lights" });
  const { refetch } = fresh;
  const [known, setKnown] = useState<LightsPayload | null>(null);
  useEffect(() => {
    if (!mounted) return;
    let gone = false;
    getJson<LightsPayload>("/api/lights?cached=1")
      .then((data) => {
        if (!gone) setKnown(data);
      })
      .catch(() => {
        // The full read still comes; this was only a head start.
      });
    return () => {
      gone = true;
    };
  }, [mounted]);
  // The full read once it has landed; until then what Hearth last knew.
  const state: UpstreamState<LightsPayload> =
    fresh.data !== null || known === null ? fresh : { ...fresh, data: known, isLoading: false, failed: false, lastUpdated: null };
  useEffect(() => {
    const on = () => void refetch();
    window.addEventListener(LIGHTS_CHANGED_EVENT_FOR_PAGE, on);
    return () => window.removeEventListener(LIGHTS_CHANGED_EVENT_FOR_PAGE, on);
  }, [refetch]);
  const [overrides, setOverrides] = useState<Record<string, { seq: number; patch: Partial<LightView> }>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const seqRef = useRef(0);

  const lights = useMemo(
    () => (state.data?.lights ?? []).map((l) => (overrides[l.id] ? { ...l, ...overrides[l.id].patch } : l)),
    [state.data, overrides],
  );

  const change = useCallback(
    async (targets: LightView[], patch: Omit<LightsChange, "lights">) => {
      const ready = targets.filter((l) => l.online);
      if (ready.length === 0) return;
      const seq = ++seqRef.current;
      setNotice(null);
      setOverrides((prev) => {
        const next = { ...prev };
        for (const l of ready) next[l.id] = { seq, patch: { ...prev[l.id]?.patch, ...predict(l, patch) } };
        return next;
      });
      let failed: LightsChangeResult["failed"] = [];
      try {
        const res = await fetch("/api/lights", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ lights: ready.map((l) => l.id), ...patch } satisfies LightsChange),
        });
        const body = (await res.json().catch(() => null)) as (LightsChangeResult & { error?: string }) | null;
        if (!res.ok) {
          setNotice(body?.error ?? "Couldn't change the lights just now.");
        } else {
          failed = body?.failed ?? [];
          if (failed.length === 1) setNotice(`${failed[0].name}: ${failed[0].error}`);
          else if (failed.length > 1) setNotice(`${failed.length} lights didn't change: ${failed.map((f) => f.name).join(", ")}.`);
        }
      } catch {
        setNotice("Couldn't reach Hearth just now.");
      }
      // The server remembers what it set, so this read is answered from its cache.
      await refetch();
      announceLights();
      // Retire this change's overrides, unless a newer change to the same light is in flight.
      setOverrides((prev) => {
        const next = { ...prev };
        for (const l of ready) if (next[l.id]?.seq === seq) delete next[l.id];
        return next;
      });
    },
    [refetch],
  );

  const [pendingMode, setPendingMode] = useState<LightAction | null>(null);
  /** A mode, or all on/off, for every room or some (see POST /api/lights/mode). */
  const runMode = useCallback(
    async (action: LightAction, rooms: string[] | "all" = "all") => {
      setPendingMode(action);
      setNotice(null);
      const answer = await postLightsMode({ action, rooms });
      if (answer.error) setNotice(answer.error);
      else if (answer.failed.length > 0) setNotice(`${answer.failed.length === 1 ? answer.failed[0].name : `${answer.failed.length} lights`} didn't change.`);
      await refetch();
      setPendingMode(null);
      announceLights();
    },
    [refetch],
  );

  return {
    state,
    configured: state.data?.configured ?? false,
    lights,
    mode: state.data?.mode ?? null,
    pendingMode,
    change,
    runMode,
    notice,
    clearNotice: useCallback(() => setNotice(null), []),
  };
}

/** Fired on `window` after the lights were changed from this screen, so the bar's switch catches up at once. */
const LIGHTS_CHANGED_EVENT = "hearth:lights";

function announceLights(): void {
  window.dispatchEvent(new Event(LIGHTS_CHANGED_EVENT));
}

async function postLightsMode(request: LightsModeRequest): Promise<{ error: string | null; failed: LightsChangeResult["failed"]; result: LightsChangeResult | null }> {
  try {
    const res = await fetch("/api/lights/mode", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(request) });
    const body = (await res.json().catch(() => null)) as (LightsChangeResult & { error?: string }) | null;
    if (!res.ok) return { error: body?.error ?? "Couldn't change the lights just now.", failed: [], result: null };
    return { error: null, failed: body?.failed ?? [], result: body };
  } catch {
    return { error: "Couldn't reach Hearth just now.", failed: [], result: null };
  }
}

/**
 * The bar's whole-house switch: whether any light is on, from what Hearth last
 * knew (`?cached=1`, no Govee calls, so every screen can poll it), and a toggle
 * that turns everything off when any light is on, else on.
 */
export function useLightsSwitch() {
  const mounted = useMounted();
  const visible = usePageVisible();
  const fetcher = useCallback(() => getJson<LightsPayload>("/api/lights?cached=1"), []);
  const state = useUpstream<LightsPayload>(fetcher, { enabled: mounted && visible, intervalMs: 30_000, cacheKey: "/api/lights?cached=1" });
  const { refetch } = state;
  const [busy, setBusy] = useState(false);
  const [optimistic, setOptimistic] = useState<boolean | null>(null);

  useEffect(() => {
    const on = () => void refetch();
    window.addEventListener(LIGHTS_CHANGED_EVENT, on);
    return () => window.removeEventListener(LIGHTS_CHANGED_EVENT, on);
  }, [refetch]);

  const lights = state.data?.lights ?? [];
  const anyOn = optimistic ?? lights.some((l) => l.online && l.on);

  const toggle = useCallback(async () => {
    if (busy) return;
    setBusy(true);
    setOptimistic(!anyOn);
    // What the button says, not "toggle": the label comes from what Hearth last
    // knew (it can be minutes old), while a toggle is decided from a fresh
    // read. After "Penelope, lights off" the button still read "All off", and
    // a tap turned the house on.
    await postLightsMode({ action: anyOn ? "off" : "on" });
    await refetch();
    setOptimistic(null);
    setBusy(false);
    window.dispatchEvent(new Event(LIGHTS_CHANGED_EVENT_FOR_PAGE));
  }, [anyOn, busy, refetch]);

  return {
    shown: (state.data?.configured ?? false) && lights.length > 0,
    anyOn,
    busy,
    toggle,
  };
}

/** Fired after the bar's switch, so an open Lights page reads the lights again. */
const LIGHTS_CHANGED_EVENT_FOR_PAGE = "hearth:lights-switched";

/** The lights' schedules, read once and saved as a whole list. */
export function useLightSchedules(enabled: boolean) {
  const fetcher = useCallback(() => getJson<LightSchedulesPayload>("/api/lights/schedules"), []);
  const state = useUpstream<LightSchedulesPayload>(fetcher, { enabled, intervalMs: 5 * 60_000 });
  const { refetch } = state;
  const [error, setError] = useState<string | null>(null);
  const save = useCallback(
    async (schedules: LightSchedule[]): Promise<boolean> => {
      setError(null);
      try {
        const res = await fetch("/api/lights/schedules", { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ schedules }) });
        const body = (await res.json().catch(() => null)) as { error?: string } | null;
        if (!res.ok) {
          setError(body?.error ?? "Couldn't save the schedules just now.");
          return false;
        }
      } catch {
        setError("Couldn't reach Hearth just now.");
        return false;
      }
      await refetch();
      return true;
    },
    [refetch],
  );
  return { state, schedules: state.data?.schedules ?? [], save, error };
}

/** What each light mode does (null until read), and saving one mode (`null`: back to the usual). */
export function useLightModes() {
  const fetcher = useCallback(() => getJson<LightModesPayload>("/api/lights/modes"), []);
  const state = useUpstream<LightModesPayload>(fetcher, { enabled: true, intervalMs: 5 * 60_000 });
  const { refetch } = state;
  const [error, setError] = useState<string | null>(null);
  const save = useCallback(
    async (mode: LightMode, setup: ModeSetup | null): Promise<boolean> => {
      setError(null);
      try {
        const res = await fetch("/api/lights/modes", { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ mode, setup }) });
        const body = (await res.json().catch(() => null)) as { error?: string } | null;
        if (!res.ok) {
          setError(body?.error ?? "Couldn't save that just now.");
          return false;
        }
      } catch {
        setError("Couldn't reach Hearth just now.");
        return false;
      }
      await refetch();
      // The page's modes: a changed one is no longer the one the house is in.
      window.dispatchEvent(new Event(LIGHTS_CHANGED_EVENT_FOR_PAGE));
      return true;
    },
    [refetch],
  );
  return { modes: state.data?.modes ?? null, loading: state.isLoading, save, error };
}

/**
 * The room's volume (Settings → Volume): the settings, the levels the bridge
 * last reported, and the two writes. Refetches after every write and whenever
 * the timers poll says the volume changed (the dial, a voice command).
 */
export function useVolume(enabled = true) {
  const fetcher = useCallback(() => getJson<VolumePayload>("/api/volume"), []);
  const state = useUpstream<VolumePayload>(fetcher, { enabled, intervalMs: 30_000, cacheKey: "/api/volume" });
  const { refetch } = state;
  const [error, setError] = useState<string | null>(null);
  const send = useCallback(
    async (method: "PUT" | "POST", body: unknown): Promise<boolean> => {
      setError(null);
      try {
        const res = await fetch("/api/volume", { method, headers: JSON_HEADERS, body: JSON.stringify(body) });
        const answer = (await res.json().catch(() => null)) as { error?: string } | null;
        if (!res.ok) {
          setError(answer?.error ?? "Couldn't change the volume just now.");
          return false;
        }
      } catch {
        setError("Couldn't reach Hearth just now.");
        return false;
      }
      await refetch();
      return true;
    },
    [refetch],
  );
  const save = useCallback((patch: { schedule?: Partial<VolumeSchedule>; alarm?: number | null }) => send("PUT", patch), [send]);
  const setMaster = useCallback((master: number) => send("POST", { master }), [send]);
  return { state, volume: state.data ?? null, save, setMaster, error };
}
