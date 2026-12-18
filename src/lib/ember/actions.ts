import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { zonedFields } from "@/lib/calendar/dates";
import { resolveTimeZone, zonedWallToUtc } from "@/lib/calendar/recurrence";
import { lightsChangedElsewhere } from "@/lib/govee/actions";
import { getHousehold } from "@/lib/household";
import { emberConfigured } from "./auth";
import { noteChanged } from "./changes";
import {
  announceTurn,
  bridgeOnline,
  cancelTurn,
  createTurn,
  getTurn,
  getVoices,
  markPlayed,
  pushEvents,
  relayScreens,
  relayTurn,
  releaseAudio,
  setVoices,
  tellRelay,
  whenPlayed,
  type RelayMessage,
  type Turn,
  type TurnSpeaker,
  type VoicesSummary,
} from "./hub";
import { WAKE_WORD, type EmberEvent, type EmberStatus, type MemberVoice, type VoicesStatus } from "./types";

// Ember's actions: what the routes under /api/ember do. SERVER-ONLY.
// The contract with the bridge is docs/ember.md.

/** The longest recording a screen may send: 30 s of 16 kHz 16-bit mono, plus its header. */
const MAX_AUDIO_BYTES = 30 * 32_000 + 4096;
const MAX_TEXT = 400;
/** The most speech one event may carry (64 KB of PCM, as base64). */
const MAX_AUDIO_B64 = 90_000;
const DEVICES = new Set(["wall", "phone", "personal"]);

/**
 * POST /api/ember/bridge/changed : `{ areas: ["lights"] }`. The bridge changed
 * something WITHOUT one of Hearth's tools, so Hearth can't know: today only
 * the lights, which it works through Govee itself. Hearth reads them again and
 * then every screen hears of it with its next timers poll. Answers at once;
 * the read takes a few seconds.
 */
export async function changedByBridge(input: unknown): Promise<ActionResult> {
  if (!emberConfigured()) return fail("Ember isn't set up.", 404);
  const areas = (input as { areas?: unknown } | null)?.areas;
  if (!Array.isArray(areas) || areas.length === 0 || !areas.every((a) => a === "lights")) {
    return fail("`areas` must be a list of: lights.", 400);
  }
  void lightsChangedElsewhere()
    .then(() => noteChanged(["lights"]))
    .catch((err) => console.error("[ember] lights changed by the bridge, but the read failed:", err instanceof Error ? err.message : err));
  return noContent();
}

/** GET /api/ember/status */
export async function emberStatus(): Promise<ActionResult> {
  const configured = emberConfigured();
  return ok({ configured, online: configured && bridgeOnline(), wake_word: WAKE_WORD } satisfies EmberStatus);
}

/** Who the screen says is asking, checked against the household. */
function speakerFor(key: unknown): TurnSpeaker | null {
  if (typeof key !== "string" || !key) return null;
  const member = getHousehold().members.find((m) => m.key === key);
  return member ? { key: member.key, name: member.name, role: member.role } : null;
}

const isWav = (bytes: Buffer) =>
  bytes.length > 44 && bytes.toString("latin1", 0, 4) === "RIFF" && bytes.toString("latin1", 8, 12) === "WAVE";

/** POST /api/ember/turns : a screen asks something, by voice (audio/wav) or typed (JSON). */
export async function startTurn(req: Request): Promise<ActionResult> {
  if (!emberConfigured()) return fail("Ember isn't set up.", 404);
  const type = (req.headers.get("content-type") ?? "").toLowerCase();
  const params = new URL(req.url).searchParams;

  let created;
  if (type.startsWith("audio/")) {
    const length = Number(req.headers.get("content-length") ?? "0");
    if (length > MAX_AUDIO_BYTES) return fail("That was too long for me to follow.", 413);
    const bytes = Buffer.from(await req.arrayBuffer());
    if (bytes.length > MAX_AUDIO_BYTES) return fail("That was too long for me to follow.", 413);
    if (!isWav(bytes)) return fail("Send the recording as a WAV file.", 415);
    const device = params.get("device") ?? "";
    created = createTurn({
      kind: "audio",
      audio: bytes,
      text: null,
      wake: params.get("wake") === "1",
      device: DEVICES.has(device) ? device : "personal",
      speaker: speakerFor(params.get("speaker")),
      conversation: params.get("conversation"),
    });
  } else {
    let body: Record<string, unknown>;
    try {
      body = (await req.json()) as Record<string, unknown>;
    } catch {
      return fail("Send a recording (audio/wav) or JSON with `text`.", 400);
    }
    const text = typeof body?.text === "string" ? body.text.replace(/\s+/g, " ").trim() : "";
    if (!text) return fail("Say or type something first.", 400);
    if (text.length > MAX_TEXT) return fail("That's a lot at once. Try a shorter question.", 413);
    const device = typeof body.device === "string" ? body.device : "";
    created = createTurn({
      kind: "text",
      audio: null,
      text,
      wake: false,
      device: DEVICES.has(device) ? device : "personal",
      speaker: speakerFor(body.speaker),
      conversation: typeof body.conversation === "string" ? body.conversation : null,
    });
  }
  if (!created.ok) return fail(created.error, created.status);
  return ok({ id: created.turn.id, conversation: created.turn.conversation }, 201);
}

