import { ball, CAP, ECHO_SECONDS, METAL, type Rect, type Widget } from "@/lib/fidgets/desk-kit";
import type { Feedback, Finger } from "@/lib/fidgets/types";
import { clamp, ease, lerp, mix, rgba, TAU } from "@/lib/fidgets/util";

// Six of the ten fidgets: the switches, the dial, the pop pad, the joystick,
// the cradle and the gears (the other four are in desk.ts). Copied from Drift
// (drift/frontend/lib/drift/engines/desk-fidgets.ts) with the physics and the
// drawing left exactly as they are; the one change is that a pressed bump sinks
// into the tray's own colour (`desk.ground`) rather than a fixed one.

const inside = (rect: Rect, finger: Finger, margin = 0) =>
  finger.x >= rect.x - margin && finger.x <= rect.x + rect.w + margin && finger.y >= rect.y - margin && finger.y <= rect.y + rect.h + margin;

/** A bank of three chunky switches: tap one to flip it, or sweep a finger across to flip the lot. */
export function switches(feedback: Feedback): Widget {
  const on = [false, true, false];
  /** Where each cap is drawn, easing from 0 (off) to 1 (on). */
  const cap = on.map((state) => (state ? 1 : 0));
  let slots: Rect[] = [];
  let held = false;
  let over = -1;
  const find = (finger: Finger) => slots.findIndex((slot) => inside(slot, finger, 8));
  const flip = (index: number) => {
    on[index] = !on[index];
    feedback.tap(on[index] ? 0.75 : 0.3, "knock", 0.8);
  };
  return {
    layout(rect) {
      const stacked = rect.h >= rect.w;
      const along = (stacked ? rect.h : rect.w) / on.length;
      const w = stacked ? Math.min(rect.w * 0.62, along * 1.5) : Math.min(along * 0.78, rect.h * 1.2);
      const h = w * 0.5;
      slots = on.map((_, i) => {
        const cx = stacked ? rect.x + rect.w / 2 : rect.x + (i + 0.5) * along;
        const cy = stacked ? rect.y + (i + 0.5) * along : rect.y + rect.h / 2;
        return { x: cx - w / 2, y: cy - h / 2, w, h };
      });
    },
    touchStart(finger) {
      const index = find(finger);
      if (index < 0) return false;
      held = true;
      over = index;
      flip(index);
      return true;
    },
    touchEnd() {
      held = false;
      over = -1;
    },
    update(dt, _now, finger) {
      if (held && finger) {
        // Sliding onto the next switch flips that one too.
        const index = find(finger);
        if (index !== over) {
          over = index;
          if (index >= 0) flip(index);
        }
      }
      for (let i = 0; i < on.length; i++) cap[i] += ((on[i] ? 1 : 0) - cap[i]) * ease(22, dt);
    },
    draw(ctx, desk) {
      slots.forEach((slot, i) => {
        const r = slot.h / 2;
        const y = slot.y + r;
        ctx.lineCap = "round";
        ctx.lineWidth = slot.h;
        ctx.strokeStyle = rgba(mix(METAL, i === 1 ? desk.accent : desk.color, cap[i] * 0.85), 1);
        ctx.beginPath();
        ctx.moveTo(slot.x + r, y);
        ctx.lineTo(slot.x + slot.w - r, y);
        ctx.stroke();
        ball(ctx, lerp(slot.x + r, slot.x + slot.w - r, cap[i]), y, r * 0.84, CAP);
      });
    },
  };
}

