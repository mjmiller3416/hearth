"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { AlarmClock, BellRing, Timer, X } from "lucide-react";
import { useTimeZone } from "@/components/common/TimeZone";
import { Button } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { useUpstream } from "@/hooks/useUpstream";
import { chime } from "@/lib/ember/audio";
import { EMBER_CHANGED_EVENT, RING_FOR_MS, type EmberTimer, type TimersPayload } from "@/lib/ember/types";
import { useMounted } from "@/lib/prefs";
import { wakeScreen } from "@/lib/screenSchedule";
import { dateFormat } from "@/lib/intl";
import { setScreenVolume, setTimerRinging } from "@/lib/volume/client";

// Timers and alarms on screen: a chip in the bar while one runs, and a
// full-screen "time's up" with a chime when one rings. They are set by voice
// ("Ember, ten minutes for the pasta") and kept by Hearth, so every screen
// shows the same ones and any screen can quiet one.

/** How often a screen asks what is running. A new timer also arrives at once (the "changed" event). */
const REFRESH_MS = 20_000;
/**
 * When a ring ends the bridge puts the room's level back and reports it a
 * moment later: the screen looks again at these delays (as the music does
 * after a command). Until 2026-12-13 it waited for its next poll, and for up
 * to 20 s kept turning its own voice and music down against a tablet level
 * that was no longer true.
 */
const SETTLE_AT_MS = [1000, 2500, 5000];
/**
 * Waits between tries at telling Hearth a timer was stopped (it may be
 * restarting for a deploy, or the Wi-Fi may have dropped for a moment). After
 * the last one the timer is shown again as the server has it.
 */
const CANCEL_RETRY_MS = [1000, 3000, 6000, 15_000, 30_000, 60_000];
/** One try at the server may take this long. */
const CANCEL_TRY_MS = 10_000;

async function getTimers(): Promise<TimersPayload> {
  const res = await fetch("/api/ember/timers", { cache: "no-store" });
  if (!res.ok) throw new Error(`/api/ember/timers ${res.status}`);
  return res.json() as Promise<TimersPayload>;
}

/** Tell Hearth a timer was stopped or cancelled. True once it knows, or no longer has it. */
async function tellCancelled(id: string): Promise<boolean> {
  const abort = new AbortController();
  const limit = setTimeout(() => abort.abort(), CANCEL_TRY_MS);
  try {
    const res = await fetch(`/api/ember/timers/${id}`, { method: "DELETE", signal: abort.signal });
    // 404: already gone (stopped on another screen, or by voice).
    return res.ok || res.status === 404;
  } catch {
    return false;
  } finally {
    clearTimeout(limit);
  }
}

interface TimersValue {
  /** What is running or ringing, without the ones stopped on this screen. */
  timers: EmberTimer[];
  /** The server's clock in ms, ticking each second while there are timers; 0 before that. */
  now: number;
  cancel: (id: string) => Promise<void>;
  /** Look again a few times shortly (see SETTLE_AT_MS). */
  settle: () => void;
}

const NONE: ReadonlySet<string> = new Set();

const TimersContext = createContext<TimersValue>({ timers: [], now: 0, cancel: async () => {}, settle: () => {} });

/** One read of the timers for the whole frame (the bar's chip and the alarm share it). */
export function TimersProvider({ children }: { children: ReactNode }) {
  const value = useTimersSource();
  return <TimersContext.Provider value={value}>{children}</TimersContext.Provider>;
}

const useTimers = () => useContext(TimersContext);

/** True while a timer or alarm is counting down (the bar makes room for its chip). */
export function useTimersRunning(): boolean {
  const { timers, now } = useTimers();
  return now > 0 && timers.some((t) => Date.parse(t.endsAt) > now);
}

