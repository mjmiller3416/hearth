import { emberConfigured } from "./auth";
import { fail, ok, type ActionResult } from "@/lib/action";
import { CHECK_MS, type FaceCheckStatus, type FaceReading, type FaceSeen, type FaceVerdict } from "./types";

// The camera check: can the wall's camera make out a face well enough to tell
// who is standing there? A first step towards the wall switching to that
// person's page by itself. The bridge (ember-bridge/ember_bridge/faces.py)
// does the looking on the home server; Hearth only says when a check is
// wanted and passes the numbers to the screens.
//
// Nothing looks until someone starts a check on a screen, and it stops by
// itself after CHECK_MS. What arrives here is numbers and a verdict per still
// (how big each face is, how sure, how bright, how sharp), never a picture and
// nothing about what a face looks like. It is held in this process's memory
// and gone at the next restart.

/** The bridge counts as watching while it has asked within this long (it long-polls for 25 s). */
const WATCHING_MS = 60_000;
/** The longest the bridge's long-poll is held. */
const MAX_WAIT_MS = 50_000;

const VERDICTS: readonly FaceVerdict[] = ["none", "far", "dark", "blurry", "good", "several", "unseen"];

interface FaceState {
  wantedUntil: number;
  bridgeAskedAt: number;
  waiters: Set<() => void>;
  reading: FaceReading | null;
  tally: FaceCheckStatus["tally"];
}

const g = globalThis as typeof globalThis & { __hearthFaces?: FaceState };
g.__hearthFaces ??= { wantedUntil: 0, bridgeAskedAt: 0, waiters: new Set(), reading: null, tally: null };
const state = g.__hearthFaces;

const running = () => Date.now() < state.wantedUntil;

function status(): FaceCheckStatus {
  const configured = emberConfigured();
  return {
    configured,
    watching: configured && Date.now() - state.bridgeAskedAt < WATCHING_MS,
    running: running(),
    until: running() ? new Date(state.wantedUntil).toISOString() : null,
    reading: state.reading,
    tally: state.tally,
  };
}

/** GET /api/ember/faces : the check's state, for the screens. */
export async function faceCheckStatus(): Promise<ActionResult> {
  return ok(status());
}

/** POST /api/ember/faces : `{action: "start" | "stop"}` from a screen. */
export async function controlFaceCheck(input: unknown): Promise<ActionResult> {
  if (!emberConfigured()) return fail("The assistant isn't set up.", 404);
  const action = input && typeof input === "object" ? (input as Record<string, unknown>).action : null;
  if (action === "stop") {
    state.wantedUntil = 0;
    return ok(status());
  }
  if (action !== "start") return fail("Say start or stop.", 400);
  if (!status().watching) return fail("The home server isn't watching the camera right now.", 503);
  if (!running()) {
    state.reading = null;
    state.tally = { looks: 0, withFace: 0, good: 0, best: null };
  }
  state.wantedUntil = Date.now() + CHECK_MS;
  for (const wake of [...state.waiters]) wake();
  return ok(status());
}

/**
 * GET /api/ember/bridge/faces?wait=25 : the bridge waits for a check to be
 * wanted. Answers `{wanted: true}` at once while one is, otherwise when one is
 * started or after `wait` seconds with `{wanted: false}`. Each call is also
 * how the screens know the bridge is watching.
 */
export async function waitForFaceCheck(waitSeconds: number, signal: AbortSignal): Promise<ActionResult> {
  state.bridgeAskedAt = Date.now();
  if (!running()) {
    const waitMs = Math.min(MAX_WAIT_MS, Math.max(1000, waitSeconds * 1000));
    await new Promise<void>((resolve) => {
      const done = () => {
        clearTimeout(timer);
        state.waiters.delete(done);
        signal.removeEventListener("abort", done);
        resolve();
      };
      const timer = setTimeout(done, waitMs);
      state.waiters.add(done);
      signal.addEventListener("abort", done, { once: true });
    });
    state.bridgeAskedAt = Date.now();
  }
  return ok({ wanted: running(), until: running() ? new Date(state.wantedUntil).toISOString() : null });
}

const num = (v: unknown, max: number, digits = 0): number | null => {
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0) return null;
  const f = 10 ** digits;
  return Math.round(Math.min(v, max) * f) / f;
};
const verdictOf = (v: unknown): FaceVerdict | null =>
  typeof v === "string" && (VERDICTS as readonly string[]).includes(v) ? (v as FaceVerdict) : null;

/**
 * POST /api/ember/bridge/faces : one still's numbers from the bridge. Only the
 * known fields are kept (anything else, a picture included, is dropped).
 * Answers whether the check is still wanted.
 */
export async function receiveFaceReading(input: unknown): Promise<ActionResult> {
  if (!input || typeof input !== "object") return fail("Send the reading as JSON.", 400);
  state.bridgeAskedAt = Date.now();
  if (!running()) return ok({ wanted: false });
  const body = input as Record<string, unknown>;
  const verdict = verdictOf(body.verdict);
  if (!verdict) return fail("A reading needs a verdict.", 400);
  const faces: FaceSeen[] = [];
  for (const raw of Array.isArray(body.faces) ? body.faces.slice(0, 8) : []) {
    if (!raw || typeof raw !== "object") continue;
    const f = raw as Record<string, unknown>;
    const size = num(f.size, 1, 3);
    const v = verdictOf(f.verdict);
    if (size === null || !v) continue;
    faces.push({ size, score: num(f.score, 1, 2) ?? 0, light: num(f.light, 255) ?? 0, sharp: num(f.sharp, 100_000) ?? 0, verdict: v });
  }
  state.reading = { at: new Date().toISOString(), verdict, light: num(body.light, 255), faces };
  const tally = (state.tally ??= { looks: 0, withFace: 0, good: 0, best: null });
  if (verdict !== "unseen") {
    tally.looks++;
    if (faces.length) tally.withFace++;
    if (faces.some((f) => f.verdict === "good")) tally.good++;
    for (const f of faces) tally.best = Math.max(tally.best ?? 0, f.size);
  }
  return ok({ wanted: true });
}
