"use client";

import { useEffect, useRef, useState, useSyncExternalStore, type CSSProperties } from "react";
import { useTextOn } from "@/components/common/ColorProvider";
import { useTimeZone } from "@/components/common/TimeZone";
import { ON_LIGHT } from "@/components/ui/Avatar";
import { useClock } from "@/hooks/useNow";
import { zonedNow } from "@/lib/calendar/dates";
import { colorVar } from "@/lib/calendar/palette";
import { dateFormat } from "@/lib/intl";
import { setPref, usePref } from "@/lib/prefs";
import { lastSeconds, PRESENT_MORNING_HOUR, presentId } from "@/lib/season/christmas";
import { playJingle } from "@/lib/season/jingle";
import { useHousehold } from "./Household";

// Christmas Day itself (2026-12-24, Mitchell: "something even more spectacular
// and over the top for christmas day. Make it fun!"). SeasonProvider mounts all
// of this from midnight to midnight on December 25:
//
//   the last ten seconds of Christmas Eve, counted down on any lit screen
//   the present    the whole screen is gift-wrapped until someone taps it; the
//                  paper tears open on a finale with everyone's name in it. A
//                  fresh one at 5 AM, and "Unwrap it again!" on Home.
//   all day        fireworks, presents dropping from the sleigh, a toy train with
//                  a wagon for each person, Santa peeking in, treats among the
//                  snow, a candy-cane frame, and stars wherever a finger lands.
//
// Rules, as for the rest of the theme: only transform and opacity move, one
// layer per moving thing (a firework is ONE picture that grows and fades), and
// nothing but the present takes a touch. The present sits under sheets,
// Penelope, a ringing timer and the screen's black. A screen that can't keep
// up sheds the extras (`useStruggling`).
//
// To see it early: open any page with `?christmas-day` (that screen only, until
// it is reloaded without it).

// ── Seeing it early ─────────────────────────────────────────────────────────

let previewing: boolean | null = null;
/** Read once per page load, so moving between pages keeps the preview. */
function readPreview(): boolean {
  previewing ??= new URLSearchParams(window.location.search).has("christmas-day");
  return previewing;
}
const never = () => () => {};

/** Was this page opened with `?christmas-day`? */
export function useDayPreview(): boolean {
  return useSyncExternalStore(never, readPreview, () => false);
}

// ── Keeping the wall smooth ─────────────────────────────────────────────────

/** Below this many frames a second the extras go. The wall runs the everyday theme at about 50. */
const TOO_SLOW_FPS = 28;
const LOOK_MS = 3_000;
const LOOK_EVERY_MS = 60_000;

/** Counts frames now and then while the day is on; true for good once this screen has been too slow. */
export function useStruggling(day: boolean): boolean {
  const [struggling, setStruggling] = useState(false);
  useEffect(() => {
    if (!day || struggling) return;
    let frame = 0;
    const look = () => {
      let frames = 0;
      let first = 0;
      let last = 0;
      const tick = (t: number) => {
        // Hidden, dark, or just back from either: not a fair look.
        if (document.visibilityState !== "visible" || document.documentElement.dataset.screen === "off") return;
        if (last && t - last > 1_000) return;
        first ||= t;
        last = t;
        frames++;
        if (t - first < LOOK_MS) frame = requestAnimationFrame(tick);
        else if ((frames / (t - first)) * 1000 < TOO_SLOW_FPS) setStruggling(true);
      };
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(tick);
    };
    const soon = setTimeout(look, 8_000);
    const timer = setInterval(look, LOOK_EVERY_MS);
    return () => {
      clearTimeout(soon);
      clearInterval(timer);
      cancelAnimationFrame(frame);
    };
  }, [day, struggling]);
  return struggling;
}

// ── The last ten seconds ────────────────────────────────────────────────────