/** The timers, with a clock that ticks each second while there are any. */
function useTimersSource(): TimersValue {
  const mounted = useMounted();
  // How far this screen's clock is from the server's, so a tablet with a wrong
  // clock still rings on time.
  const [skew, setSkew] = useState(0);
  // The stamps of what Ember changed from a turn no screen was part of (a
  // Voice PE puck's), as of this screen's last read. Null before the first.
  const changedSeen = useRef<Record<string, number> | null>(null);
  // Timers stopped or cancelled on this screen that Hearth may not have heard
  // about yet. They are gone from this screen at once (2026-12-13): Stop used
  // to wait for the server's answer, so with Hearth restarting or out of reach
  // the alarm rang on under the finger for its whole three minutes.
  const [dismissed, setDismissed] = useState(NONE);
  const onData = useCallback((payload: TimersPayload) => {
    setSkew(Date.parse(payload.now) - Date.now());
    setScreenVolume(payload.volume);
    // One the server no longer has needs no remembering.
    setDismissed((was) => {
      if (was.size === 0) return was;
      const still = payload.timers.filter((t) => was.has(t.id)).map((t) => t.id);
      return still.length === was.size ? was : new Set(still);
    });
    const stamps = payload.changed ?? {};
    const before = changedSeen.current;
    // Remembered before the event goes out: the event makes this poll read again too.
    changedSeen.current = stamps;
    if (!before) return;
    const areas = Object.keys(stamps).filter((area) => stamps[area] > (before[area] ?? 0));
    if (areas.length > 0) window.dispatchEvent(new CustomEvent(EMBER_CHANGED_EVENT, { detail: { areas } }));
  }, []);
  const state = useUpstream<TimersPayload>(getTimers, { enabled: mounted, intervalMs: REFRESH_MS, onData });
  const timers = useMemo(
    () => (state.data?.timers ?? []).filter((t) => !dismissed.has(t.id)),
    [state.data, dismissed],
  );

  const [now, setNow] = useState(0);
  const any = timers.length > 0;
  useEffect(() => {
    if (!any) return;
    const first = setTimeout(() => setNow(Date.now()), 0);
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => {
      clearTimeout(first);
      clearInterval(id);
    };
  }, [any]);

  const { refetch } = state;
  const settle = useCallback(() => {
    for (const ms of SETTLE_AT_MS) setTimeout(() => void refetch(), ms);
  }, [refetch]);
  const cancel = useCallback(
    async (id: string) => {
      // Quiet here at once; Hearth is told, again and again if it has to be.
      setDismissed((was) => new Set(was).add(id));
      let told = await tellCancelled(id);
      let retried = false;
      for (const wait of CANCEL_RETRY_MS) {
        if (told) break;
        retried = true;
        await new Promise((resolve) => setTimeout(resolve, wait));
        told = await tellCancelled(id);
      }
      if (!told) {
        // Hearth never heard: show the timer as the server has it (ringing again, if it still is).
        setDismissed((was) => {
          const next = new Set(was);
          next.delete(id);
          return next;
        });
      }
      await refetch();
      // Heard late: for the bridge the ring only ends now, and the room's level comes back after it.
      if (told && retried) settle();
    },
    [refetch, settle],
  );

  const serverNow = now ? now + skew : 0;
  return useMemo(() => ({ timers, now: serverNow, cancel, settle }), [timers, serverNow, cancel, settle]);
}

