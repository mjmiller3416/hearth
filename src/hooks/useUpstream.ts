"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { EMBER_CHANGED_EVENT } from "@/lib/ember/types";

// Shared polling hook implementing Hearth's stale-data contract (spec §6.2):
//
//   1. Keep the last known good data across failures.
//   2. Expose a `lastUpdated` timestamp.
//   3. Flip `isStale` only after two consecutive failed polls: a single blip
//      should not put an "as of" stamp on the wall.
//   4. Never throw to the view; degrade quietly.
//
// It also refetches when the page comes back into view (a phone unlocked, a tab
// switched back to), so a pocketed phone never shows this morning's list, and
// when Ember says it changed something (a timer set or an item added by voice
// shows at once instead of on the next poll).

const STALE_AFTER = 2;

/**
 * The last good result of every source with a `cacheKey`, kept for the life of
 * the page. A view mounted again (the wall going back to a page it showed a
 * minute ago) starts from it and refetches in the background, instead of
 * showing its loading state and filling in piece by piece. Only ever filled in
 * the browser, after a fetch, so a server render and its hydration never see it.
 */
const lastGood = new Map<string, { data: unknown; at: number }>();
/** Coming back into view refetches only if the data is at least this old. */
const REFOCUS_MIN_AGE_MS = 15_000;
/**
 * A first load that fails is tried once more this soon, not a whole interval
 * later: with nothing to show, a view otherwise sat on its loading state for a
 * minute before it could say the source can't be reached.
 */
const FIRST_RETRY_MS = 5_000;

export interface UpstreamState<T> {
  /** Last good data, or null before the first successful load. */
  data: T | null;
  /**
   * True when `data` was fetched under an earlier `cacheKey` (another month,
   * week or room) and this key's own hasn't arrived yet. Only ever true with
   * `keepPrevious`; the view must not present it as the current key's.
   */
  isPrevious: boolean;
  /** Epoch ms of the last successful fetch, or null. */
  lastUpdated: number | null;
  /** True after STALE_AFTER consecutive failures. */
  isStale: boolean;
  /** True only before the first successful load. */
  isLoading: boolean;
  /** True when nothing has ever loaded and the fetch keeps failing. */
  failed: boolean;
  error: unknown;
  /** Force a fetch now; resolves once that run settles (or is superseded). */
  refetch: () => Promise<void>;
}

export interface UpstreamOptions<T> {
  /** Poll interval in ms. Default 60s (spec §5). */
  intervalMs?: number;
  /** Set false to pause polling entirely. */
  enabled?: boolean;
  /**
   * Names this source (usually its URL). With one, a remount starts from the
   * last good result instead of from nothing. Leave it out for data that must
   * not outlive the view.
   */
  cacheKey?: string;
  /**
   * What to return after `cacheKey` changes (another month, week or room) and
   * before that key's data arrives. By default nothing: one key's data is
   * never returned under another. With this set, the previous key's data
   * stays, marked `isPrevious`, for a view that fades the old one instead of
   * blanking (School's week) or whose payload is partly the same for every key
   * (the calendar's people, the cleaning rooms).
   */
  keepPrevious?: boolean;
  /**
   * Called with each successful result, right after it is committed. The place
   * to retire optimistic state the poll now agrees with.
   */
  onData?: (data: T) => void;
}

export function useUpstream<T>(
  fetcher: () => Promise<T>,
  options: UpstreamOptions<T> = {},
): UpstreamState<T> {
  const { intervalMs = 60_000, enabled = true, onData, cacheKey, keepPrevious = false } = options;

  // The data together with the key it was fetched under (2026-12-13). The key
  // can change under a mounted hook, and the old key's data used to be handed
  // back as the new key's until the fetch landed: the next month drawn from
  // this month's events, a room's "Done" on another room's task.
  const [held, setHeld] = useState<{ key: string | undefined; data: T; at: number } | null>(() => {
    const cached = cacheKey ? lastGood.get(cacheKey) : undefined;
    return cached ? { key: cacheKey, data: cached.data as T, at: cached.at } : null;
  });
  const [isStale, setIsStale] = useState(false);
  const [error, setError] = useState<unknown>(null);

  // Keep the latest fetcher and callback without re-subscribing the interval.
  const fetcherRef = useRef(fetcher);
  const onDataRef = useRef(onData);
  const keyRef = useRef(cacheKey);
  useLayoutEffect(() => {
    fetcherRef.current = fetcher;
    onDataRef.current = onData;
    keyRef.current = cacheKey;
  });
  const failuresRef = useRef(0);
  const lastOkRef = useRef(0);
  /** Whether there has ever been anything to show (a cached start counts). */
  const loadedRef = useRef(held !== null);
  // Generation guard: only the most-recently-started run may commit. A refetch
  // on scope change (calendar month/week nav, Clean room switch) can overlap a
  // poll in flight, and without this a slower earlier response could land last
  // and overwrite the newer scope's data.
  const runIdRef = useRef(0);

  const run = useCallback(async () => {
    const myId = ++runIdRef.current;
    // The key this run fetches for. By the time it lands the view may have
    // moved on, and the result still belongs to this one.
    const key = keyRef.current;
    try {
      const next = await fetcherRef.current();
      if (myId !== runIdRef.current) return; // superseded by a newer run
      failuresRef.current = 0;
      lastOkRef.current = Date.now();
      loadedRef.current = true;
      if (key) lastGood.set(key, { data: next, at: lastOkRef.current });
      setHeld({ key, data: next, at: lastOkRef.current });
      setIsStale(false);
      setError(null);
      onDataRef.current?.(next);
    } catch (err) {
      if (myId !== runIdRef.current) return; // superseded by a newer run
      // Retain the last good `data`; only escalate to stale after N failures.
      failuresRef.current += 1;
      setError(err);
      if (failuresRef.current >= STALE_AFTER) setIsStale(true);
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let retry: ReturnType<typeof setTimeout> | null = null;
    const tick = () => {
      if (cancelled) return;
      void run().then(() => {
        // Nothing has loaded yet and the first try just failed: once more, soon.
        if (cancelled || retry !== null || loadedRef.current || failuresRef.current !== 1) return;
        retry = setTimeout(tick, FIRST_RETRY_MS);
      });
    };
    tick(); // immediate first load
    const id = setInterval(tick, intervalMs);
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      if (Date.now() - lastOkRef.current >= REFOCUS_MIN_AGE_MS) tick();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener(EMBER_CHANGED_EVENT, tick);
    return () => {
      cancelled = true;
      clearInterval(id);
      if (retry !== null) clearTimeout(retry);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener(EMBER_CHANGED_EVENT, tick);
    };
  }, [enabled, intervalMs, run]);

  // Only what was fetched under the key the caller has now, unless the caller
  // asked to keep the previous key's on screen (and is told that it is).
  const mine = held !== null && held.key === cacheKey ? held : null;
  const shown = mine ?? (keepPrevious ? held : null);
  const data = shown ? shown.data : null;

  return {
    data,
    isPrevious: shown !== null && mine === null,
    lastUpdated: shown ? shown.at : null,
    isStale,
    isLoading: data === null && !isStale,
    failed: data === null && isStale,
    error,
    refetch: run,
  };
}
