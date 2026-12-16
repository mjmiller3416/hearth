import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { describeTools, runTool } from "@/lib/ember/tools";

// GET  /api/ember/bridge/tools : the Hearth tools Ember may use.
// POST /api/ember/bridge/tools : run one ({ turn_id, name, arguments, speaker? }).
// `speaker` is the member key the bridge recognised by voice (only music reads it).
// A tool's refusal comes back 200 with ok:false: it is an answer for Claude to
// read, not a failed request. Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  return Response.json({ tools: describeTools() }, { headers: { "cache-control": "no-store" } });
}

export async function POST(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON || !body || typeof body !== "object") return toResponse(fail("Send the tool call as JSON.", 400));
  const call = body as { name?: unknown; arguments?: unknown; turn_id?: unknown; speaker?: unknown };
  if (typeof call.name !== "string") return toResponse(fail("Name the tool.", 400));
  const speaker = typeof call.speaker === "string" && call.speaker.length <= 40 ? call.speaker : null;
  const outcome = await runTool(call.name, call.arguments, typeof call.turn_id === "string" ? call.turn_id : null, speaker);
  if (!outcome.found) return toResponse(fail(`There is no tool called ${call.name}.`, 404));
  return Response.json(
    outcome.ok
      ? { ok: true, status: outcome.status, result: outcome.result }
      : { ok: false, status: outcome.status, error: outcome.error },
  );
}
