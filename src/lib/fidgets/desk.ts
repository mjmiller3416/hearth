import { cradle, dial, gears, joystick, popPad, switches } from "@/lib/fidgets/desk-fidgets";
import { ECHO_SECONDS, METAL, type Feel, type Rect, type Widget } from "@/lib/fidgets/desk-kit";
import type { DeskOptions, Engine, EngineFactory, Feedback, Finger } from "@/lib/fidgets/types";
import { BG, clamp, clear, ease, lerp, rgba, seeded, TAU } from "@/lib/fidgets/util";

// The Kinetic Desk from Drift (drift/frontend/lib/drift/engines/desk.ts): four
// of the ten fidgets (the wheel, the pendulum, the slider and the spring; the
// rest are in desk-fidgets.ts), then which fidgets are out, where each one
// sits, and the engine that hands fingers to them and draws them.
//
// The fidgets are copied as they are. What changed for Hearth is around them:
// the desk puts out as few as two (a tile on Home) as well as six (the big
// view), fills the whole tray instead of leaving room for Drift's side rail,
// takes its colours and its background from the host, and has one fixed feel
// in place of Drift's settings sheet.

/** A three-armed spinner: drag it round, flick to spin, and it coasts down slowly. */
function wheel(feedback: Feedback, seed: number): Widget {
  let cx = 0;
  let cy = 0;
  let radius = 10;
  let angle = seed;
  let speed = 0;
  let lastFingerAngle = 0;
  let held = false;
  let lastNotch = 0;
  let soundUntil = 0;
  return {
    layout(rect) {
      cx = rect.x + rect.w / 2;
      cy = rect.y + rect.h / 2;
      radius = Math.min(rect.w, rect.h) * 0.4;
    },
    touchStart(finger) {
      if (Math.hypot(finger.x - cx, finger.y - cy) > radius * 1.15) return false;
      held = true;
      lastFingerAngle = Math.atan2(finger.y - cy, finger.x - cx);
      feedback.tap(0.9, "tick");
      return true;
    },
    touchEnd() {
      held = false;
    },
    update(dt, now, finger, desk) {
      if (held && finger) {
        const fingerAngle = Math.atan2(finger.y - cy, finger.x - cx);
        let delta = fingerAngle - lastFingerAngle;
        if (delta > Math.PI) delta -= TAU;
        if (delta < -Math.PI) delta += TAU;
        lastFingerAngle = fingerAngle;
        angle += delta;
        // Remember the turning speed so a flick carries on after release.
        if (dt > 0) speed += ((delta / dt) * desk.response - speed) * ease(18, dt);
        soundUntil = now + ECHO_SECONDS;
      } else {
        // Coast down towards a very slow idle turn, never to a dead stop.
        const idle = 0.12 * desk.idle * (speed < 0 ? -1 : 1);
        speed = idle + (speed - idle) * Math.exp(-dt / desk.spinSeconds);
        speed = clamp(speed, -40, 40);
        angle += speed * dt;
      }
      // A click every sixth of a turn, like a ratchet: quick when it's fast, fading after it's let go.
      const notch = Math.floor(angle / (TAU / 6));
      if (notch !== lastNotch) {
        lastNotch = notch;
        const left = soundUntil - now;
        if (left > 0 && Math.abs(speed) > 0.8) {
          feedback.tap(0.9, "tick", Math.min(1, Math.abs(speed) / 14) * Math.min(1, left / 2));
        }
      }
    },
    draw(ctx, desk) {
      ctx.strokeStyle = rgba(METAL, 1);
      ctx.lineWidth = radius * 0.16;
      ctx.lineCap = "round";
      for (let arm = 0; arm < 3; arm++) {
        const a = angle + (arm / 3) * TAU;
        const x = cx + Math.cos(a) * radius * 0.68;
        const y = cy + Math.sin(a) * radius * 0.68;
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(x, y);
        ctx.stroke();
        ctx.fillStyle = rgba(arm === 0 ? desk.accent : desk.color, 1);
        ctx.beginPath();
        ctx.arc(x, y, radius * 0.3, 0, TAU);
        ctx.fill();
        ctx.fillStyle = "rgba(255,255,255,0.25)";
        ctx.beginPath();
        ctx.arc(x - radius * 0.08, y - radius * 0.09, radius * 0.09, 0, TAU);
        ctx.fill();
      }
      ctx.fillStyle = rgba(METAL, 1);
      ctx.beginPath();
      ctx.arc(cx, cy, radius * 0.22, 0, TAU);
      ctx.fill();
      ctx.fillStyle = rgba(desk.color, 0.9);
      ctx.beginPath();
      ctx.arc(cx, cy, radius * 0.1, 0, TAU);
      ctx.fill();
    },
  };
}