/** A knob with twelve click-stops: turn it and it clicks round, settling into the nearest stop when let go. */
export function dial(feedback: Feedback): Widget {
  const STOPS = 12;
  const STEP = TAU / STOPS;
  let cx = 0;
  let cy = 0;
  let radius = 10;
  let angle = 0;
  let stop = 0;
  let held = false;
  let lastFingerAngle = 0;
  /** The stop the knob is on, counted round from the top: 0–11. */
  const position = () => ((stop % STOPS) + STOPS) % STOPS;
  return {
    layout(rect) {
      cx = rect.x + rect.w / 2;
      cy = rect.y + rect.h / 2;
      radius = Math.min(rect.w, rect.h) * 0.33;
    },
    touchStart(finger) {
      if (Math.hypot(finger.x - cx, finger.y - cy) > radius * 1.4) return false;
      held = true;
      lastFingerAngle = Math.atan2(finger.y - cy, finger.x - cx);
      feedback.tap(0.1 + 0.8 * (position() / (STOPS - 1)), "tick");
      return true;
    },
    touchEnd() {
      held = false;
    },
    update(dt, _now, finger) {
      if (held && finger) {
        const fingerAngle = Math.atan2(finger.y - cy, finger.x - cx);
        let delta = fingerAngle - lastFingerAngle;
        if (delta > Math.PI) delta -= TAU;
        if (delta < -Math.PI) delta += TAU;
        lastFingerAngle = fingerAngle;
        angle += delta;
      } else {
        angle += (stop * STEP - angle) * ease(18, dt);
      }
      const nearest = Math.round(angle / STEP);
      if (nearest === stop) return;
      stop = nearest;
      // Each stop has its own note, climbing once round the dial.
      feedback.tap(0.1 + 0.8 * (position() / (STOPS - 1)), "tick", 0.9);
    },
    draw(ctx, desk) {
      // A ring of lamps: lit up to wherever the knob points.
      for (let i = 0; i < STOPS; i++) {
        const a = i * STEP - Math.PI / 2;
        const lit = i <= position();
        ctx.fillStyle = rgba(i === position() ? desk.accent : lit ? desk.color : METAL, lit ? 1 : 0.8);
        ctx.beginPath();
        ctx.arc(cx + Math.cos(a) * radius * 1.3, cy + Math.sin(a) * radius * 1.3, radius * (i === position() ? 0.11 : 0.075), 0, TAU);
        ctx.fill();
      }
      ctx.fillStyle = rgba(METAL, 1);
      ctx.beginPath();
      ctx.arc(cx, cy, radius * 1.06, 0, TAU);
      ctx.fill();
      ball(ctx, cx, cy, radius, desk.color);
      const a = angle - Math.PI / 2;
      ctx.strokeStyle = rgba(CAP, 1);
      ctx.lineCap = "round";
      ctx.lineWidth = Math.max(3, radius * 0.1);
      ctx.beginPath();
      ctx.moveTo(cx + Math.cos(a) * radius * 0.45, cy + Math.sin(a) * radius * 0.45);
      ctx.lineTo(cx + Math.cos(a) * radius * 0.82, cy + Math.sin(a) * radius * 0.82);
      ctx.stroke();
    },
  };
}

/** Seconds a pressed bump stays in before it eases back out by itself. */
const BUMP_REST = 7;