/** "9:41", "1:02:05", or "0:00" once it has rung. */
function remaining(timer: EmberTimer, now: number): string {
  const s = Math.max(0, Math.ceil((Date.parse(timer.endsAt) - now) / 1000));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const pad = (n: number) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

function nameOf(timer: EmberTimer): string {
  if (timer.label) return timer.label.charAt(0).toUpperCase() + timer.label.slice(1);
  return timer.kind === "alarm" ? "Alarm" : "Timer";
}

/** The running timers as a chip in the bar; tap for the list and its Cancel buttons. */
export function TimerChips({ className = "" }: { className?: string }) {
  const timeZone = useTimeZone();
  const { timers, now, cancel } = useTimers();
  const [open, setOpen] = useState(false);
  const running = now ? timers.filter((t) => Date.parse(t.endsAt) > now) : [];
  if (running.length === 0) return null;
  const next = running[0];
  const Icon = next.kind === "alarm" ? AlarmClock : Timer;
  const alarmTime = (t: EmberTimer) =>
    dateFormat({ hour: "numeric", minute: "2-digit", timeZone }).format(new Date(t.endsAt));

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`${running.length === 1 ? nameOf(next) : `${running.length} timers`}. Show timers`}
        className={`dock flex h-12 shrink-0 items-center gap-2 rounded-full pl-3.5 pr-4 font-display text-lead tabular-nums text-fg active:scale-95 ${className}`}
      >
        <Icon className="size-5 text-spark" strokeWidth={2.4} aria-hidden />
        {next.kind === "alarm" ? alarmTime(next) : remaining(next, now)}
        {running.length > 1 && (
          <span className="font-body text-tiny font-semibold text-fg-soft">+{running.length - 1}</span>
        )}
      </button>

      {open && (
        <Sheet label="Timers" onClose={() => setOpen(false)} size="sm">
          <SheetHeader title="Timers" onClose={() => setOpen(false)} />
          <SheetBody>
            <ul className="flex flex-col gap-2">
              {running.map((t) => (
                <li key={t.id} className="flex items-center gap-3 rounded-2xl bg-fill px-4 py-3">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-small text-fg-soft">{nameOf(t)}</span>
                    <span className="block font-display text-big tabular-nums leading-tight text-fg">
                      {t.kind === "alarm" ? alarmTime(t) : remaining(t, now)}
                    </span>
                  </span>
                  <Button
                    onClick={() => {
                      void cancel(t.id);
                      if (running.length === 1) setOpen(false);
                    }}
                  >
                    Cancel
                  </Button>
                </li>
              ))}
            </ul>
          </SheetBody>
        </Sheet>
      )}
    </>
  );
}

/** Covers the screen and chimes while a timer is ringing, until someone taps Stop. */
export function TimerAlarm() {
  const mounted = useMounted();
  const { timers, now, cancel, settle } = useTimers();
  const ringing = now
    ? timers.filter((t) => {
        const over = now - Date.parse(t.endsAt);
        return over >= 0 && over < RING_FOR_MS;
      })
    : [];
  const isRinging = ringing.length > 0;

  // The chime: three soft notes, repeated. A browser may hold sound back until
  // the page is touched; the first touch then starts it.
  const ctxRef = useRef<AudioContext | null>(null);
  useEffect(() => {
    if (!isRinging) return;
    // An alarm is the one thing that lights a screen in its off hours.
    wakeScreen();
    // The bridge turns the room up for it ("Timers never quieter than"): the
    // page's other sounds stay at the room's level meanwhile.
    setTimerRinging(true);
    const ctx = (ctxRef.current ??= new AudioContext());
    const ring = () => {
      if (ctx.state === "running") chime(ctx);
      else void ctx.resume().catch(() => {});
    };
    ring();
    const id = setInterval(ring, 2200);
    const onTouch = () => void ctx.resume().catch(() => {});
    window.addEventListener("pointerdown", onTouch);
    return () => {
      clearInterval(id);
      window.removeEventListener("pointerdown", onTouch);
      setTimerRinging(false);
      // The room's level is on its way back down: learn it as soon as the bridge says so.
      settle();
    };
  }, [isRinging, settle]);

  if (!mounted || !isRinging) return null;
  const stopAll = () => ringing.forEach((t) => void cancel(t.id));

  return createPortal(
    // Above everything, the sleeping screen included: an alarm is the one
    // thing that should light a screen that has turned itself off.
    <div
      role="alertdialog"
      aria-label="Timer finished"
      className="fixed inset-0 z-[110] flex flex-col items-center justify-center gap-8 bg-[#0b1026] p-8 text-center text-white"
    >
      <BellRing className="size-20 animate-pop text-[#ffd166]" strokeWidth={1.8} aria-hidden />
      <div>
        <p className="font-display text-giant font-medium leading-none">
          {ringing.length === 1 ? nameOf(ringing[0]) : `${ringing.length} timers`}
        </p>
        <p className="mt-3 text-lead text-white/70">
          {ringing.length === 1 && ringing[0].kind === "alarm" ? "It's time." : "Time's up."}
        </p>
      </div>
      <button
        type="button"
        onClick={stopAll}
        className="flex min-h-20 items-center gap-3 rounded-full bg-white px-12 font-display text-big font-medium text-[#0b1026] active:scale-95"
      >
        <X className="size-7" strokeWidth={2.6} aria-hidden />
        Stop
      </button>
    </div>,
    document.body,
  );
}