/** 10, 9, 8 … over a lit screen as Christmas Eve ends. `now` is the minute clock; the seconds are its own. */
export function LastSeconds({ now }: { now: Date }) {
  const lastMinute = now.getMonth() === 11 && now.getDate() === 24 && now.getHours() === 23 && now.getMinutes() === 59;
  return lastMinute ? <Countdown /> : null;
}

function Countdown() {
  const timeZone = useTimeZone();
  const [left, setLeft] = useState<number | null>(null);
  useEffect(() => {
    const timer = setInterval(() => setLeft(lastSeconds(zonedNow(timeZone))), 200);
    return () => clearInterval(timer);
  }, [timeZone]);
  if (left === null) return null;
  return (
    <div className="xmas-last" aria-hidden>
      <span key={left} className="xmas-last-number">
        {left}
      </span>
    </div>
  );
}

// ── The present ─────────────────────────────────────────────────────────────

const WRAP_EVENT = "hearth:christmas-wrap";
/** "Unwrap it again!" on Home. */
export function wrapAgain(): void {
  window.dispatchEvent(new Event(WRAP_EVENT));
}

/** How long the finale runs, and how soon a tap may end it (so the unwrapping tap's twin doesn't). */
const FINALE_MS = 13_000;
const FINALE_MIN_MS = 1_500;

/** The present, its finale, and the stars under every tap. */
export function ChristmasDayMount({ now, preview }: { now: Date; preview: boolean }) {
  const opened = usePref("christmasPresent");
  const present = presentId(now);
  // A preview never uses up the real present: it remembers for this page only.
  const [previewOpened, setPreviewOpened] = useState(false);
  const [again, setAgain] = useState(false);
  const [finale, setFinale] = useState(false);

  useEffect(() => {
    const wrap = () => {
      setFinale(false);
      setAgain(true);
    };
    window.addEventListener(WRAP_EVENT, wrap);
    return () => window.removeEventListener(WRAP_EVENT, wrap);
  }, []);

  useEffect(() => {
    if (!finale) return;
    const timer = setTimeout(() => setFinale(false), FINALE_MS);
    return () => clearTimeout(timer);
  }, [finale]);

  const wrapped = !finale && (again || (preview ? !previewOpened : opened !== present));
  const open = () => {
    if (preview) setPreviewOpened(true);
    else setPref("christmasPresent", present);
    setAgain(false);
    setFinale(true);
    // Only ever from a tap, and never in the small hours: people are asleep.
    const hour = now.getHours();
    if (hour >= PRESENT_MORNING_HOUR && hour < 22) playJingle();
  };

  return (
    <>
      <TapStars />
      {wrapped && <Present onOpen={open} />}
      {finale && <Finale onClose={() => setFinale(false)} />}
    </>
  );
}

/** One side of the wrapping paper, with its half of the ribbon. */
function Paper({ side }: { side: "left" | "right" }) {
  return (
    <span className={`xmas-paper xmas-paper-${side}`}>
      <span className="xmas-ribbon-across" />
      <span className="xmas-ribbon-down" />
    </span>
  );
}

/** The gold bow, in a 240×160 box. */
function Bow() {
  return (
    <svg viewBox="0 0 240 160" className="xmas-bow" role="presentation">
      <path d="M112 84 70 156l24-6 12 10 22-70zM128 84l42 72-24-6-12 10-22-70z" fill="#d99a12" />
      <path d="M118 76C92 8 22-6 12 34c-8 34 54 58 106 46z" fill="#ffc935" />
      <path d="M122 76C148 8 218-6 228 34c8 34-54 58-106 46z" fill="#ffc935" />
      <path d="M112 74C92 36 48 18 38 38c-6 16 32 36 74 36zM128 74c20-38 64-56 74-36 6 16-32 36-74 36z" fill="#d99a12" />
      <rect x="100" y="56" width="40" height="38" rx="12" fill="#ffdd6b" stroke="#d99a12" strokeWidth="3" />
    </svg>
  );
}