/** A sheet of rubber bumps: press them in one at a time, or run a finger across. Press again to pop one back. */
export function popPad(feedback: Feedback): Widget {
  let pad: Rect = { x: 0, y: 0, w: 0, h: 0 };
  let columns = 3;
  let bump = 10;
  let centres: { x: number; y: number }[] = [];
  let pressed: boolean[] = [];
  let depth: number[] = [];
  let pressedAt: number[] = [];
  let held = false;
  let over = -1;
  let clock = 0;
  const find = (finger: Finger) => centres.findIndex((c) => Math.hypot(finger.x - c.x, finger.y - c.y) <= bump * 1.2);
  const press = (index: number) => {
    pressed[index] = !pressed[index];
    pressedAt[index] = clock;
    // Each column has its own note; popping back out sounds a little higher than pressing in.
    feedback.tap(0.15 + 0.5 * ((index % columns) / Math.max(1, columns - 1)) + (pressed[index] ? 0 : 0.25), "pop", 0.8);
  };
  return {
    layout(rect) {
      columns = rect.w > rect.h * 1.25 ? 4 : 3;
      const rows = rect.w > rect.h * 1.25 ? 2 : rect.h > rect.w * 1.25 ? 4 : 3;
      const pitch = Math.min(rect.w / columns, rect.h / rows);
      bump = pitch * 0.4;
      pad = { x: rect.x + (rect.w - pitch * columns) / 2, y: rect.y + (rect.h - pitch * rows) / 2, w: pitch * columns, h: pitch * rows };
      centres = [];
      for (let row = 0; row < rows; row++) {
        for (let column = 0; column < columns; column++) {
          centres.push({ x: pad.x + (column + 0.5) * pitch, y: pad.y + (row + 0.5) * pitch });
        }
      }
      // A different shape of pad after a rotation starts with every bump out.
      if (pressed.length !== centres.length) {
        pressed = centres.map(() => false);
        depth = centres.map(() => 0);
        pressedAt = centres.map(() => 0);
      }
    },
    touchStart(finger) {
      if (!inside(pad, finger)) return false;
      held = true;
      over = find(finger);
      if (over >= 0) press(over);
      return true;
    },
    touchEnd() {
      held = false;
      over = -1;
    },
    update(dt, now, finger) {
      clock = now;
      if (held && finger) {
        const index = find(finger);
        if (index !== over) {
          over = index;
          if (index >= 0) press(index);
        }
      }
      for (let i = 0; i < centres.length; i++) {
        if (pressed[i] && over !== i && now - pressedAt[i] > BUMP_REST) pressed[i] = false;
        depth[i] += ((pressed[i] ? 1 : 0) - depth[i]) * ease(pressed[i] ? 30 : 6, dt);
      }
    },
    draw(ctx, desk) {
      ctx.fillStyle = rgba(METAL, 0.45);
      ctx.beginPath();
      ctx.roundRect(pad.x, pad.y, pad.w, pad.h, bump * 0.7);
      ctx.fill();
      centres.forEach((c, i) => {
        const d = depth[i];
        const color = (Math.floor(i / columns) + (i % columns)) % 2 === 0 ? desk.color : desk.accent;
        // Out, a bump is a bright dome; in, it's a dark dimple with a coloured rim.
        ctx.fillStyle = rgba(mix(color, desk.ground, d * 0.78), 1);
        ctx.beginPath();
        ctx.arc(c.x, c.y, bump * lerp(1, 0.9, d), 0, TAU);
        ctx.fill();
        ctx.strokeStyle = rgba(color, 0.7 * d);
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.fillStyle = `rgba(255,255,255,${0.3 * (1 - d)})`;
        ctx.beginPath();
        ctx.arc(c.x - bump * 0.3, c.y - bump * 0.32, bump * 0.26, 0, TAU);
        ctx.fill();
      });
    },
  };
}