// ── Voices (who is speaking; docs/ember.md "Voices") ─────────────────────────
// A sample travels to the home server as a turn with a `voice` field; the bridge
// learns it there and keeps it there. Hearth holds the recording only until the
// bridge takes it, and knows only the counts the bridge reports back.

const VOICE_PURPOSES = new Set(["sentence", "wake"]);

/** POST /api/ember/voices/samples?member=&purpose= : one recording for a person's voice. */
export async function startVoiceSample(req: Request): Promise<ActionResult> {
  if (!emberConfigured()) return fail("Ember isn't set up.", 404);
  const params = new URL(req.url).searchParams;
  const member = speakerFor(params.get("member"));
  if (!member) return fail("Choose who is recording.", 400);
  const purpose = params.get("purpose") ?? "";
  if (!VOICE_PURPOSES.has(purpose)) return fail("purpose must be sentence or wake.", 400);
  if (!(req.headers.get("content-type") ?? "").toLowerCase().startsWith("audio/")) {
    return fail("Send the recording as a WAV file.", 415);
  }
  const length = Number(req.headers.get("content-length") ?? "0");
  if (length > MAX_AUDIO_BYTES) return fail("That was too long. Read just the sentence.", 413);
  const bytes = Buffer.from(await req.arrayBuffer());
  if (bytes.length > MAX_AUDIO_BYTES) return fail("That was too long. Read just the sentence.", 413);
  if (!isWav(bytes)) return fail("Send the recording as a WAV file.", 415);
  const created = createTurn({
    kind: "audio",
    audio: bytes,
    text: null,
    wake: false,
    device: "personal",
    speaker: null,
    conversation: null,
    voice: { member: member.key, purpose: purpose as "sentence" | "wake" },
  });
  if (!created.ok) return fail(created.error, created.status);
  return ok({ id: created.turn.id }, 201);
}

/** DELETE /api/ember/voices/<member> : forget a person's voice (everything kept on the home server). */
export async function forgetVoice(key: string): Promise<ActionResult> {
  if (!emberConfigured()) return fail("Ember isn't set up.", 404);
  const member = speakerFor(key);
  if (!member) return fail("No such person.", 404);
  const created = createTurn({
    kind: "text",
    audio: null,
    text: null,
    wake: false,
    device: "personal",
    speaker: null,
    conversation: null,
    voice: { member: member.key, purpose: "forget" },
  });
  if (!created.ok) return fail(created.error, created.status);
  return ok({ id: created.turn.id }, 201);
}

/** GET /api/ember/voices : every household member, with what the home server last said about their voice. */
export async function voicesStatus(): Promise<ActionResult> {
  const configured = emberConfigured();
  const summary = getVoices();
  const members: MemberVoice[] = getHousehold().members.map((m) => {
    const known = summary?.members[m.key];
    return {
      key: m.key,
      name: m.name,
      role: m.role,
      sentences: known?.sentences ?? 0,
      wake: known?.wake ?? 0,
      ready: known?.ready ?? false,
      updated: known?.updated ?? null,
    };
  });
  return ok({
    configured,
    online: configured && bridgeOnline(),
    available: summary?.available ?? false,
    known: summary !== null,
    readyAt: summary?.readyAt ?? 6,
    members,
  } satisfies VoicesStatus);
}

const count = (value: unknown, max: number): number =>
  typeof value === "number" && Number.isFinite(value) ? Math.max(0, Math.min(max, Math.floor(value))) : 0;