/** A weight on a rod: pull it aside or flick it, and it swings until it settles to a gentle sway. */
function pendulum(feedback: Feedback, seed: number): Widget {
  let px = 0;
  let py = 0;
  let length = 10;
  let bob = 10;
  let angle = 0.3 * Math.cos(seed);
  let speed = 0;
  let held = false;
  let soundUntil = 0;
  return {
    layout(rect) {
      px = rect.x + rect.w / 2;
      py = rect.y + rect.h * 0.12;
      bob = Math.min(rect.w, rect.h) * 0.13;
      length = Math.min(rect.h * 0.7, rect.w * 0.9) - bob;
    },
    touchStart(finger) {
      const bx = px + Math.sin(angle) * length;
      const by = py + Math.cos(angle) * length;
      if (Math.hypot(finger.x - bx, finger.y - by) > bob * 2.2) return false;
      held = true;
      feedback.tap(0.5, "knock", 0.4);
      return true;
    },
    touchEnd() {
      held = false;
    },
    update(dt, now, finger, desk) {
      if (held && finger) {
        const target = clamp(Math.atan2(finger.x - px, Math.max(1, finger.y - py)), -1.45, 1.45);
        if (dt > 0) speed += (((target - angle) / dt) * desk.response - speed) * ease(18, dt);
        angle = target;
        soundUntil = now + ECHO_SECONDS;
        return;
      }
      // Gravity pulls it back, friction settles it, and a faint push keeps a small sway going.
      const gravity = 2400 / Math.max(60, length);
      speed += (-gravity * Math.sin(angle) + Math.sin(now * 1.1 + seed) * 0.5 * desk.idle) * dt;
      speed *= Math.exp(-desk.resistance * 0.35 * dt);
      speed = clamp(speed, -14, 14);
      const before = angle;
      angle = clamp(angle + speed * dt, -1.5, 1.5);
      // A soft knock each time it swings through the bottom, fading after it's let go.
      const left = soundUntil - now;
      if (before * angle < 0 && left > 0 && Math.abs(speed) > 1.2) {
        feedback.tap(0.3, "knock", Math.min(1, Math.abs(speed) / 8) * Math.min(1, left / 2));
      }
    },
    draw(ctx, desk) {
      const bx = px + Math.sin(angle) * length;
      const by = py + Math.cos(angle) * length;
      ctx.strokeStyle = rgba(METAL, 1);
      ctx.lineCap = "round";
      ctx.lineWidth = 6;
      ctx.beginPath();
      ctx.moveTo(px - bob * 1.4, py);
      ctx.lineTo(px + bob * 1.4, py);
      ctx.stroke();
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(px, py);
      ctx.lineTo(bx, by);
      ctx.stroke();
      const shade = ctx.createRadialGradient(bx - bob * 0.3, by - bob * 0.35, bob * 0.1, bx, by, bob);
      shade.addColorStop(0, "rgba(255,255,255,0.8)");
      shade.addColorStop(0.3, rgba(desk.color, 1));
      shade.addColorStop(1, rgba(METAL, 1));
      ctx.fillStyle = shade;
      ctx.beginPath();
      ctx.arc(bx, by, bob, 0, TAU);
      ctx.fill();
    },
  };
}

