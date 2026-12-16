// Keeps the wall's Bluetooth speaker from switching itself off. CLIENT-ONLY.
//
// The wall's sound comes out of a battery Bluetooth speaker (a WONDERBOOM 4).
// It powers itself down 15 minutes after the sound stops and nothing can
// switch it back on from here: someone has to press its button. Read off the
// tablet's Bluetooth log on 2026-12-12: the sound stopped at 15:03:48 and the
// speaker dropped the link at 15:18:42; the night before, the same 15 minutes.
// The speaker has no setting for it and no app.
//
// So while this is on, the page never stops making sound: a tone far below
// anything the speaker can reproduce. That keeps the Bluetooth stream open and
// the speaker awake (its 15 minutes count from the stream stopping, the
// AUDIO_STATE STOPPED line in the tablet's Bluetooth log). It also means
// Penelope's first word is no longer clipped while the speaker wakes its
// amplifier up.
//
// The tone only. Until 2026-12-15 a quiet hiss (-66 dBFS white noise) ran
// beside it in case the speaker judged quiet by what it can play; Mitchell
// heard it as "a very small, quiet static at all times" (request
// r20261215-201739-57cb, volume 7 of 15). White noise puts its energy where
// ears are most sensitive; a 25 Hz tone puts none there. Don't add an
// audible-band sound back without checking the speaker actually drops with
// the tone alone (see CLAUDE.md, the wall's speaker).
//
// Costs: the speaker's battery, which is why it should stay plugged in. With
// no Bluetooth speaker the same sound goes to the tablet's own speaker, which
// cannot reproduce it either.

/** A tone below the speaker's range (it starts near 75 Hz). */
const TONE_HZ = 25;
/** -30 dBFS. */
const TONE_GAIN = 0.0316;
/** How often the sound is checked (a sound device change can suspend it). */
const CHECK_EVERY_MS = 60_000;

type KeeperState = "off" | "running" | "waiting";

let wanted = false;
let ctx: AudioContext | null = null;
let timer: ReturnType<typeof setInterval> | undefined;
let touchBound = false;

/** Build the always-on sound: one context, one tone. */
function build(): AudioContext {
  const made = new AudioContext();
  const tone = made.createOscillator();
  tone.type = "sine";
  tone.frequency.value = TONE_HZ;
  const toneGain = made.createGain();
  toneGain.gain.value = TONE_GAIN;
  tone.connect(toneGain).connect(made.destination);
  tone.start();
  return made;
}

/** Make sure the sound is running; a browser that wants a touch first gets one listener for it. */
function ensure(): void {
  if (!wanted) return;
  try {
    if (!ctx || ctx.state === "closed") ctx = build();
    if (ctx.state !== "running") {
      void ctx.resume().catch(() => {});
      bindTouch();
    }
  } catch {
    // No Web Audio here: nothing to keep awake with.
  }
}

/** A page nobody has touched may not be allowed sound yet: start at the first touch. */
function bindTouch(): void {
  if (touchBound) return;
  touchBound = true;
  const onTouch = () => {
    touchBound = false;
    window.removeEventListener("pointerdown", onTouch);
    ensure();
  };
  window.addEventListener("pointerdown", onTouch, { once: true });
}

/** Start or stop keeping the speaker awake on this page. */
export function keepSpeakerAwake(on: boolean): void {
  wanted = on;
  clearInterval(timer);
  timer = undefined;
  if (!on) {
    const old = ctx;
    ctx = null;
    void old?.close().catch(() => {});
    return;
  }
  ensure();
  timer = setInterval(ensure, CHECK_EVERY_MS);
}

/** What the keeper is doing, for Settings: off, running, or waiting for a first touch. */
export function speakerKeeperState(): KeeperState {
  if (!wanted) return "off";
  return ctx?.state === "running" ? "running" : "waiting";
}