/** POST /api/ember/bridge/voices : the bridge says who has taught it their voice. Counts only. */
export async function receiveVoices(input: unknown): Promise<ActionResult> {
  if (!input || typeof input !== "object") return fail("Send the voices summary as JSON.", 400);
  const body = input as Record<string, unknown>;
  const keys = new Set(getHousehold().members.map((m) => m.key));
  const members: VoicesSummary["members"] = {};
  const given = body.members && typeof body.members === "object" ? (body.members as Record<string, unknown>) : {};
  for (const [key, raw] of Object.entries(given)) {
    // Only household members, and only the fields Settings shows: nothing else is kept.
    if (!keys.has(key) || !raw || typeof raw !== "object") continue;
    const entry = raw as Record<string, unknown>;
    members[key] = {
      sentences: count(entry.sentences, 1000),
      wake: count(entry.wake, 1000),
      ready: entry.ready === true,
      updated: typeof entry.updated === "string" && !Number.isNaN(Date.parse(entry.updated)) ? entry.updated.slice(0, 40) : null,
    };
  }
  setVoices({ available: body.available === true, readyAt: count(body.ready_at, 100) || 6, members });
  return noContent();
}

/** DELETE /api/ember/turns/<id> : the person stopped it. */
export async function stopTurn(id: string): Promise<ActionResult> {
  cancelTurn(id);
  return noContent();
}

