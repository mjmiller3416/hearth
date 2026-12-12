import { toResponse } from "@/lib/action";
import { relayPlayed, relayStop } from "@/lib/ember/actions";
import { requireEmberBridge } from "@/lib/ember/auth";

// GET    /api/ember/bridge/relay/<id>?wait=<s> : wait for the screen to finish
//        playing a puck's turn (then the puck may listen for a reply).
// DELETE /api/ember/bridge/relay/<id> : stopped at the puck; the screen stops too.
// Contract: docs/ember-satellite.md.
export const dynamic = "force-dynamic";

export async function GET(req: Request, ctx: RouteContext<"/api/ember/bridge/relay/[id]">) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await relayPlayed(id, req));
}

export async function DELETE(req: Request, ctx: RouteContext<"/api/ember/bridge/relay/[id]">) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await relayStop(id));
}
