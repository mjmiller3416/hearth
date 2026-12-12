import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { turnPlayed } from "@/lib/ember/actions";

// POST /api/ember/turns/<id>/played : the screen has finished saying the reply
// to a question a Voice PE puck heard ({ expects_reply }), so the puck can
// listen for the answer. Contract: docs/ember-satellite.md.
export const dynamic = "force-dynamic";

export async function POST(req: Request, ctx: RouteContext<"/api/ember/turns/[id]/played">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { id } = await ctx.params;
  const body: unknown = await req.json().catch(() => null);
  return toResponse(await turnPlayed(id, body));
}