/** The whole screen, gift-wrapped. The tag keeps the time, so a wrapped wall is still a clock. */
function Present({ onOpen }: { onOpen: () => void }) {
  const timeZone = useTimeZone();
  const clock = useClock();
  const time = clock ? dateFormat({ hour: "numeric", minute: "2-digit", timeZone }).format(clock) : "";
  return (
    <button type="button" onClick={onOpen} aria-label="Unwrap the present" className="xmas-present">
      <Paper side="left" />
      <Paper side="right" />
      <span className="xmas-present-middle">
        <Bow />
        <span className="xmas-tag">
          <span className="block text-body text-[#8a5a2b]">To: the whole family</span>
          <span className="block font-display text-huge font-semibold leading-tight text-[#c21f3a]">Tap to unwrap!</span>
          <span className="block text-body text-[#8a5a2b]">Love, Santa{time && ` · ${time}`}</span>
        </span>
      </span>
    </button>
  );
}

/** A person's color with the ink that reads on it. */
function usePaint(): (color: string) => CSSProperties {
  const textOn = useTextOn();
  return (color) => ({
    backgroundColor: `var(${colorVar(color)})`,
    color: textOn(color) === "dark" ? ON_LIGHT : "#ffffff",
  });
}

const CANDY = ["#ff3b4f", "#ffd23f", "#2fd27a", "#3fa9ff", "#ff7ad9", "#ffffff"];

// Fixed scatters, so a render is the same every time: left %, delay s, fall s, turn.
const CONFETTI = Array.from({ length: 44 }, (_, i) => ({
  left: (i * 37) % 100,
  delay: ((i * 13) % 40) / 10,
  secs: 3 + ((i * 7) % 20) / 10,
  color: CANDY[i % CANDY.length],
  round: i % 4 === 0,
}));

/** The paper flying off, and what was inside: the greeting, everyone's name on an ornament, confetti. */
function Finale({ onClose }: { onClose: () => void }) {
  const { members } = useHousehold();
  const paint = usePaint();
  const openedAt = useRef(0);
  useEffect(() => {
    openedAt.current = Date.now();
  }, []);
  return (
    <button
      type="button"
      aria-label="Merry Christmas! Tap to go on."
      onClick={() => {
        if (Date.now() - openedAt.current > FINALE_MIN_MS) onClose();
      }}
      className="xmas-finale"
      style={{ "--finale": `${FINALE_MS}ms` } as CSSProperties}
    >
      <span className="xmas-rays" />
      <span className="xmas-ornaments">
        {members.map((m, i) => (
          <span
            key={m.key}
            className="xmas-ornament"
            style={{ animationDelay: `${1.6 + i * 0.22}s`, "--drop": `${i % 2 ? 6.5 : 3}rem` } as CSSProperties}
          >
            <span className="xmas-ornament-string" />
            <span className="xmas-ornament-ball" style={paint(m.color)}>
              <span className="xmas-ornament-name">{m.name}</span>
            </span>
          </span>
        ))}
      </span>
      <span className="xmas-merry">
        {["Merry", "Christmas!"].map((word, w) => (
          <span key={word} className="inline-block whitespace-nowrap">
            {[...word].map((c, i) => {
              const at = w * 5 + i;
              return (
                <span
                  key={i}
                  className="xmas-letter"
                  style={{ color: CANDY[at % CANDY.length], animationDelay: `${0.5 + at * 0.07}s, ${1.3 + at * 0.07}s` }}
                >
                  {c}
                </span>
              );
            })}
          </span>
        ))}
      </span>
      {CONFETTI.map((c, i) => (
        <span
          key={i}
          className="xmas-confetti"
          style={{
            left: `${c.left}%`,
            backgroundColor: c.color,
            borderRadius: c.round ? "9999px" : "0.12rem",
            animationDelay: `${c.delay}s`,
            animationDuration: `${c.secs}s`,
          }}
        />
      ))}
      <span className="xmas-unwrapping">
        <Paper side="left" />
        <Paper side="right" />
        <span className="xmas-present-middle">
          <Bow />
        </span>
      </span>
    </button>
  );
}