/** A thumbstick: push it any way until it stops at the rim, then let go and watch it spring back to the middle. */
export function joystick(feedback: Feedback): Widget {
  let cx = 0;
  let cy = 0;
  let reach = 10;
  let cap = 10;
  // How far the stick leans, as a fraction of its reach (the rim is a length of 1).
  let x = 0;
  let y = 0;
  let vx = 0;
  let vy = 0;
  let held = false;
  let atRim = false;
  let grabX = 0;
  let grabY = 0;
  return {
    layout(rect) {
      cx = rect.x + rect.w / 2;
      cy = rect.y + rect.h / 2;
      reach = Math.min(rect.w, rect.h) * 0.24;
      cap = reach * 0.7;
    },
    touchStart(finger) {
      if (Math.hypot(finger.x - cx, finger.y - cy) > reach + cap) return false;
      held = true;
      // Touching the cap holds it where it is; touching the base brings the cap to the finger.
      const onCap = Math.hypot(finger.x - (cx + x * reach), finger.y - (cy + y * reach)) < cap;
      grabX = onCap ? cx + x * reach - finger.x : 0;
      grabY = onCap ? cy + y * reach - finger.y : 0;
      feedback.tap(0.4, "tick");
      return true;
    },
    touchEnd() {
      held = false;
      atRim = false;
      const lean = Math.hypot(x, y);
      // The further it was pushed, the bigger the twang.
      if (lean > 0.25) feedback.tap(0.55, "boing", lean);
    },
    update(dt, _now, finger, desk) {
      if (held && finger) {
        let tx = (finger.x + grabX - cx) / reach;
        let ty = (finger.y + grabY - cy) / reach;
        const lean = Math.hypot(tx, ty);
        if (lean > 1) {
          tx /= lean;
          ty /= lean;
        }
        // A soft stop as the stick meets the rim.
        if (lean >= 1 && !atRim) feedback.tap(0.2, "knock", 0.6);
        atRim = lean >= 1;
        if (dt > 0) {
          vx += (((tx - x) / dt) * desk.response - vx) * ease(18, dt);
          vy += (((ty - y) / dt) * desk.response - vy) * ease(18, dt);
        }
        x = tx;
        y = ty;
        return;
      }
      // A damped spring back to the middle: it overshoots and wobbles, less with more resistance.
      const settle = Math.exp(-(2.2 + desk.resistance * 1.8) * dt);
      vx = (vx - x * 420 * desk.response * dt) * settle;
      vy = (vy - y * 420 * desk.response * dt) * settle;
      x = clamp(x + vx * dt, -1, 1);
      y = clamp(y + vy * dt, -1, 1);
    },
    draw(ctx, desk) {
      ctx.fillStyle = rgba(METAL, 0.5);
      ctx.beginPath();
      ctx.arc(cx, cy, reach + cap * 0.75, 0, TAU);
      ctx.fill();
      ctx.strokeStyle = rgba(METAL, 1);
      ctx.lineWidth = 4;
      ctx.stroke();
      const sx = cx + x * reach;
      const sy = cy + y * reach;
      ctx.lineCap = "round";
      ctx.lineWidth = cap * 0.55;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(sx, sy);
      ctx.stroke();
      ball(ctx, sx, sy, cap, desk.accent);
    },
  };
}

