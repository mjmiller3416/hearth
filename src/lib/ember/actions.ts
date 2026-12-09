import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { zonedFields } from "@/lib/calendar/dates";
import { resolveTimeZone, zonedWallToUtc } from "@/lib/calendar/recurrence";
import { getHousehold } from "@/lib/household";
import { emberConfigured } from "./auth";
import {
  bridgeOnline,
  cancelTurn,
  createTurn,
  getVoices,
  pushEvents,
  releaseAudio,
  setVoices,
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
      text: turn.text,
      wake: turn.wake,
      device: turn.device,
      speaker: turn.speaker,
      household: householdForBridge(),
      // Only a voice sample carries this: the bridge then learns instead of answering.
      ...(turn.voice ? { voice: turn.voice } : {}),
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