/** The household's clock as an ISO time with its offset, e.g. 2026-12-08T18:42:10-05:00. */
function localIso(now: Date, tz: string): string {
  const f = zonedFields(now, tz);
  const pad = (n: number, w = 2) => String(n).padStart(w, "0");
  // The offset is the gap between the wall clock read as UTC and the real instant.
  const asUtc = Date.UTC(f.y, f.m - 1, f.d, f.h, f.mi, f.s);
  const offsetMin = Math.round((asUtc - Math.floor(now.getTime() / 1000) * 1000) / 60_000);
  // Guard a zone the runtime can't resolve: zonedWallToUtc must agree, or fall back to Z.
  const back = zonedWallToUtc(f.y, f.m - 1, f.d, f.h, f.mi, f.s, tz).getTime();
  if (Math.abs(back - now.getTime()) > 60 * 60_000) return now.toISOString();
  const sign = offsetMin < 0 ? "-" : "+";
  const abs = Math.abs(offsetMin);
  return `${pad(f.y, 4)}-${pad(f.m)}-${pad(f.d)}T${pad(f.h)}:${pad(f.mi)}:${pad(f.s)}${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

/**
 * The household as the bridge is told it: the family's time zone, the time
 * there now, and who lives here. It rides in every turn, and the bridge can
 * read it by itself for a turn the hub never saw (one that began at a Voice
 * PE puck, docs/ember-satellite.md).
 */
export function householdForBridge() {
  const tz = resolveTimeZone();
  return {
    timezone: tz,
    now: localIso(new Date(), tz),
    members: getHousehold().members.map((m) => ({ key: m.key, name: m.name, role: m.role })),
  };
}

/** A turn as the bridge receives it (docs/ember.md). Hands over the recording once. */
export function turnForBridge(turn: Turn) {
  const body = {
    turn: {
      id: turn.id,
      conversation: turn.conversation,
      kind: turn.kind,
      audio_b64: turn.audio ? turn.audio.toString("base64") : null,
      // A puck's turn: the recording the bridge kept, which it looks up itself.
      ...(turn.recordingId ? { recording_id: turn.recordingId } : {}),
      text: turn.text,
      wake: turn.wake,
      device: turn.device,
      speaker: turn.speaker,
      household: householdForBridge(),
      // Only a voice sample carries this: the bridge then learns instead of answering.
      ...(turn.voice ? { voice: turn.voice } : {}),
      // Only a puck's turn heard by the home server: `named` or `open`.
      ...(turn.heard ? { heard: turn.heard } : {}),
      // Only a message from Mission Control: said as it is, Claude not asked.
      ...(turn.announce ? { announce: turn.announce } : {}),
    },
  };
  releaseAudio(turn);
  return body;
}

const short = (value: unknown, max: number): string | null =>
  typeof value === "string" && value.trim() ? value.slice(0, max) : null;

/** One event from the bridge, kept only if it is one Hearth knows, with only the fields it knows. */
function parseEvent(input: unknown): EmberEvent | null {
  if (!input || typeof input !== "object") return null;
  const e = input as Record<string, unknown>;
  switch (e.type) {
    case "heard": {
      const text = short(e.text, 600);
      return text ? { type: "heard", text } : null;
    }
    case "ignored":
      return { type: "ignored" };
    case "speaker": {
      // Only someone who lives here, under the name Hearth has for them.
      const member = getHousehold().members.find((m) => m.key === e.key);
      return member ? { type: "speaker", key: member.key, name: member.name } : null;
    }
    case "thinking": {
      const label = short(e.label, 80);
      return label ? { type: "thinking", label } : null;
    }
    case "say": {
      // Not trimmed: the pieces are joined as sent, spaces and all.
      return typeof e.text === "string" && e.text ? { type: "say", text: e.text.slice(0, 2000) } : null;
    }
    case "audio": {
      const rate = typeof e.rate === "number" && e.rate >= 8000 && e.rate <= 48000 ? Math.round(e.rate) : 0;
      const b64 = typeof e.b64 === "string" && e.b64.length <= MAX_AUDIO_B64 && /^[A-Za-z0-9+/]*={0,2}$/.test(e.b64) ? e.b64 : "";
      return rate && b64 ? { type: "audio", rate, b64 } : null;
    }
    case "done":
      return { type: "done", spoken: e.spoken === true, expects_reply: e.expects_reply === true };
    case "error":
      return { type: "error", message: short(e.message, 200) ?? "Something went wrong." };
    default:
      return null;
  }
}

/** POST /api/ember/bridge/turns/<id>/events : the bridge sends pieces of the reply. */
export async function receiveEvents(id: string, input: unknown): Promise<ActionResult> {
  const list = (input as { events?: unknown } | null)?.events;
  if (!Array.isArray(list)) return fail("Send { events: [...] }.", 400);
  const events = list.slice(0, 200).map(parseEvent).filter((e): e is EmberEvent => e !== null);
  const outcome = pushEvents(id, events);
  if (!outcome) return fail("No such turn.", 404);
  return ok(outcome);
}

// ── Speaking for a puck (docs/ember-satellite.md, "Speaking on a screen") ──
// A Voice PE puck hears; the wall shows and speaks. The bridge tells the hub
// when the puck heard the name and hands over the recording; the wall, which
// keeps GET /api/ember/relay open, follows the turn as if it had asked, and
// says when it has finished playing so the puck can listen for a reply.

/** The longest the bridge may wait in one call for a screen to finish playing. */
const MAX_PLAYED_WAIT_S = 120;

/** A recording the bridge kept on the home server (`ember_bridge.turn.RecordingShelf`). */
const RECORDING_ID = /^r_[0-9a-f]{24}$/;

/**
 * POST /api/ember/bridge/relay?device=wall : about a puck's run, for the
 * screens of that kind. JSON `{ event: "wake" | "idle" }` passes the moment on
 * (answer: how many screens heard it). JSON `{ recording, conversation?,
 * speaker?, heard? }` is the question: it becomes a turn those screens follow,
 * or 409 when none is listening (the puck then answers by itself). `recording`
 * is the id of the recording the bridge KEPT: what the puck heard never comes
 * to Hearth (2026-12-14, Mitchell: nothing from the always-on microphone on a
 * public host), and a WAV body is refused. `heard` is `named` (the recording
 * opens with her name) or `open` (said in the listening after an answer; it
 * may not be for her).
 */
export async function relayFromPuck(req: Request): Promise<ActionResult> {
  if (!emberConfigured()) return fail("Ember isn't set up.", 404);
  const params = new URL(req.url).searchParams;
  const device = params.get("device") ?? "";
  if (!DEVICES.has(device)) return fail("`device` must be wall, phone or personal.", 400);
  const type = (req.headers.get("content-type") ?? "").toLowerCase();
  if (type.startsWith("audio/")) {
    return fail("A puck's recording stays on the home server: send `recording`, its id.", 415);
  }
  let body: Record<string, unknown> | null;
  try {
    body = (await req.json()) as Record<string, unknown> | null;
  } catch {
    return fail("Send JSON with `event` or `recording`.", 400);
  }
  if (body && "recording" in body) {
    const recording = body.recording;
    if (typeof recording !== "string" || !RECORDING_ID.test(recording)) return fail("`recording` must be a recording's id.", 400);
    const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
    const heard = body.heard;
    const created = relayTurn({
      recordingId: recording,
      device,
      conversation: text(body.conversation),
      speaker: speakerFor(text(body.speaker)),
      heard: heard === "named" || heard === "open" ? heard : null,
    });
    if (!created.ok) return fail(created.error, created.status);
    return ok({ id: created.turn.id, conversation: created.turn.conversation, screens: relayScreens(device) }, 201);
  }
  const event = body?.event;
  if (event !== "wake" && event !== "idle") return fail("`event` must be wake or idle.", 400);
  // `sound`: the screen plays the "heard you" sound, so it comes from the room's speaker
  // and not from the puck's own.
  // `one_volume`: the bridge moves this screen's own volume for "louder" and for the puck's
  // dial, so the screen's music player keeps to its usual level (lib/spotify/screenSpeaker).
  const message: RelayMessage =
    event === "wake"
      ? { type: "wake", ...(body?.sound === true ? { sound: true } : {}), ...(body?.one_volume === true ? { oneVolume: true } : {}) }
      : { type: event };
  return ok({ screens: tellRelay(device, message) });
}

/** The longest message Mission Control may have the wall say. */
export const ANNOUNCE_MAX_CHARS = 300;

/**
 * POST /api/office/say : Mission Control has Penelope say a message on the
 * wall (spec D14 amendment, 2026-12-18). `{ text }`, one line, 1 to
 * `ANNOUNCE_MAX_CHARS` characters; it is said word for word and never reaches
 * Claude, so it can't be taken as a request. The text is never logged.
 */
export async function sayOnWall(body: unknown): Promise<ActionResult> {
  if (!emberConfigured()) return fail("Penelope isn't set up.", 404);
  const raw = body && typeof body === "object" ? (body as Record<string, unknown>).text : undefined;
  if (typeof raw !== "string") return fail("Send `text`, the message to say.", 400);
  // One line: control characters and runs of space become one space.
  const text = raw.replace(/[\u0000-\u001f\u007f\s]+/g, " ").trim();
  if (!text) return fail("The message is empty.", 400);
  if (text.length > ANNOUNCE_MAX_CHARS) return fail(`Keep it to ${ANNOUNCE_MAX_CHARS} characters.`, 400);
  const created = announceTurn({ text, device: "wall" });
  if (!created.ok) return fail(created.error, created.status);
  console.info(`[ember] message from Mission Control for the wall: ${text.length} chars, ${relayScreens("wall")} screen(s)`);
  return ok({ ok: true, screens: relayScreens("wall") });
}

/**
 * GET /api/ember/bridge/relay/<id>?wait=<s> : wait for the screen to finish
 * playing a relayed turn. `{ played: true, expects_reply }` once it has;
 * `{ played: false, ended: true }` when the turn ended with nothing to play;
 * `{ played: false, ended: false }` when the wait ran out.
 */
export async function relayPlayed(id: string, req: Request): Promise<ActionResult> {
  const wait = Math.min(MAX_PLAYED_WAIT_S, Math.max(1, Number(new URL(req.url).searchParams.get("wait")) || 30));
  if (!getTurn(id)?.relayed) return fail("No such turn.", 404);
  const result = await whenPlayed(id, wait * 1000, req.signal);
  if (result === "ended") return ok({ played: false, ended: true });
  if (!result) return ok({ played: false, ended: false });
  return ok({ played: true, expects_reply: result.expectsReply });
}

/** DELETE /api/ember/bridge/relay/<id> : the person stopped it at the puck; the screen stops too. */
export async function relayStop(id: string): Promise<ActionResult> {
  const turn = getTurn(id);
  if (!turn?.relayed) return fail("No such turn.", 404);
  cancelTurn(id);
  tellRelay(turn.device, { type: "stop", id });
  return noContent();
}

/** POST /api/ember/turns/<id>/played : the screen has finished saying a puck's turn (`{ expects_reply }`). */
export async function turnPlayed(id: string, input: unknown): Promise<ActionResult> {
  const expectsReply = (input as { expects_reply?: unknown } | null)?.expects_reply === true;
  return markPlayed(id, expectsReply) ? noContent() : fail("No such turn.", 404);
}