// ── Stars under a tap ───────────────────────────────────────────────────────

const TAP_BITS = ["⭐", "❄️", "🎄", "⭐", "🍬", "❄️", "⭐", "🎁"];
/** The most taps drawn at once: a kid drumming on the wall must not slow it. */
const MAX_TAPS = 4;
const TAP_MS = 900;

/** A little burst wherever a finger (or a click) lands. It only watches: the tap does what it always did. */
function TapStars() {
  const [taps, setTaps] = useState<{ id: number; x: number; y: number }[]>([]);
  useEffect(() => {
    let id = 0;
    const timers = new Set<ReturnType<typeof setTimeout>>();
    const tapped = (e: MouseEvent) => {
      if (e.detail === 0) return; // a keyboard's click has no place
      const tap = { id: ++id, x: e.clientX, y: e.clientY };
      setTaps((now) => [...now.slice(1 - MAX_TAPS), tap]);
      const timer = setTimeout(() => {
        timers.delete(timer);
        setTaps((now) => now.filter((t) => t.id !== tap.id));
      }, TAP_MS);
      timers.add(timer);
    };
    window.addEventListener("click", tapped, { capture: true, passive: true });
    return () => {
      window.removeEventListener("click", tapped, { capture: true });
      timers.forEach(clearTimeout);
    };
  }, []);
  return (
    <div className="xmas-taps" aria-hidden>
      {taps.map((t) => (
        <span key={t.id} className="absolute" style={{ left: t.x, top: t.y }}>
          {TAP_BITS.map((bit, i) => {
            const angle = (i / TAP_BITS.length) * Math.PI * 2;
            return (
              <span
                key={i}
                className="xmas-tap-bit"
                style={
                  {
                    "--tx": `${(Math.cos(angle) * 5).toFixed(2)}rem`,
                    "--ty": `${(Math.sin(angle) * 5).toFixed(2)}rem`,
                  } as CSSProperties
                }
              >
                {bit}
              </span>
            );
          })}
        </span>
      ))}
    </div>
  );
}

// ── All day (inside ChristmasDecor) ─────────────────────────────────────────

const TREATS = ["🎁", "⭐", "🍭", "🔔", "🧦", "🍪"];

/** What falls in place of a snow crystal. */
export function DayTreat({ index }: { index: number }) {
  return <span className="xmas-treat">{TREATS[index % TREATS.length]}</span>;
}

/** Presents tumbling out of the back of the sleigh. */
export function SleighDrops() {
  return (
    <>
      {["🎁", "🧸", "🎁"].map((gift, i) => (
        <span key={i} className="xmas-drop" style={{ animationDelay: `${i * 1.1}s` }}>
          {gift}
        </span>
      ))}
    </>
  );
}

// Where the fireworks go off: left %, top %, size rem, offset s, colors.
const FIREWORKS: [number, number, number, number, string, string][] = [
  [16, 20, 20, 0, "#ffd23f", "#ff3b4f"],
  [78, 16, 24, 2.1, "#7dffb0", "#ffffff"],
  [48, 30, 26, 4.6, "#ff7ad9", "#ffd23f"],
  [30, 14, 18, 7.4, "#7cc8ff", "#ffffff"],
  [88, 34, 20, 9.2, "#ff6b57", "#ffd23f"],
];

