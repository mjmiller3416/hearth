"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { appConfig, IDLE_HOME_MS, NAV, NIGHT_END, NIGHT_START } from "@/lib/config";
import type { HouseholdMember } from "@/lib/household";
import { useHousehold } from "@/components/app/Household";
import { zonedFields } from "@/lib/calendar/dates";
import { getPref, isChosenWall, setPref, useChosenWall, useDeviceClass, usePref, type DeviceClass } from "@/lib/prefs";
import {
  clockLabel,
  isScreenOff,
  minutesOf,
  parseScreenSchedule,
  SCREEN_SLEEP_EVENT,
  SCREEN_WAKE_EVENT,
} from "@/lib/screenSchedule";
import { keepSpeakerAwake } from "@/lib/speakerKeeper";
import { idleHeld, idleHoldLeft, useIdleHold, useIdleReset } from "@/hooks/useIdleReset";
import { FACE_PRESENCE_EVENT } from "@/lib/ember/types";
import { useClock } from "@/hooks/useNow";
import { useTimeZone } from "@/components/common/TimeZone";

// Behaviors that belong to the screen rather than to any one view: the theme,
// going home when left alone, and going dark on a schedule. The first two
// render nothing; the third renders only the black it covers the screen with.

/** "HH:MM" → minutes since midnight. */
function minutes(hhmm: string): number {
  const [h, m] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

/** Is the household clock inside the evening window (which wraps midnight)? */
function isNight(now: Date, timeZone?: string): boolean {
  const f = zonedFields(now, timeZone);
  const at = f.h * 60 + f.mi;
  const start = minutes(NIGHT_START);
  const end = minutes(NIGHT_END);
  return start > end ? at >= start || at < end : at >= start && at < end;
}

/** Light or dark, from the Settings choice, the kind of screen and the hour. */
export function resolveTheme(
  choice: string | null,
  device: DeviceClass,
  timeZone?: string,
): "light" | "dark" {
  if (choice === "light" || choice === "dark") return choice;
  // Auto: a shared screen follows the household clock (a wall has no "system
  // dark mode" worth trusting); a phone or laptop follows its own setting.
  if (device === "wall") return isNight(new Date(), timeZone) ? "dark" : "light";
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/**
 * Keeps <html data-theme> right: on a Settings change, when the phone flips its
 * own dark mode, and at dusk and dawn on the wall. The root layout's inline
 * script sets the same attribute before first paint, so there is no flash.
 */
export function ThemeKeeper() {
  const choice = usePref("theme");
  const device = useDeviceClass();
  const timeZone = useTimeZone();

  useEffect(() => {
    const apply = () => {
      const theme = resolveTheme(choice, device, timeZone);
      document.documentElement.dataset.theme = theme;
      document
        .querySelector('meta[name="theme-color"]')
        ?.setAttribute("content", theme === "dark" ? "#0d1030" : "#2f7ff0");
    };
    apply();
    const interval = setInterval(apply, 60_000);
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    mq?.addEventListener?.("change", apply);
    return () => {
      clearInterval(interval);
      mq?.removeEventListener?.("change", apply);
    };
  }, [choice, device, timeZone]);

  return null;
}

/**
 * A shared screen left alone goes home: back to Today, nobody selected. So the
 * wall across the room is always the family's day, never whichever recipe or
 * month someone last opened. Phones and laptops are left exactly as they were.
 */
export function IdleHome() {
  const device = useDeviceClass();
  const router = useRouter();
  const pathname = usePathname();

  useIdleReset(
    () => {
      setPref("lens", null);
      if (pathname !== appConfig.defaultRoute) router.push(appConfig.defaultRoute);
    },
    { timeoutMs: IDLE_HOME_MS, enabled: device === "wall" },
  );

  return null;
}

/** How often an awake wall tells Hearth it wants the camera watching (Hearth keeps it 45 s). */
const FACE_WATCH_EVERY_MS = 20_000;
/**
 * A touch this recent means someone is using the wall: the camera doesn't switch it.
 * 20 s until 2026-12-14 (Mitchell: the page should swap quicker when someone steps away).
 */
const FACE_TOUCH_GUARD_MS = 10_000;
/** The longest a person the camera named keeps their page from the idle return to Today. */
const FACE_HOLD_MS = 30 * 60_000;
/** How often a word from the camera that had to wait (a touch, a recipe) is tried again. */
const FACE_RETRY_MS = 2_000;
/** A word from the camera older than this is dropped rather than acted on late. */
const FACE_PENDING_MAX_MS = 2 * 60_000;

/** True while a sheet or other modal (Sheet, the photo viewer, a fidget) is open on this screen. */
function sheetOpen(): boolean {
  return document.querySelector('[aria-modal="true"]') !== null;
}
/**
 * Over lunch a kid the camera names lands on Chores, not Today (household clock,
 * "HH:MM", from inclusive, until exclusive). Mitchell via Penelope, 2026-12-14:
 * "When Lincoln or Ollie step in front of the tablet between 12 p.m. and 1 p.m.,
 * the tablet should automatically switch to their chore page."
 */
export const KID_CHORES_FROM = "12:00";
export const KID_CHORES_UNTIL = "13:00";

/**
 * Where the wall goes when the camera names someone: a kid's own chores
 * (the Chores page under their lens shows only their list) between
 * KID_CHORES_FROM and KID_CHORES_UNTIL on the household clock, otherwise Today.
 */
export function faceLandingRoute(
  member: Pick<HouseholdMember, "role"> | undefined,
  now: Date,
  timeZone?: string,
): string {
  if (member?.role === "kid") {
    const f = zonedFields(now, timeZone);
    const at = f.h * 60 + f.mi;
    if (at >= minutes(KID_CHORES_FROM) && at < minutes(KID_CHORES_UNTIL)) {
      return NAV.find((n) => n.id === "chores")?.href ?? appConfig.defaultRoute;
    }
  }
  return appConfig.defaultRoute;
}

/**
 * The wall switches to whoever is standing in front of it (lib/ember/faces.ts,
 * ember_bridge/faces.py). While this screen is awake it asks Hearth every 20
 * seconds to keep the camera watching; the camera's answer arrives over the
 * relay stream as FACE_PRESENCE_EVENT. A person named: their page (the lens),
 * on Today, or on Chores for a kid over lunch (faceLandingRoute). Nobody, or several people: the family's view again, but only if
 * the camera was the one that chose the person. Someone touching the wall, or
 * something being read (a recipe, Penelope talking), is never switched away
 * from, but what the camera said is kept and acted on once the touch is 20
 * seconds old or the reading is over (then only the lens changes, not the
 * page someone was using): the camera only speaks when who is in
 * front changes, so a word dropped under a hand was never said again (the
 * first person taught stood there and nothing happened, 2026-12-13). A page
 * that opens asks Hearth who is in front now, for the same reason. Only the
 * screen told it is the wall (`useChosenWall`: the camera is the wall tablet's,
 * so a browser merely guessed to be a wall must not be switched by it, or keep
 * the camera on by asking, 2026-12-13);
 * Settings → Screens → Faces can turn it off per screen (`hearth.faceSwitch` = "off").
 */
export function FaceSwitch() {
  const theWall = useChosenWall();
  const switchPref = usePref("faceSwitch");
  const enabled = theWall && switchPref !== "off";
  const router = useRouter();
  const pathname = usePathname();
  const pathRef = useRef(pathname);
  useLayoutEffect(() => {
    pathRef.current = pathname;
  });
  // Who is a kid, and the household clock, for where a named person lands.
  const { byKey } = useHousehold();
  const timeZone = useTimeZone();
  const landingRef = useRef({ byKey, timeZone });
  useLayoutEffect(() => {
    landingRef.current = { byKey, timeZone };
  });
  // Who the camera put on screen, while it is still them.
  const [chosen, setChosen] = useState<string | null>(null);
  const chosenRef = useRef<string | null>(null);
  const lens = usePref("lens");
  const holding = enabled && chosen !== null && lens === chosen;
  // While the person the camera named is still in front, the wall doesn't go back to Today by itself.
  useIdleHold(holding, FACE_HOLD_MS);
  const holdingRef = useRef(false);
  useLayoutEffect(() => {
    holdingRef.current = holding;
  });

  // Ask for the camera while this screen is awake and visible.
  useEffect(() => {
    if (!enabled) return;
    let pausedUntil = 0;
    const ask = () => {
      if (document.visibilityState !== "visible") return;
      if (document.documentElement.dataset.screen === "off") return;
      if (Date.now() < pausedUntil) return;
      fetch("/api/ember/faces", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action: "watch" }),
      })
        .then((res) => {
          // No assistant here: don't keep asking.
          if (res.status === 404) pausedUntil = Date.now() + 10 * 60_000;
        })
        .catch(() => {});
    };
    ask();
    const timer = setInterval(ask, FACE_WATCH_EVERY_MS);
    document.addEventListener("visibilitychange", ask);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", ask);
    };
  }, [enabled]);

  // What the camera says.
  useEffect(() => {
    if (!enabled) return;
    let touchedAt = 0;
    // The camera's latest word, until it has been acted on (or is too old).
    // `waited`: it couldn't be acted on at once, so someone was using the wall.
    let pending: { member: string | null; several: boolean; heardAt: number; waited: boolean } | null = null;
    const touched = () => {
      touchedAt = Date.now();
    };
    /** Act on the pending word if nobody is using or reading the wall; true once done or dropped. */
    const apply = (): boolean => {
      if (!pending) return true;
      if (Date.now() - pending.heardAt > FACE_PENDING_MAX_MS) {
        pending = null;
        return true;
      }
      if (document.documentElement.dataset.screen === "off") {
        pending.waited = true;
        return false;
      }
      // Our own hold (the person still there) doesn't count as something being read.
      // An open sheet (a schedule being made, a form) is someone using the wall too:
      // leaning in to it hides the face from the camera, which used to read as
      // "walked off" and send the wall Home mid-edit (Mitchell, 2026-12-14, three
      // times in two minutes making a light schedule). The idle return still closes it.
      if (Date.now() - touchedAt < FACE_TOUCH_GUARD_MS || idleHeld(holdingRef.current ? 1 : 0) || sheetOpen()) {
        pending.waited = true;
        return false;
      }
      const { member, several, waited } = pending;
      pending = null;
      const current = getPref("lens");
      if (member) {
        if (current !== member) setPref("lens", member);
        chosenRef.current = member;
        setChosen(member);
        // A word that waited for someone using the wall changes whose view it is, not the page they're on.
        if (!waited) {
          const { byKey: find, timeZone: zone } = landingRef.current;
          const target = faceLandingRoute(find(member), new Date(), zone);
          if (pathRef.current !== target) router.push(target);
        }
      } else {
        // Back to the family only if the camera chose who was showing. When that person
        // walked off (nobody there, not a second face joining) and nobody was using the
        // wall, back to Today too, rather than waiting for the idle return.
        if (chosenRef.current !== null && current === chosenRef.current) {
          setPref("lens", null);
          if (!several && !waited && pathRef.current !== "/") router.push("/");
        }
        chosenRef.current = null;
        setChosen(null);
      }
      return true;
    };
    const seen = (e: Event) => {
      const { member, several } = (e as CustomEvent<{ member: string | null; several: boolean }>).detail ?? {};
      pending = { member: member ?? null, several: several === true, heardAt: Date.now(), waited: false };
      apply();
    };
    const retry = setInterval(apply, FACE_RETRY_MS);
    // Someone may already be standing there when this page opens.
    let cancelled = false;
    fetch("/api/ember/faces")
      .then((res) => (res.ok ? res.json() : null))
      .then((status: { presence?: { member: string | null; at: string } | null } | null) => {
        const p = status?.presence;
        if (cancelled || pending || !p?.member) return;
        const heardAt = Date.parse(p.at);
        if (!Number.isFinite(heardAt) || Date.now() - heardAt > FACE_PENDING_MAX_MS) return;
        pending = { member: p.member, several: false, heardAt, waited: false };
        apply();
      })
      .catch(() => {});
    const events: (keyof WindowEventMap)[] = ["pointerdown", "keydown"];
    events.forEach((ev) => window.addEventListener(ev, touched, { passive: true }));
    window.addEventListener(FACE_PRESENCE_EVENT, seen);
    return () => {
      cancelled = true;
      clearInterval(retry);
      events.forEach((ev) => window.removeEventListener(ev, touched));
      window.removeEventListener(FACE_PRESENCE_EVENT, seen);
    };
  }, [enabled, router]);

  return null;
}

