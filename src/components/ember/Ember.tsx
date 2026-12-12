"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { Mic, SendHorizontal, Square, X } from "lucide-react";
import { useHousehold } from "@/components/app/Household";
import { IconButton } from "@/components/ui/Button";
import { useIdleHold } from "@/hooks/useIdleReset";
import {
  armWake,
  ask,
  dismiss,
  getState,
  INITIAL_STATE,
  openPanel,
  say,
  setContext,
  stop,
  subscribe,
  watchRelay,
  watchStatus,
  type EmberState,
} from "@/lib/ember/client";
import { WAKE_WORD } from "@/lib/ember/types";
import { useDeviceClass, useMounted, usePref } from "@/lib/prefs";
import { TimerAlarm } from "./Timers";

// Ember on screen: the microphone button in the bar, and the panel that shows
// what it heard and what it says back. The conversation itself lives in
// lib/ember/client (outside React); these only draw it.
//
// Nothing here shows until Ember is set up (a bridge token on the server), so
// a household without it never sees a dead microphone.

/** Ember's state, live. */
export function useEmber(): EmberState {
  return useSyncExternalStore(subscribe, getState, () => INITIAL_STATE);
}

/** How long the wall may sit on an answer before it goes back to resting. */
const HOLD_MS = 10 * 60_000;

/**
 * Mounted once in the frame: keeps Ember's status current, tells it who is
 * looking, starts "listen for your name" on screens that asked for it, and
 * draws the panel and any ringing timer.
 */
export function EmberMount() {
  const { lens } = useHousehold();
  const device = useDeviceClass();
  const wake = usePref("emberWake") === "on";
  const state = useEmber();
  const configured = state.status?.configured ?? false;

  useEffect(() => watchStatus(), []);
  useEffect(() => {
    setContext({ speaker: lens?.key ?? null, device });
  }, [lens, device]);

  // The wall speaks for the household's Voice PE puck: the puck hears, the
  // wall shows the turn and says the answer through its own speaker.
  useEffect(() => {
    if (!configured || device !== "wall") return;
    return watchRelay(device);
  }, [configured, device]);

  // Someone is being answered: the wall must not wander back to Today meanwhile.
  useIdleHold(state.open || state.phase !== "idle", HOLD_MS);

  // "Listen for your name" is a choice made on this screen. A page that has
  // just loaded may not be allowed the microphone until it is touched, so a
  // refusal is retried on the first tap.
  useEffect(() => {
    if (!configured) return;
    if (!wake) {
      if (getState().wakeArmed) void armWake(false);
      return;
    }
    let cancelled = false;
    const tryArm = async () => {
      if (cancelled || getState().wakeArmed) return;
      if (!(await armWake(true, true)) && !cancelled) {
        window.addEventListener("pointerdown", onTap, { once: true });
      }
    };
    const onTap = () => void tryArm();
    void tryArm();
    return () => {
      cancelled = true;
      window.removeEventListener("pointerdown", onTap);
    };
  }, [wake, configured]);

  return (
    <>
      <EmberPanel />
      <TimerAlarm />
    </>
  );
}

/** The microphone in the bar. Tap to ask; tap again to stop. */
export function EmberButton({ size = "lg" }: { size?: "lg" | "sm" }) {
  const { status, phase, canListen } = useEmber();
  if (!status?.configured) return null;
  const busy = phase !== "idle";
  const offline = !status.online;
  const onClick = () => {
    if (busy) stop();
    else if (offline || !canListen) openPanel();
    else void ask();
  };
  const box = size === "lg" ? "size-[3.75rem]" : "size-11";
  const icon = size === "lg" ? "size-6" : "size-5";
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={busy ? `Stop ${WAKE_WORD}` : `Ask ${WAKE_WORD}`}
      aria-pressed={busy}
      className={`flex ${box} shrink-0 items-center justify-center rounded-full transition-transform active:scale-90 ${
        busy ? "bg-spark text-night" : offline ? "dock text-fg-faint" : "dock text-fg"
      }`}
    >
      {busy ? (
        <Square className={`${icon} fill-current`} strokeWidth={2} aria-hidden />
      ) : (
        <Mic className={icon} strokeWidth={2.2} aria-hidden />
      )}
    </button>
  );
}