/** A handful of fireworks in turn. Each is one picture that grows and fades. */
export function Fireworks() {
  return (
    <>
      {FIREWORKS.map(([left, top, size, at, a, b], i) => (
        <span
          key={i}
          className="xmas-firework"
          style={{
            left: `${left}%`,
            top: `${top}%`,
            width: `${size}rem`,
            height: `${size}rem`,
            margin: `${-size / 2}rem`,
            animationDelay: `${at}s`,
          }}
        >
          <svg viewBox="-50 -50 100 100" className="size-full" strokeLinecap="round">
            {Array.from({ length: 16 }, (_, r) => (
              <g key={r} transform={`rotate(${r * 22.5})`}>
                <path d={r % 2 ? "M0-20V-34" : "M0-26V-44"} stroke={r % 2 ? b : a} strokeWidth="1.8" />
                <circle cy={r % 2 ? -38 : -48} r="1.7" fill={r % 2 ? a : b} />
              </g>
            ))}
          </svg>
        </span>
      ))}
    </>
  );
}

/** A toy train along the bottom: a wagon for each person, in their color, with their name on it. */
export function ToyTrain() {
  const { members } = useHousehold();
  const paint = usePaint();
  return (
    <div className="xmas-train">
      <div className="xmas-train-rattle">
        {/* Last car first: the engine leads, on the right. */}
        <span className="xmas-wagon">
          <span className="xmas-wagon-load">🎄</span>
          <span className="xmas-wagon-body" style={{ backgroundColor: "#13724f", color: "#ffffff" }}>
            Ho ho ho
          </span>
          <Wheels />
        </span>
        {[...members].reverse().map((m, i) => (
          <span key={m.key} className="xmas-wagon">
            <span className="xmas-wagon-load">{["🎁", "🧸", "🍭", "⛄", "🍪"][i % 5]}</span>
            <span className="xmas-wagon-body" style={paint(m.color)}>
              <span className="xmas-wagon-name">{m.name}</span>
            </span>
            <Wheels />
          </span>
        ))}
        <Engine />
      </div>
    </div>
  );
}

function Wheels() {
  return (
    <span className="xmas-wheels">
      <span />
      <span />
    </span>
  );
}

function Engine() {
  return (
    <span className="relative block shrink-0">
      {[0, 1, 2].map((i) => (
        <span key={i} className="xmas-puff" style={{ animationDelay: `${i * 0.6}s` }} />
      ))}
      <svg viewBox="0 0 120 92" className="xmas-engine" role="presentation">
        <path d="M84 12h16l-3 22H87z" fill="#1d2a3a" />
        <rect x="80" y="8" width="24" height="7" rx="3" fill="#ffd23f" />
        <rect x="42" y="32" width="68" height="34" rx="14" fill="#d4202f" />
        <path d="M58 32v34M78 32v34" stroke="#ffd23f" strokeWidth="4" />
        <path d="M58 32q6-14 12 0z" fill="#ffd23f" />
        <rect x="8" y="14" width="42" height="52" rx="5" fill="#b3173d" />
        <rect x="2" y="8" width="54" height="9" rx="4" fill="#13724f" />
        <rect x="17" y="24" width="24" height="18" rx="3" fill="#ffe9a8" />
        <text x="29" y="40" fontSize="17" textAnchor="middle">
          🎅
        </text>
        <rect x="4" y="64" width="106" height="8" rx="3" fill="#ffd23f" />
        <path d="M108 64h6l6 16h-14z" fill="#1d2a3a" />
        <circle cx="111" cy="46" r="5" fill="#fff6c9" stroke="#ffd23f" strokeWidth="2" />
        {[24, 58, 90].map((x) => (
          <g key={x}>
            <circle cx={x} cy="78" r="12" fill="#1d2a3a" />
            <circle cx={x} cy="78" r="6.5" fill="#ffd23f" />
          </g>
        ))}
      </svg>
    </span>
  );
}

/** Santa leaning in from the side now and then. */
export function SantaPeek() {
  return (
    <div className="xmas-peek">
      <span className="xmas-peek-says">Ho ho ho!</span>
      <span className="xmas-peek-santa">🎅</span>
    </div>
  );
}

/** Candy-cane edges down both sides of the screen. */
export function DayFrame() {
  return (
    <>
      <span className="xmas-cane left-0">
        <span />
      </span>
      <span className="xmas-cane right-0">
        <span />
      </span>
    </>
  );
}