/** A bead on a track: slide it back and forth, or flick it and let it glide and tap the ends. */
function slider(feedback: Feedback): Widget {
  let x0 = 0;
  let x1 = 10;
  let y = 0;
  let knob = 10;
  let position = 0.3;
  let speed = 0;
  let held = false;
  let grabOffset = 0;
  let lastNotch = 0;
  const knobX = () => lerp(x0, x1, position);
  /** The bead clicks over little notches along the track, rising in pitch from one end to the other. */
  const click = () => {
    const notch = Math.floor(position * 14);
    if (notch === lastNotch) return;
    lastNotch = notch;
    feedback.tap(0.15 + position * 0.7, "tick", 0.7);
  };
  return {
    layout(rect) {
      knob = Math.min(rect.h * 0.22, rect.w * 0.12, 34);
      x0 = rect.x + rect.w * 0.1 + knob;
      x1 = rect.x + rect.w * 0.9 - knob;
      y = rect.y + rect.h / 2;
    },
    touchStart(finger) {
      if (Math.abs(finger.y - y) > knob * 2.2 || finger.x < x0 - knob * 2 || finger.x > x1 + knob * 2) return false;
      held = true;
      // Touching the bead holds it where it is; touching the track brings the bead to the finger.
      grabOffset = Math.abs(finger.x - knobX()) < knob * 1.6 ? knobX() - finger.x : 0;
      feedback.tap(0.15 + position * 0.7, "tick");
      return true;
    },
    touchEnd() {
      held = false;
    },
    update(dt, _now, finger, desk) {
      const span = Math.max(1, x1 - x0);
      if (held && finger) {
        const target = clamp((finger.x + grabOffset - x0) / span, 0, 1);
        if (dt > 0) speed += (((target - position) / dt) * desk.response - speed) * ease(18, dt);
        position += (target - position) * ease(30, dt);
        click();
        return;
      }
      speed *= Math.exp(-desk.resistance * dt);
      position += speed * dt;
      if (Math.abs(speed) > 0.3) click();
      // A soft knock at each end, then it comes to rest.
      if (position < 0) {
        position = 0;
        if (speed < -0.6) feedback.tap(0.25, "knock", Math.min(1, -speed / 4));
        speed = -speed * 0.45;
      } else if (position > 1) {
        position = 1;
        if (speed > 0.6) feedback.tap(0.35, "knock", Math.min(1, speed / 4));
        speed = -speed * 0.45;
      }
    },
    draw(ctx, desk) {
      ctx.strokeStyle = rgba(METAL, 1);
      ctx.lineCap = "round";
      ctx.lineWidth = knob * 0.5;
      ctx.beginPath();
      ctx.moveTo(x0 - knob, y);
      ctx.lineTo(x1 + knob, y);
      ctx.stroke();
      ctx.strokeStyle = rgba(desk.color, 0.55);
      ctx.beginPath();
      ctx.moveTo(x0 - knob, y);
      ctx.lineTo(knobX(), y);
      ctx.stroke();
      ctx.fillStyle = rgba(desk.accent, 1);
      ctx.beginPath();
      ctx.arc(knobX(), y, knob, 0, TAU);
      ctx.fill();
      ctx.fillStyle = "rgba(255,255,255,0.25)";
      ctx.beginPath();
      ctx.arc(knobX() - knob * 0.3, y - knob * 0.3, knob * 0.28, 0, TAU);
      ctx.fill();
    },
  };
}

