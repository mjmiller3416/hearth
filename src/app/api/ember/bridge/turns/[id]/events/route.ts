import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { receiveEvents } from "@/lib/ember/actions";
import { requireEmberBridge } from "@/lib/ember/auth";

// POST /api/ember/bridge/turns/<id>/events : the bridge sends pieces of
// Ember's reply (what it heard, words, speech, the end). Answers
// { cancelled } so the bridge stops when the person has. Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function POST(req: Request, ctx: RouteContext<"/api/ember/bridge/turns/[id]/events">) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const { id } = await ctx.params;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the events as JSON.", 400));
  return toResponse(await receiveEvents(id, body));
}
