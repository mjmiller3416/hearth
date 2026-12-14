"use client";

import { useEffect, useRef } from "react";
import { usePathname } from "next/navigation";
import { useDeviceClass } from "@/lib/prefs";
import { MAX_EVENTS_PER_BATCH, MAX_LABEL, type UsageEvent } from "@/lib/usage/types";

// Records how this screen is used (src/lib/usage): each page and how long it
// was on screen, each tap with the control's label, and page errors. Batches
// go to POST /api/usage every FLUSH_MS and when the page is hidden or closed.
// Never records text that was typed: taps inside the on-screen keyboard, the
// PIN keypad (`data-no-usage`) and text fields are skipped.

const FLUSH_MS = 15_000;
/**
 * The same page error is recorded once in this long (2026-12-13). One that
 * repeats (a poll failing every few seconds on a wall that is on all day)
 * otherwise fills the day's record, and crowds the taps out of a full queue.
 */
const SAME_ERROR_EVERY_MS = 5 * 60_000;
/** How many different errors are remembered for that. */
const MAX_ERRORS_KNOWN = 50;
/** A batch the server answers but won't take is sent again this many times, then dropped. */
const MAX_REFUSALS = 4;
const SCREEN_KEY = "hearth.screenId";
/** What counts as a control. */
const CONTROLS = 'button, a[href], [role="button"], [role="switch"], [role="tab"], [role="option"], [role="menuitem"], select, input[type="range"], input[type="checkbox"]';

/** A random id per browser, kept, so one screen's events can be followed. */
function screenId(): string {
  try {
    let id = localStorage.getItem(SCREEN_KEY);
    if (!id) {
      id = Math.random().toString(36).slice(2, 10);
      localStorage.setItem(SCREEN_KEY, id);
    }
    return id;
  } catch {
    return "unknown";
  }
}

/** The label a person would read for a control: its aria-label, title or first line of text. */
function labelOf(el: Element): string {
  const named = el.getAttribute("aria-label") || el.getAttribute("title");
  const text = named || (el as HTMLElement).innerText || el.textContent || "";
  const first = text.split("\n").map((t) => t.trim()).find(Boolean) ?? "";
  if (first) return first.slice(0, MAX_LABEL);
  if (el instanceof HTMLAnchorElement) return el.getAttribute("href") ?? "link";
  return el.tagName.toLowerCase();
}

export function UsageTracker() {
  const pathname = usePathname();
  const device = useDeviceClass();
  const queue = useRef<UsageEvent[]>([]);
  const page = useRef<{ path: string; since: number } | null>(null);
  const deviceRef = useRef(device);

  useEffect(() => {
    deviceRef.current = device;
  }, [device]);

  // A page view, with the time spent on the one before.
  useEffect(() => {
    const now = Date.now();
    const before = page.current;
    if (before?.path === pathname) return; // the same page again (a remount), not a visit
    queue.current.push({
      at: new Date(now).toISOString(),
      kind: "page",
      path: pathname,
      ...(before ? { from: before.path, ms: now - before.since } : {}),
    });
    page.current = { path: pathname, since: now };
  }, [pathname]);

  useEffect(() => {
    const push = (event: Omit<UsageEvent, "at" | "path">) => {
      if (queue.current.length >= MAX_EVENTS_PER_BATCH * 2) return; // never grows without bound offline
      queue.current.push({ at: new Date().toISOString(), path: page.current?.path ?? location.pathname, ...event });
    };
    /** When each error was last recorded (see SAME_ERROR_EVERY_MS). */
    const errorAt = new Map<string, number>();
    const pushError = (message: string) => {
      const label = message.slice(0, 160);
      const now = Date.now();
      const before = errorAt.get(label);
      if (before !== undefined && now - before < SAME_ERROR_EVERY_MS) return;
      if (errorAt.size >= MAX_ERRORS_KNOWN) errorAt.clear();
      errorAt.set(label, now);
      push({ kind: "error", label });
    };
    /** A batch that wasn't taken goes back to the front for the next try; the queue never outgrows three batches. */
    const putBack = (events: UsageEvent[]) => {
      queue.current = [...events, ...queue.current].slice(0, MAX_EVENTS_PER_BATCH * 3);
    };
    /** Batches in a row that the server answered but did not take. */
    let refused = 0;
    const flush = (leaving = false) => {
      if (queue.current.length === 0) return;
      const events = queue.current.splice(0, MAX_EVENTS_PER_BATCH);
      const body = JSON.stringify({ screen: screenId(), device: deviceRef.current, events });
      if (leaving && navigator.sendBeacon?.("/api/usage", new Blob([body], { type: "application/json" }))) return;
      void fetch("/api/usage", { method: "POST", headers: { "content-type": "application/json" }, body, keepalive: leaving }).then(
        (res) => {
          if (res.ok) {
            refused = 0;
            return;
          }
          // Answered, but not taken (2026-12-13: this counted as sent, so a
          // deploy's 502s lost whatever was in flight). A server that is
          // failing gets the batch again; a request it calls wrong (4xx) would
          // be refused the same way every time, so that one is let go, and so
          // is a batch refused several times running, which would otherwise
          // hold up everything behind it.
          if (res.status < 500 && res.status !== 429) return;
          refused += 1;
          if (refused > MAX_REFUSALS) refused = 0;
          else putBack(events);
        },
        () => {
          // Offline: put them back for the next try.
          putBack(events);
        },
      );
    };
    const onClick = (e: MouseEvent) => {
      const target = e.target instanceof Element ? e.target : null;
      if (!target || target.closest("[data-no-usage]")) return;
      if (target.closest('input[type="text"], input[type="search"], input:not([type]), textarea, [contenteditable="true"]')) return;
      const control = target.closest(CONTROLS);
      if (control) push({ kind: "tap", label: labelOf(control) });
    };
    const onError = (e: ErrorEvent) => pushError(String(e.message || "error"));
    const onRejection = (e: PromiseRejectionEvent) => {
      const reason = e.reason instanceof Error ? e.reason.message : String(e.reason ?? "rejection");
      pushError(reason);
    };
    const onHide = () => {
      if (document.visibilityState === "hidden") flush(true);
    };
    const onLeave = () => flush(true);
    document.addEventListener("click", onClick, true);
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    document.addEventListener("visibilitychange", onHide);
    window.addEventListener("pagehide", onLeave);
    const timer = setInterval(() => flush(), FLUSH_MS);
    return () => {
      document.removeEventListener("click", onClick, true);
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
      document.removeEventListener("visibilitychange", onHide);
      window.removeEventListener("pagehide", onLeave);
      clearInterval(timer);
      flush(true);
    };
  }, []);

  return null;
}
