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
// anything the speaker can reproduce, plus a hiss far below what a room lets
// anyone hear. That keeps the Bluetooth stream open and the speaker awake. It
// also means Penelope's first word is no longer clipped while the speaker
// wakes its amplifier up.
//
// Costs: the speaker's battery, which is why it should stay plugged in. With
// no Bluetooth speaker the same sound goes to the tablet's own speaker, which
// cannot reproduce it either.

/** A tone below the speaker's range (it starts near 75 Hz). */
const TONE_HZ = 25;
/** -30 dBFS. */
const TONE_GAIN = 0.0316;
/** -66 dBFS at its peaks: under the noise floor of a quiet room at full volume. */
const HISS_GAIN = 0.0005;
/** How often the sound is checked (a sound device change can suspend it). */
const CHECK_EVERY_MS = 60_000;

type KeeperState = "off" | "running" | "waiting";

let wanted = false;
let ctx: AudioContext | null = null;
let timer: ReturnType<typeof setInterval> | undefined;
let touchBound = false;

/** Build the always-on sound: one context, one tone, one loop of hiss. */
function build(): AudioContext {
  const made = new AudioContext();
  const tone = made.createOscillator();
  tone.type = "sine";
  tone.frequency.value = TONE_HZ;
  const toneGain = made.createGain();
  toneGain.gain.value = TONE_GAIN;
  tone.connect(toneGain).connect(made.destination);
  tone.start();

  const length = made.sampleRate * 2;
  const buffer = made.createBuffer(1, length, made.sampleRate);
  const samples = buffer.getChannelData(0);
  for (let i = 0; i < length; i++) samples[i] = Math.random() * 2 - 1;
  const hiss = made.createBufferSource();
  hiss.buffer = buffer;
  hiss.loop = true;
  const hissGain = made.createGain();
  hissGain.gain.value = HISS_GAIN;
  hiss.connect(hissGain).connect(made.destination);
  hiss.start();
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