/** The glowing ball: it swells with the voice while listening and breathes while thinking. */
function Orb({ phase }: { phase: EmberState["phase"] }) {
  return (
    <span
      aria-hidden
      className={`ember-orb relative block size-14 shrink-0 rounded-full wide:size-16 ${
        phase === "listening" ? "ember-orb-listening" : phase === "thinking" ? "ember-orb-thinking" : phase === "speaking" ? "ember-orb-speaking" : ""
      }`}
    />
  );
}

/** A line to type a question on, for a quiet room or a browser with no microphone. */
function TypeLine({ disabled }: { disabled: boolean }) {
  const [text, setText] = useState("");
  const send = () => {
    if (!text.trim()) return;
    void say(text);
    setText("");
  };
  return (
    <form
      className="flex items-center gap-2 rounded-full bg-fill py-1 pl-4 pr-1"
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
    >
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        maxLength={400}
        disabled={disabled}
        placeholder={`Type to ${WAKE_WORD}…`}
        aria-label={`Type a question for ${WAKE_WORD}`}
        className="min-w-0 flex-1 bg-transparent py-2 text-body text-fg outline-none placeholder:text-fg-faint"
      />
      <IconButton label="Send" variant="primary" type="submit" disabled={disabled || !text.trim()}>
        <SendHorizontal className="size-5" strokeWidth={2.25} aria-hidden />
      </IconButton>
    </form>
  );
}

function EmberPanel() {
  const mounted = useMounted();
  const device = useDeviceClass();
  const { open, phase, heard, speakerName, reply, label, error, status, canListen } = useEmber();
  if (!mounted || !open) return null;

  const offline = status ? !status.online : false;
  const headline =
    phase === "listening"
      ? "Listening…"
      : phase === "thinking"
        ? (label ?? "Thinking…")
        : phase === "speaking"
          ? WAKE_WORD
          : error
            ? "Hmm."
            : reply
              ? WAKE_WORD
              : offline
                ? `${WAKE_WORD} is out`
                : `Ask ${WAKE_WORD}`;
  const idleHint = offline
    ? "I can't reach the home server right now, so I can't hear or answer. Try again in a minute."
    : canListen
      ? "Tap the microphone and ask."
      : "This browser can't use a microphone here, so type instead.";
  // The wall has no keyboard of its own for this; everything else can type.
  const canType = device !== "wall" && !offline;

  return createPortal(
    <div className="pointer-events-none fixed inset-x-0 bottom-[5.25rem] z-[60] flex justify-center px-3 wide:bottom-[6.25rem]">
      <section
        role="status"
        aria-live="polite"
        aria-label={WAKE_WORD}
        className="paper pointer-events-auto flex w-full max-w-[44rem] animate-rise flex-col gap-3 rounded-[2rem] p-4 shadow-float wide:p-5"
      >
        <div className="flex items-start gap-4">
          <Orb phase={phase} />
          <div className="min-w-0 flex-1">
            <p className="text-tiny font-bold uppercase tracking-[0.14em] text-fg-soft">{headline}</p>
            {heard && (
              <p className="mt-1 text-small text-fg-soft">
                {speakerName && <span className="font-semibold text-fg">{speakerName}: </span>}
                &ldquo;{heard}&rdquo;
              </p>
            )}
            {error ? (
              <p className="mt-1 font-display text-lead leading-snug text-fg">{error}</p>
            ) : reply ? (
              <p className="mt-1 max-h-[40dvh] overflow-y-auto whitespace-pre-wrap font-display text-lead leading-snug text-fg">
                {reply}
              </p>
            ) : phase === "idle" ? (
              <p className="mt-1 text-body text-fg-soft">{idleHint}</p>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            {phase === "idle" && canListen && !offline && (
              <IconButton label={`Ask ${WAKE_WORD}`} variant="primary" onClick={() => void ask()}>
                <Mic className="size-5" strokeWidth={2.25} aria-hidden />
              </IconButton>
            )}
            <IconButton label={phase === "idle" ? "Close" : `Stop ${WAKE_WORD}`} variant="secondary" onClick={dismiss}>
              {phase === "idle" ? (
                <X className="size-5" strokeWidth={2.25} aria-hidden />
              ) : (
                <Square className="size-4 fill-current" strokeWidth={2} aria-hidden />
              )}
            </IconButton>
          </div>
        </div>
        {canType && <TypeLine disabled={phase === "thinking"} />}
      </section>
    </div>,
    document.body,
  );
}