/**
 * A shared screen keeps its Bluetooth speaker awake (lib/speakerKeeper): the
 * speaker switches itself off after 15 quiet minutes and only its own button
 * brings it back. On unless Settings turned it off for this screen. Phones and
 * laptops never do it, and neither does a screen only guessed to be a wall
 * (2026-12-13): the speaker is the wall tablet's.
 */
export function SpeakerKeeper() {
  const theWall = useChosenWall();
  const choice = usePref("speakerAwake");
  const on = theWall && choice !== "off";

  useEffect(() => {
    keepSpeakerAwake(on);
    return () => keepSpeakerAwake(false);
  }, [on]);

  return null;
}

/** The wall's page-load guard (public/wall-sw.js). */
const WALL_SW = "/wall-sw.js";

/**
 * On the wall only: install the page-load guard (public/wall-sw.js), so a
 * page load that lands while Hearth is restarting for an update, or while the
 * Wi-Fi is down, shows a quiet "back in a moment" page that keeps trying
 * instead of the hosting service's error page. Nothing on the wall ever left
 * that page by itself: on 2026-12-14 it stayed there 27 minutes and the puck
 * answered out of its own speaker meanwhile. Any other screen takes the guard
 * away if it ever had it (a tablet that stopped being the wall).
 */
export function WallReloadGuard() {
  const theWall = useChosenWall();

  useEffect(() => {
    const workers = typeof navigator === "undefined" ? undefined : navigator.serviceWorker;
    if (!workers) return; // not a secure page, or a browser without them
    // The stored setting, not `theWall`: during hydration the hook still gives
    // the server's answer (not the wall), and acting on that took the guard
    // away on every page load, just as the wall installed it again.
    if (isChosenWall()) {
      workers.register(WALL_SW, { scope: "/" }).catch(() => {
        // Not installed: the wall simply goes on without the guard.
      });
      return;
    }
    void workers
      .getRegistrations()
      .then((all) =>
        Promise.all(
          all
            .filter((r) => (r.active ?? r.waiting ?? r.installing)?.scriptURL.endsWith(WALL_SW))
            .map((r) => r.unregister()),
        ),
      )
      .catch(() => {});
  }, [theWall]);

  return null;
}