/** A big button on a spring: press it down, let go, and it bounces back up and wobbles to rest. */
function spring(feedback: Feedback): Widget {
  let cx = 0;
  let base = 0;
  let cap = 10;
  let travel = 10;
  /** How far the cap is pushed down: 0 at rest, 1 fully pressed. Can overshoot below 0 on the rebound. */
  let press = 0;
  let speed = 0;
  let held = false;
  return {
    layout(rect) {
      cx = rect.x + rect.w / 2;
      cap = Math.min(rect.w * 0.3, rect.h * 0.3, 70);
      travel = cap * 0.9;
      base = rect.y + rect.h / 2 + travel * 0.9;
    },
    touchStart(finger) {
      if (Math.abs(finger.x - cx) > cap * 1.5 || Math.abs(finger.y - (base - travel)) > travel * 2.2) return false;
      held = true;
      feedback.tap(0.2, "pop", 0.6);
      return true;
    },
    touchEnd() {
      held = false;
      // The deeper the press, the bigger the bounce sounds.
      feedback.tap(0.6, "boing", 0.3 + 0.7 * Math.max(0, press));
    },
    update(dt, _now, _finger, desk) {
      if (held) {
        // Pressing eases the cap down rather than snapping it.
        speed = (1 - press) * 16;
        press += speed * dt;
        return;
      }
      // A damped spring back to rest: a few bounces, fewer with more resistance.
      speed += -press * 520 * desk.response * dt;
      speed *= Math.exp(-(1.5 + desk.resistance * 1.6) * dt);
      press += speed * dt;
      press = clamp(press, -0.6, 1);
    },
    draw(ctx, desk) {
      const top = base - travel * (1.9 - press * 1.1);
      // The coil squeezes and stretches with the cap.
      ctx.strokeStyle = rgba(METAL, 1);
      ctx.lineWidth = 4;
      ctx.lineJoin = "round";
      ctx.beginPath();
      const coils = 5;
      for (let i = 0; i <= coils * 2; i++) {
        const y = lerp(top + cap * 0.3, base, i / (coils * 2));
        const x = cx + (i === 0 || i === coils * 2 ? 0 : i % 2 === 0 ? -cap * 0.45 : cap * 0.45);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.lineWidth = 8;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(cx - cap * 1.1, base);
      ctx.lineTo(cx + cap * 1.1, base);
      ctx.stroke();
      ctx.fillStyle = rgba(desk.color, 1);
      ctx.beginPath();
      ctx.ellipse(cx, top, cap, cap * 0.42, 0, 0, TAU);
      ctx.fill();
      ctx.fillStyle = "rgba(255,255,255,0.22)";
      ctx.beginPath();
      ctx.ellipse(cx - cap * 0.25, top - cap * 0.1, cap * 0.45, cap * 0.14, -0.15, 0, TAU);
      ctx.fill();
    },
  };
}

/** Every fidget there is. The second argument gives two of the same kind a different starting pose. */
const FIDGETS = {
  wheel,
  pendulum,
  slider,
  spring,
  switches,
  dial,
  popPad,
  joystick,
  cradle,
  gears,
} satisfies Record<string, (feedback: Feedback, seed: number) => Widget>;

export type FidgetName = keyof typeof FIDGETS;
export const FIDGET_NAMES = Object.keys(FIDGETS) as FidgetName[];

/**
 * What each fidget asks of a finger. Drift offers these groups as themed desks;
 * here they keep a small handful mixed, so two or three toys are never all spinners.
 */
const MOTION: Record<FidgetName, "spin" | "swing" | "slide" | "press"> = {
  wheel: "spin",
  dial: "spin",
  gears: "spin",
  pendulum: "swing",
  cradle: "swing",
  slider: "slide",
  joystick: "slide",
  popPad: "press",
  switches: "press",
  spring: "press",
};

/** How many fidgets a full desk puts out, and the handful it starts with. */
export const DEAL_SIZE = 6;
const FIRST_DEAL: FidgetName[] = ["wheel", "popPad", "switches", "cradle", "dial", "slider"];

/** A number of fidgets the desk can actually put out, whatever was asked for. */
const handSize = (count: number) => clamp(Math.round(count) || 1, 1, FIDGET_NAMES.length);

/**
 * A handful of `size`: everything in `must`, then enough from the top of
 * `pile` to make up the number, taking the kinds of motion the handful doesn't
 * have yet before it doubles up.
 */
function pick(must: readonly FidgetName[], pile: readonly FidgetName[], size: number): FidgetName[] {
  const hand = new Set<FidgetName>(must.slice(0, size));
  const motions = new Set<string>([...hand].map((name) => MOTION[name]));
  for (const name of pile) {
    if (hand.size >= size || motions.has(MOTION[name])) continue;
    hand.add(name);
    motions.add(MOTION[name]);
  }
  for (const name of pile) if (hand.size < size) hand.add(name);
  return [...hand];
}

/** The handful a desk of `count` starts with: Drift's first six, or the most different of them when there's room for fewer. */
export function firstDeal(count: number): FidgetName[] {
  const pile = [...FIRST_DEAL, ...FIDGET_NAMES.filter((name) => !FIRST_DEAL.includes(name))];
  const hand = pick([], pile, handSize(count));
  return pile.filter((name) => hand.includes(name));
}

/**
 * A fresh handful of `count` different fidgets in a shuffled order.
 *
 * The fidgets that have been away longest come first. `lastOut` says when each
 * was last on the desk (a deal number; missing means never); `previous` is
 * what is out right now, and comes last of all. So a small handful is all
 * new, every fidget comes round again within a few deals (ten divided by the
 * handful, rounded up), and a big handful is as new as ten fidgets allow:
 * never the same handful as `previous` (unless all ten are out, when only the
 * order changes).
 */
export function dealFidgets(
  random: () => number,
  previous: readonly FidgetName[],
  count: number = DEAL_SIZE,
  lastOut: Partial<Record<FidgetName, number>> = {},
): FidgetName[] {
  const size = handSize(count);
  const pile = [...FIDGET_NAMES];
  for (let i = pile.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [pile[i], pile[j]] = [pile[j], pile[i]];
  }
  // The pile in groups: the ones away longest first, the ones out now last.
  // Within a group the order is the shuffle's.
  const away = (name: FidgetName) => (previous.includes(name) ? Infinity : (lastOut[name] ?? -1));
  const groups = [...new Set(pile.map(away))]
    .sort((a, b) => a - b)
    .map((when) => pile.filter((name) => away(name) === when));
  // Each group goes in whole while there's room; the first that doesn't fit is chosen from.
  const must: FidgetName[] = [];
  let choice: readonly FidgetName[] = [];
  for (const group of groups) {
    if (must.length + group.length > size) {
      choice = group;
      break;
    }
    must.push(...group);
  }
  const hand = pick(must, choice, size);
  // In shuffled order, so the ones that stayed don't always land in the last spaces.
  return pile.filter((name) => hand.includes(name));
}

/** Space left clear round the edge of the tray, and round each fidget inside its own space. */
const MARGIN = 8;
const GAP = 6;

/**
 * Where `count` fidgets go on a surface: a grid with whichever number of
 * columns gives each one the biggest square to work in. A last row that isn't
 * full sits in the middle.
 */
export function deskCells(width: number, height: number, count: number): Rect[] {
  // Drift leaves 52px each side for its rail and buttons. Hearth's tray has
  // nothing of its own on it, so the fidgets get all of it but an even margin.
  const innerW = width - MARGIN * 2;
  const innerH = height - MARGIN * 2;
  let columns = 1;
  let best = 0;
  for (let tryColumns = 1; tryColumns <= count; tryColumns++) {
    const fit = Math.min(innerW / tryColumns, innerH / Math.ceil(count / tryColumns));
    if (fit > best) {
      best = fit;
      columns = tryColumns;
    }
  }
  const rows = Math.ceil(count / columns);
  const cellW = innerW / columns;
  const cellH = innerH / rows;
  const inLastRow = count - (rows - 1) * columns;
  return Array.from({ length: count }, (_, i) => {
    const row = Math.floor(i / columns);
    const shift = row === rows - 1 ? ((columns - inLastRow) * cellW) / 2 : 0;
    return {
      x: MARGIN + shift + (i % columns) * cellW + GAP,
      y: MARGIN + row * cellH + GAP,
      // Never less than nothing, however small the tray: a fidget sized from a
      // negative space would ask the canvas for a circle of negative radius.
      w: Math.max(1, cellW - GAP * 2),
      h: Math.max(1, cellH - GAP * 2),
    };
  });
}

/**
 * How the toys feel: Drift's "balanced" preset with every slider in the middle.
 * Hearth has no settings sheet for these, so they are fixed.
 */
const RESISTANCE = 2.125;
const SPIN_SECONDS = 7.6;
const RESPONSE = 1;
/** The size of the idle motion in the lower-motion version (1 otherwise). */
const LOW_MOTION_IDLE = 0.25;

/**
 * Kinetic Desk: a handful of simple mechanical fidgets laid out in a grid. Each
 * one works by itself straight away (spin, swing, slide, flip, press) with
 * nothing to build or solve, and keeps moving for a while after the finger
 * lets go. The "deal" action swaps the handful for another.
 */
export const createDesk: EngineFactory = (ctx, feedback, seed = 7) => {
  const random = seeded(seed);
  let width = 1;
  let height = 1;
  let dealt: FidgetName[] = [];
  /** Which handful each fidget was last part of, counting from 1, so the next deal can bring back the ones away longest. */
  const lastOut: Partial<Record<FidgetName, number>> = {};
  let handfuls = 0;
  let widgets: Widget[] = [];
  const owners = new Map<number, Widget>();
  const feelNow: Feel = {
    resistance: RESISTANCE,
    spinSeconds: SPIN_SECONDS,
    response: RESPONSE,
    idle: 1,
    color: METAL,
    accent: METAL,
    ground: BG,
  };

  const layout = () => {
    const cells = deskCells(width, height, widgets.length);
    widgets.forEach((widget, i) => widget.layout(cells[i]));
  };

  const setOut = (names: readonly FidgetName[]) => {
    for (const widget of owners.values()) widget.touchEnd();
    owners.clear();
    widgets = names.map((name, i) => FIDGETS[name](feedback, i * 1.6));
    handfuls++;
    for (const name of names) lastOut[name] = handfuls;
    layout();
  };

  const engine: Engine = {
    resize(w, h) {
      width = w;
      height = h;
      layout();
    },

    setOptions(o: DeskOptions) {
      feelNow.color = o.color;
      feelNow.accent = o.accent;
      feelNow.ground = o.background;
      feelNow.idle = o.lowMotion ? LOW_MOTION_IDLE : 1;
      const size = handSize(o.count);
      if (size === dealt.length) return;
      // The first handful. Or the tray now has room for more or fewer: keep
      // what's out and add to it, or take the last ones away.
      const more = [...dealt, ...firstDeal(FIDGET_NAMES.length).filter((name) => !dealt.includes(name))];
      dealt = dealt.length === 0 ? firstDeal(size) : more.slice(0, size);
      setOut(dealt);
    },

    action(name) {
      if (name !== "deal") return;
      dealt = dealFidgets(random, dealt, dealt.length, lastOut);
      setOut(dealt);
    },

    touchStart(finger) {
      for (const widget of widgets) {
        if ([...owners.values()].includes(widget)) continue;
        if (widget.touchStart(finger)) {
          owners.set(finger.id, widget);
          return;
        }
      }
      // Nothing under the finger: it's a tap on the desk itself.
      feedback.tap(0.15, "knock", 0.5);
    },

    touchEnd(finger) {
      owners.get(finger.id)?.touchEnd();
      owners.delete(finger.id);
    },

    frame(dt, now, fingers: readonly Finger[]) {
      // A finger that vanished without lifting lets go of its fidget.
      for (const [id, widget] of owners) {
        if (fingers.some((f) => f.id === id)) continue;
        widget.touchEnd();
        owners.delete(id);
      }
      clear(ctx, width, height, feelNow.ground);
      for (const widget of widgets) {
        let finger: Finger | null = null;
        for (const [id, owned] of owners) if (owned === widget) finger = fingers.find((f) => f.id === id) ?? null;
        widget.update(dt, now, finger, feelNow);
        widget.draw(ctx, feelNow);
      }
    },
  };
  return engine;
};
