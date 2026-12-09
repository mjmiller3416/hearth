import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { stopTurn } from "@/lib/ember/actions";

// DELETE /api/ember/turns/<id> : stop Ember (a tap while it is thinking or
// speaking). The bridge is told on its next message and stops there too.
export const dynamic = "force-dynamic";

export async function DELETE(_req: Request, ctx: RouteContext<"/api/ember/turns/[id]">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await stopTurn(id));
}