/** A woken screen goes dark again after this long with nobody touching it. */
const SCREEN_WAKE_MS = 2 * 60_000;

/** The kiosk browser's own screen switch, when the wall runs Fully Kiosk with its JavaScript interface on. */
type FullyKiosk = { turnScreenOn?: () => void };

/**
 * The screen's off hours (Settings → This screen → Screen off). Inside them the
 * page is covered in black, everything moving underneath is paused and the
 * display is no longer kept awake, so its own sleep timer can switch the panel
 * off. A touch wakes it for a couple of minutes (so does a timer going off, or
 * Ember answering to its name); at the "back on" time it wakes for the day.
 *
 * It never goes dark under a hand: whether the off hours begin by the clock or
 * because someone has just switched the schedule on, the black waits until the
 * screen has been left alone for as long as a waking touch buys. And the black
 * says how to get back for a few seconds, each time it appears and each time
 * the display is switched on while still in its off hours: a lit black screen
 * with nothing on it looks broken.
 *
 * A web page cannot cut a display's power itself, and this deliberately does
 * not ask a kiosk browser to (Fully Kiosk offers `fully.turnScreenOff()`, and
 * this called it until 2026-12-08): a panel that is switched off cannot feel
 * the touch that is meant to wake it, and on the wall that left a black screen
 * nobody could get back. Black plus a released wake lock is as off as a page
 * makes a screen; the kiosk's own sleep settings can take it further. Waking
 * still asks the kiosk to turn the panel on, in case something did turn it off.
 */