/** Five hanging balls in a row: lift one at the end and let go, and the knock passes down the line. */
export function cradle(feedback: Feedback, seed: number): Widget {
  const COUNT = 5;
  const angle = new Array<number>(COUNT).fill(0);
  const speed = new Array<number>(COUNT).fill(0);
  let firstPivot = 0;
  let top = 0;
  let r = 10;
  let length = 100;
  let held = -1;
  let soundUntil = 0;
  const pivot = (i: number) => firstPivot + i * r * 2;
  return {
    layout(rect) {
      r = Math.min(rect.w / (COUNT * 2 + 2.5), rect.h * 0.1);
      length = Math.min(rect.h * 0.6, rect.w * 0.95);
      top = rect.y + rect.h / 2 - (length + r) / 2;
      firstPivot = rect.x + rect.w / 2 - (COUNT - 1) * r;
    },
    touchStart(finger) {
      let nearest = -1;
      // The balls are small, so a finger near one is close enough.
      let nearestDistance = Math.max(r * 2.6, 30);
      for (let i = 0; i < COUNT; i++) {
        const d = Math.hypot(finger.x - (pivot(i) + Math.sin(angle[i]) * length), finger.y - (top + Math.cos(angle[i]) * length));
        if (d < nearestDistance) {
          nearest = i;
          nearestDistance = d;
        }
      }
      if (nearest < 0) return false;
      held = nearest;
      feedback.tap(0.5, "knock", 0.3);
      return true;
    },
    touchEnd() {
      held = -1;
    },
    update(dt, now, finger, desk) {
      const gravity = 2400 / Math.max(60, length);
      // Small steps, so a knock travels down the line ball by ball instead of being lost.
      const steps = 4;
      const h = dt / steps;
      for (let step = 0; step < steps && h > 0; step++) {
        for (let i = 0; i < COUNT; i++) {
          if (i === held && finger) {
            const target = clamp(Math.atan2(finger.x - pivot(i), Math.max(1, finger.y - top)), -1.3, 1.3);
            speed[i] += (((target - angle[i]) / h) * desk.response - speed[i]) * ease(18, h);
            speed[i] = clamp(speed[i], -12, 12);
            angle[i] = target;
            soundUntil = now + ECHO_SECONDS;
            continue;
          }
          // A faint push on the end ball keeps the row from ever hanging completely dead.
          const breath = i === 0 ? Math.sin(now * 1.3 + seed) * 0.3 * desk.idle : 0;
          speed[i] += (-gravity * Math.sin(angle[i]) + breath) * h;
          speed[i] *= Math.exp(-desk.resistance * 0.09 * h);
          angle[i] = clamp(angle[i] + speed[i] * h, -1.4, 1.4);
        }
        // Neighbours can't pass through each other: where two meet, they swap speeds.
        for (let pass = 0; pass < COUNT; pass++) {
          for (let a = 0; a < COUNT - 1; a++) {
            const b = a + 1;
            if (angle[a] <= angle[b]) continue;
            const closing = speed[a] - speed[b];
            if (a === held || b === held) {
              // The ball in the hand doesn't give way: it carries its neighbour along.
              const [fixed, loose] = a === held ? [a, b] : [b, a];
              angle[loose] = angle[fixed];
              if (closing > 0) speed[loose] = speed[fixed];
              continue;
            }
            const middle = (angle[a] + angle[b]) / 2;
            angle[a] = middle;
            angle[b] = middle;
            if (closing <= 0) continue;
            [speed[a], speed[b]] = [speed[b] * 0.99, speed[a] * 0.99];
            const left = soundUntil - now;
            if (closing > 0.7 && left > 0) feedback.tap(0.6, "knock", Math.min(1, closing / 5) * Math.min(1, left / 2));
          }
        }
      }
    },
    draw(ctx, desk) {
      ctx.strokeStyle = rgba(METAL, 1);
      ctx.lineCap = "round";
      ctx.lineWidth = 6;
      ctx.beginPath();
      ctx.moveTo(pivot(0) - r * 2, top);
      ctx.lineTo(pivot(COUNT - 1) + r * 2, top);
      ctx.stroke();
      ctx.lineWidth = 2;
      for (let i = 0; i < COUNT; i++) {
        ctx.beginPath();
        ctx.moveTo(pivot(i), top);
        ctx.lineTo(pivot(i) + Math.sin(angle[i]) * length, top + Math.cos(angle[i]) * length);
        ctx.stroke();
      }
      for (let i = 0; i < COUNT; i++) {
        const ends = i === 0 || i === COUNT - 1;
        ball(ctx, pivot(i) + Math.sin(angle[i]) * length, top + Math.cos(angle[i]) * length, r, ends ? desk.accent : desk.color);
      }
    },
  };
}

/** Teeth on each gear in the train, biggest first. */
const TEETH = [14, 9, 6];

