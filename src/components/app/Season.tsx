"use client";

import { createContext, useContext, useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { useTimeZone } from "@/components/common/TimeZone";
import { useNow } from "@/hooks/useNow";
import { zonedNow } from "@/lib/calendar/dates";
import { EMBER_CHANGED_EVENT } from "@/lib/ember/types";
import { christmasLine, isChristmasDay, type SeasonState } from "@/lib/season/christmas";
import {
  ChristmasDayMount,
  DayFrame,
  DayTreat,
  Fireworks,
  LastSeconds,
  SantaPeek,
  SleighDrops,
  ToyTrain,
  useDayPreview,
  useStruggling,
  wrapAgain,
} from "./ChristmasDay";

// The Christmas theme (2026-12-19, Mitchell: "super fun and festive ... so that
// I can disable it after Christmas"). Household-wide: the server decides from
// settings.json and the date (lib/season/christmas) and hands the answer to the
// layout; Settings → Setup → Christmas turns it on or off for every screen.
//
// What it does: `data-season="christmas"` on a wrapper around the app, which
// globals.css uses to recolor the scenes, cap the colored tiles with snow and
// tint the bar; and `ChristmasDecor` over the page: falling snow, a string of
// twinkling lights along the top and Santa's sleigh crossing the sky now and
// then. Plus `ChristmasCountdown` under the clock on Home. Decoration only:
// nothing is interactive, and everything moves with transform/opacity alone
// (the wall's GPU, see "the wall has no frosted glass" in globals.css). The
// screen's off hours pause it like every other animation.
//
// December 25 is bigger (2026-12-24, Mitchell: "even more spectacular and over
// the top for christmas day ... switches at midnight"): `data-xmas-day` joins
// the wrapper and ./ChristmasDay.tsx adds the present, the train and the rest.
// Each screen turns by its own household clock, so midnight needs no network.

const SeasonContext = createContext<SeasonState>({ christmas: false, chosen: false });
const DayContext = createContext(false);
const SetSeasonContext = createContext<(next: SeasonState) => void>(() => {});

/** Is the Christmas theme on (and was it someone's choice)? */
export function useSeason(): SeasonState {
  return useContext(SeasonContext);
}

/** Is it Christmas Day with the theme on? False until the clock is known. */
export function useChristmasDay(): boolean {
  return useContext(DayContext);
}

/** Put a season the server just answered with on this screen at once (Settings, after a change). */
export function useSetSeason(): (next: SeasonState) => void {
  return useContext(SetSeasonContext);
}

/** How often an open screen reads the theme again by itself, so it ends (and starts) on its date. */
const RECHECK_MS = 60 * 60_000;

/**
 * The household's wall clock, refreshed ON each minute (null until mounted).
 * Unlike `useNow`, every tick is aimed afresh at the next minute, and coming
 * back to the page reads the time at once: a phone that slept through midnight,
 * or a screen whose timers were held up, still turns to Christmas Day on time.
 */
function useSeasonClock(timeZone?: string): Date | null {
  const [now, setNow] = useState<Date | null>(null);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = () => {
      clearTimeout(timer);
      setNow(zonedNow(timeZone));
      // A hair past the minute, so a timer that fires early doesn't read the old one.
      timer = setTimeout(tick, 60_020 - (Date.now() % 60_000));
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") tick();
    };
    timer = setTimeout(tick, 0);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [timeZone]);
  return now;
}

/**
 * Holds the household's season and puts `data-season` around the app. Starts
 * from the server's answer and reads `/api/settings/season` again when another
 * screen changes it (the timers poll's `changed` stamp "season"), when the page
 * becomes visible, and every hour. A change made on this screen arrives through
 * `useSetSeason`.
 */