export function ScreenSleep() {
  const schedule = parseScreenSchedule(usePref("screenOff"));
  const timeZone = useTimeZone();
  const clock = useClock();
  // The off window the screen was last woken in, so a touch tonight doesn't
  // leave it awake tomorrow night.
  const [wokenIn, setWokenIn] = useState<string | null>(null);

  let windowId: string | null = null;
  if (schedule && clock) {
    const f = zonedFields(clock, timeZone);
    const at = f.h * 60 + f.mi;
    if (isScreenOff(schedule, at)) {
      // Name the window by the day it started on: after midnight that was yesterday.
      const startedYesterday = minutesOf(schedule.off) > minutesOf(schedule.on) && at < minutesOf(schedule.on);
      const start = new Date(f.y, f.m - 1, f.d - (startedYesterday ? 1 : 0));
      windowId = `${start.getFullYear()}-${start.getMonth() + 1}-${start.getDate()}`;
    }
  }
  const off = windowId !== null;

  // When this screen was last used while lit (see above: off hours wait for it
  // to be left alone). The clock ticks once a minute, so the black arrives two
  // to three quiet minutes after the last touch.
  const [usedAt, setUsedAt] = useState(0);
  const sinceUsed = clock !== null ? clock.getTime() - usedAt : Number.POSITIVE_INFINITY;
  const inUse = sinceUsed < SCREEN_WAKE_MS;
  // Something on it is being read or heard rather than touched (a recipe,
  // Penelope answering): the black waits for that too, by the rule every idle
  // reset waits by, so no longer than the hold's own limit after the last use
  // (2026-12-13). Going dark again after a wake always waited for it; the first
  // black of the night went by touches alone and came up over an answer.
  const held = idleHoldLeft(sinceUsed) > 0;
  const asleep = off && wokenIn !== windowId && !inUse && !held;
  const asleepNow = useRef(false);
  useLayoutEffect(() => {
    asleepNow.current = asleep;
  });
  useEffect(() => {
    const used = () => {
      // A touch on the black is the wake itself, handled by the cover below.
      if (!asleepNow.current) setUsedAt(Date.now());
    };
    const events: (keyof WindowEventMap)[] = ["pointerdown", "keydown"];
    events.forEach((e) => window.addEventListener(e, used, { passive: true }));
    return () => events.forEach((e) => window.removeEventListener(e, used));
  }, []);

  // The hint on the black is shown again whenever the display comes back on
  // while still asleep (someone pressed the tablet's power button).
  const [hintShown, setHintShown] = useState(0);
  useEffect(() => {
    if (!asleep) return;
    const seen = () => {
      if (document.visibilityState === "visible") setHintShown((n) => n + 1);
    };
    document.addEventListener("visibilitychange", seen);
    return () => document.removeEventListener("visibilitychange", seen);
  }, [asleep]);

  useIdleReset(() => setWokenIn(null), { timeoutMs: SCREEN_WAKE_MS, enabled: off && !asleep });

  // A ringing timer or Ember answering to its name wakes it too (wakeScreen()).
  // Heard whether or not the black is up (2026-12-13): a wake that came just
  // before it (her name a minute before the off hours, or while a touch was
  // still keeping the screen lit) used to be lost, and the black then came up
  // over what had asked for the screen. Before the black, it counts as the
  // screen being used, as a touch does.
  useEffect(() => {
    const wake = () => {
      if (asleep) setWokenIn(windowId);
      else setUsedAt(Date.now());
    };
    window.addEventListener(SCREEN_WAKE_EVENT, wake);
    return () => window.removeEventListener(SCREEN_WAKE_EVENT, wake);
  }, [asleep, windowId]);

  // Act only when the screen actually changes state (not on every page load).
  const wasAsleep = useRef(false);
  useEffect(() => {
    if (asleep === wasAsleep.current) return;
    wasAsleep.current = asleep;
    const root = document.documentElement;
    const fully = (window as Window & { fully?: FullyKiosk }).fully;
    if (asleep) {
      root.dataset.screen = "off";
    } else {
      delete root.dataset.screen;
      fully?.turnScreenOn?.();
    }
    window.dispatchEvent(new CustomEvent<boolean>(SCREEN_SLEEP_EVENT, { detail: asleep }));
  }, [asleep]);
  // Leaving the app while dark (signing the device out) must not leave it so.
  useEffect(
    () => () => {
      if (!wasAsleep.current) return;
      delete document.documentElement.dataset.screen;
      window.dispatchEvent(new CustomEvent<boolean>(SCREEN_SLEEP_EVENT, { detail: false }));
    },
    [],
  );

  if (!asleep) return null;
  const wake = () => setWokenIn(windowId);
  return (
    // Woken on the click, not the touch-down: the black stays under the finger
    // until it lifts, so the waking tap can't land on a control beneath it.
    <button
      type="button"
      onClick={wake}
      // A long press or a swipe never becomes a click. The finger lifting wakes
      // it too, a beat later for the same reason as above.
      onPointerUp={() => setTimeout(wake, 150)}
      onContextMenu={(e) => e.preventDefault()}
      aria-label="The screen is off. Touch to wake it."
      className="fixed inset-0 z-[100] flex cursor-none items-end justify-center bg-black pb-[18vh]"
    >
      <span key={hintShown} className="screen-hint font-display text-lead text-white/70">
        Screen off{schedule ? ` until ${clockLabel(schedule.on)}` : ""}. Touch anywhere to wake it.
      </span>
    </button>
  );
}