/** Three meshed gears: turn any one and the others turn with it; flick it and the whole train coasts down. */
export function gears(feedback: Feedback, seed: number): Widget {
  let centres: { x: number; y: number }[] = [];
  /** Size of one tooth: a gear's radius is this times its number of teeth. */
  let unit = 1;
  /** Direction from each gear's centre to the next one's. */
  let line = 0;
  /** How far the big gear has turned; the others follow from it. */
  let turn = seed;
  let speed = 0;
  let held = -1;
  let lastFingerAngle = 0;
  let lastNotch = 0;
  let soundUntil = 0;
  /** How fast gear `k` turns compared with the big one. Neighbours turn opposite ways. */
  const ratio = (k: number) => (k % 2 === 0 ? 1 : -1) * (TEETH[0] / TEETH[k]);
  /** Each gear's angle, set so its teeth sit in the gaps of the gear before it. */
  const angles = () => {
    const out = [turn];
    for (let k = 1; k < TEETH.length; k++) {
      out.push(line + Math.PI - Math.PI / TEETH[k] - (TEETH[k - 1] / TEETH[k]) * (out[k - 1] - line));
    }
    return out;
  };
  return {
    layout(rect) {
      const wide = rect.w >= rect.h;
      const total = TEETH.reduce((sum, teeth) => sum + teeth * 2, 0) + 4;
      unit = Math.min((wide ? rect.w : rect.h) / total, (wide ? rect.h : rect.w) / (TEETH[0] * 2 + 4));
      line = wide ? 0 : Math.PI / 2;
      let along = -((total - 4) * unit) / 2;
      centres = TEETH.map((teeth) => {
        along += teeth * unit;
        const centre = {
          x: rect.x + rect.w / 2 + (wide ? along : 0),
          y: rect.y + rect.h / 2 + (wide ? 0 : along),
        };
        along += teeth * unit;
        return centre;
      });
    },
    touchStart(finger) {
      const index = centres.findIndex((c, k) => Math.hypot(finger.x - c.x, finger.y - c.y) <= (TEETH[k] + 2) * unit + 6);
      if (index < 0) return false;
      held = index;
      lastFingerAngle = Math.atan2(finger.y - centres[index].y, finger.x - centres[index].x);
      feedback.tap(0.7, "tick");
      return true;
    },
    touchEnd() {
      held = -1;
    },
    update(dt, now, finger, desk) {
      if (held >= 0 && finger) {
        const fingerAngle = Math.atan2(finger.y - centres[held].y, finger.x - centres[held].x);
        let delta = fingerAngle - lastFingerAngle;
        if (delta > Math.PI) delta -= TAU;
        if (delta < -Math.PI) delta += TAU;
        lastFingerAngle = fingerAngle;
        // Turning a small gear moves the big one less, just like the real thing.
        const moved = delta / ratio(held);
        turn += moved;
        if (dt > 0) speed += ((moved / dt) * desk.response - speed) * ease(18, dt);
        soundUntil = now + ECHO_SECONDS;
      } else {
        // Three gears rub more than one free wheel, so the train coasts down a little sooner.
        const idle = 0.08 * desk.idle * (speed < 0 ? -1 : 1);
        speed = idle + (speed - idle) * Math.exp(-dt / (desk.spinSeconds * 0.6));
        speed = clamp(speed, -20, 20);
        turn += speed * dt;
      }
      // A click for every tooth of the big gear that passes.
      const notch = Math.floor(turn / (TAU / TEETH[0]));
      if (notch === lastNotch) return;
      lastNotch = notch;
      const left = soundUntil - now;
      if (left > 0 && Math.abs(speed) > 0.4) feedback.tap(0.55, "tick", Math.min(1, Math.abs(speed) / 8) * Math.min(1, left / 2));
    },
    draw(ctx, desk) {
      const turned = angles();
      const colors = [desk.color, desk.accent, CAP];
      centres.forEach((c, k) => {
        const teeth = TEETH[k];
        const pitch = TAU / teeth;
        const root = (teeth - 1.7) * unit;
        const tip = (teeth + 1.5) * unit;
        ctx.fillStyle = rgba(colors[k], 1);
        ctx.beginPath();
        for (let tooth = 0; tooth < teeth; tooth++) {
          const a = turned[k] + tooth * pitch;
          // Each tooth is wide at its foot and narrow at its tip.
          for (const [radius, offset] of [[root, -0.3], [tip, -0.13], [tip, 0.13], [root, 0.3]] as const) {
            ctx.lineTo(c.x + Math.cos(a + offset * pitch) * radius, c.y + Math.sin(a + offset * pitch) * radius);
          }
        }
        ctx.closePath();
        ctx.fill();
        ctx.fillStyle = rgba(METAL, 1);
        ctx.beginPath();
        ctx.arc(c.x, c.y, teeth * unit * 0.34, 0, TAU);
        ctx.fill();
        // One marked spot on each gear, so the turning shows even at a glance.
        ctx.fillStyle = "rgba(255,255,255,0.35)";
        ctx.beginPath();
        ctx.arc(c.x + Math.cos(turned[k]) * root * 0.72, c.y + Math.sin(turned[k]) * root * 0.72, unit * 0.9, 0, TAU);
        ctx.fill();
      });
    },
  };
}