export function SeasonProvider({ initial, children }: { initial: SeasonState; children: ReactNode }) {
  const [season, setSeason] = useState<SeasonState>(initial);
  const now = useSeasonClock(useTimeZone());
  const preview = useDayPreview();
  const day = season.christmas && now !== null && (preview || isChristmasDay(now));
  const struggling = useStruggling(day);

  useEffect(() => {
    let cancelled = false;
    const read = () => {
      fetch("/api/settings/season", { cache: "no-store" })
        .then((res) => (res.ok ? (res.json() as Promise<SeasonState>) : null))
        .then((next) => {
          if (cancelled || !next || typeof next.christmas !== "boolean") return;
          setSeason((was) => (was.christmas === next.christmas && was.chosen === next.chosen ? was : next));
        })
        .catch(() => {});
    };
    const onChanged = (e: Event) => {
      const areas = (e as CustomEvent<{ areas?: string[] }>).detail?.areas ?? [];
      if (areas.includes("season")) read();
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") read();
    };
    const timer = setInterval(read, RECHECK_MS);
    window.addEventListener(EMBER_CHANGED_EVENT, onChanged);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      clearInterval(timer);
      window.removeEventListener(EMBER_CHANGED_EVENT, onChanged);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  return (
    <SetSeasonContext.Provider value={setSeason}>
      <SeasonContext.Provider value={season}>
        <DayContext.Provider value={day}>
          <div
            className="contents"
            data-season={season.christmas ? "christmas" : undefined}
            data-xmas-day={day ? (struggling ? "light" : "full") : undefined}
          >
            {children}
            {season.christmas && <ChristmasDecor day={day} />}
            {season.christmas && !day && now && <LastSeconds now={now} />}
            {day && now && <ChristmasDayMount now={now} preview={preview} />}
          </div>
        </DayContext.Provider>
      </SeasonContext.Provider>
    </SetSeasonContext.Provider>
  );
}

// ── The decorations ─────────────────────────────────────────────────────────

/** The bulbs' colors, in turn along the string. */
const BULBS = ["#ff3b4f", "#ffd23f", "#2fd27a", "#3fa9ff", "#ff7ad9"];
const BULB_COUNT = 18;

// A fixed scatter of snowflakes: left %, size rem, fall seconds, start offset
// (0..1 of the fall), sway rem, and whether it's a crystal (drawn) or a soft dot.
const FLAKES: [number, number, number, number, number, boolean][] = [
  [3, 0.65, 14, 0.1, 1.2, false],
  [8, 1.1, 19, 0.55, 2, true],
  [12, 0.51, 11, 0.8, 0.8, false],
  [17, 0.87, 16, 0.3, 1.6, false],
  [22, 0.9, 21, 0.9, 1.4, true],
  [26, 0.58, 12, 0.45, 1, false],
  [31, 0.8, 15, 0.05, 1.8, false],
  [35, 0.43, 10, 0.65, 0.6, false],
  [40, 1.3, 23, 0.25, 2.2, true],
  [44, 0.72, 13, 0.85, 1.2, false],
  [49, 0.55, 12, 0.35, 0.9, false],
  [53, 0.94, 17, 0.6, 1.5, false],
  [58, 0.95, 20, 0.15, 1.7, true],
  [62, 0.61, 11, 0.5, 1.1, false],
  [67, 0.84, 15, 0.95, 1.4, false],
  [71, 0.46, 10, 0.2, 0.7, false],
  [76, 1.15, 22, 0.7, 2, true],
  [80, 0.7, 13, 0.4, 1.3, false],
  [85, 0.52, 12, 0.75, 0.8, false],
  [89, 0.9, 16, 0.0, 1.6, false],
  [93, 0.85, 19, 0.5, 1.5, true],
  [97, 0.58, 12, 0.3, 1, false],
  [6, 0.43, 10, 0.4, 0.7, false],
  [29, 0.48, 11, 0.15, 0.8, false],
  [47, 0.43, 10, 0.95, 0.6, false],
  [65, 0.49, 11, 0.7, 0.9, false],
  [83, 0.45, 10, 0.1, 0.7, false],
  [55, 0.64, 14, 0.42, 1.2, false],
];

/** A six-armed snow crystal, white, in a 24×24 box. */
function Crystal() {
  return (
    <svg viewBox="0 0 24 24" className="size-full" fill="none" stroke="#ffffff" strokeWidth="1.6" strokeLinecap="round">
      {[0, 60, 120].map((deg) => (
        <g key={deg} transform={`rotate(${deg} 12 12)`}>
          <path d="M12 2v20" />
          <path d="M9.5 4.5 12 7l2.5-2.5M9.5 19.5 12 17l2.5 2.5" />
        </g>
      ))}
    </svg>
  );
}

/** The string of lights along the top: a scalloped wire and a bulb at each dip, twinkling in turn. */
function Garland() {
  // The wire in a 1000×40 box stretched to the width; each scallop's dip is at y 20.
  const step = 1000 / BULB_COUNT;
  let d = `M0 4`;
  for (let i = 0; i < BULB_COUNT; i++) d += ` Q${(i + 0.5) * step} 36 ${(i + 1) * step} 4`;
  return (
    <div className="xmas-garland">
      <svg viewBox="0 0 1000 40" preserveAspectRatio="none" className="absolute inset-0 size-full">
        <path d={d} stroke="#16351f" strokeWidth="2.5" fill="none" vectorEffect="non-scaling-stroke" />
      </svg>
      {Array.from({ length: BULB_COUNT }, (_, i) => (
        <span
          key={i}
          className="xmas-bulb"
          style={
            {
              left: `${((i + 0.5) / BULB_COUNT) * 100}%`,
              "--bulb": BULBS[i % BULBS.length],
              animationDelay: `${(i % 6) * 0.45 + (i % 2) * 0.2}s`,
            } as CSSProperties
          }
        />
      ))}
    </div>
  );
}

/** One reindeer mid-leap, facing right, at `x` in the team's 300×56 box. `nose` gives it Rudolph's. */
function Reindeer({ x, nose = false }: { x: number; nose?: boolean }) {
  return (
    <g transform={`translate(${x} 6)`}>
      {/* legs: front reaching forward, back pushing off */}
      <g stroke="#6b3f1d" strokeWidth="2.6" strokeLinecap="round" fill="none">
        <path d="M34 26l9 6M31 27l6 9M14 26l-9 5M17 27l-6 9" />
        {/* antlers */}
        <path d="M44 7l-3-7M42.5 3.5l-4-1M47 7l1-7M47.6 2.5l3.5-2" stroke="#7a4a22" strokeWidth="1.8" />
      </g>
      {/* body, neck, head */}
      <ellipse cx="24" cy="22" rx="14" ry="6.5" fill="#a8672f" />
      <path d="M33 19l9-10 5 3-8 10z" fill="#a8672f" />
      <ellipse cx="47" cy="10" rx="5.5" ry="3.6" fill="#b87436" />
      <ellipse cx="22" cy="24.5" rx="9" ry="3" fill="#e8c9a0" opacity="0.7" />
      <path d="M10 19l-5-3 2 5z" fill="#e8c9a0" />
      <circle cx="47" cy="8.6" r="0.9" fill="#2a1608" />
      {nose ? (
        <>
          <circle cx="53" cy="10.5" r="4.2" fill="#ff3b4f" opacity="0.35" />
          <circle cx="53" cy="10.5" r="2.2" fill="#ff2a3d" />
        </>
      ) : (
        <circle cx="52.4" cy="10.5" r="1.3" fill="#2a1608" />
      )}
      {/* harness with a bell */}
      <path d="M33 18q2 6-1 10" stroke="#d4202f" strokeWidth="2.2" fill="none" />
      <circle cx="33.6" cy="25" r="1.6" fill="#ffd23f" />
    </g>
  );
}

/**
 * Santa's sleigh and four reindeer (Rudolph in front), facing right. Drawn
 * rather than emoji: the reindeer emoji faces left on some systems and right
 * on others, and the team flew backwards on one of them.
 */
function SleighTeam() {
  return (
    <svg viewBox="0 0 300 56" className="xmas-sleigh-team" role="presentation">
      {/* reins from the sleigh to the lead */}
      <path d="M62 30Q120 40 160 30T290 18" stroke="#d4202f" strokeWidth="1.4" fill="none" />
      {/* the sack of toys */}
      <path d="M8 22q-2-12 9-14 8 0 9 6 2 6-2 10z" fill="#8a5a2b" />
      <rect x="11" y="9" width="6" height="5" rx="1" fill="#3fa9ff" />
      <rect x="17" y="6" width="5" height="6" rx="1" fill="#2fd27a" />
      {/* Santa */}
      <circle cx="38" cy="18" r="8" fill="#d4202f" />
      <circle cx="40" cy="8" r="5.2" fill="#ffd9b8" />
      <path d="M35 9q5 9 10 0q-1 7-5 7t-5-7z" fill="#ffffff" />
      <path d="M34.5 6q5-9 11 0z" fill="#d4202f" />
      <path d="M45 4q4-1 5 3" stroke="#d4202f" strokeWidth="2.4" strokeLinecap="round" fill="none" />
      <circle cx="50.5" cy="7.5" r="2" fill="#ffffff" />
      <rect x="34" y="5.4" width="12" height="2.2" rx="1.1" fill="#ffffff" />
      {/* the sleigh */}
      <path d="M4 20h50q8 0 10-10h4q0 22-20 22H12q-8 0-8-12z" fill="#c8203f" />
      <path d="M4 20h50q8 0 10-10" stroke="#ffd23f" strokeWidth="2" fill="none" />
      <path d="M2 40h52q10 0 12-6M14 32v8M46 32v8" stroke="#ffd23f" strokeWidth="2.4" strokeLinecap="round" fill="none" />
      <Reindeer x={92} />
      <Reindeer x={140} />
      <Reindeer x={188} />
      <Reindeer x={236} nose />
    </svg>
  );
}

/** Snow, the lights and Santa (and on the day, everything else): over the page, under sheets and Penelope, never touchable. */
export function ChristmasDecor({ day }: { day: boolean }) {
  return (
    <div className="xmas-decor" aria-hidden>
      {FLAKES.map(([left, size, secs, offset, sway, crystal], i) => (
        <span
          key={i}
          className="xmas-flake"
          style={
            {
              left: `${left}%`,
              width: `${size}rem`,
              height: `${size}rem`,
              animationDuration: `${secs}s`,
              animationDelay: `${-offset * secs}s`,
              "--sway": `${sway}rem`,
            } as CSSProperties
          }
        >
          <span
            className={crystal ? "xmas-flake-sway xmas-crystal" : "xmas-flake-sway xmas-dot"}
            style={{ animationDuration: `${3 + (i % 4)}s` }}
          >
            {day && crystal ? <DayTreat index={i} /> : crystal && <Crystal />}
          </span>
        </span>
      ))}
      <div className="xmas-sleigh">
        <div className="xmas-sleigh-bob">
          <SleighTeam />
          {day && <SleighDrops />}
        </div>
      </div>
      {day && (
        <>
          <Fireworks />
          <ToyTrain />
          <SantaPeek />
          <DayFrame />
        </>
      )}
      <Garland />
    </div>
  );
}

/**
 * The countdown under the clock on Home ("6 sleeps till Christmas"), while the
 * theme is on. On Christmas Day it is a button that wraps the present up again.
 */
export function ChristmasCountdown({ className = "" }: { className?: string }) {
  const { christmas } = useSeason();
  const now = useNow(useTimeZone());
  const day = useChristmasDay();
  if (!christmas || !now) return null;
  if (day) {
    return (
      <button type="button" onClick={wrapAgain} className={`xmas-countdown xmas-countdown-day ${className}`}>
        <span aria-hidden>🎁</span>
        <span>Unwrap it again!</span>
      </button>
    );
  }
  const line = christmasLine(now);
  if (!line) return null;
  return (
    <p className={`xmas-countdown ${className}`}>
      <span aria-hidden>🎄</span>
      <span>{line}</span>
    </p>
  );
}
