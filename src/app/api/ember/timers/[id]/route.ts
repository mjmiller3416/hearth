import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { cancelTimer } from "@/lib/ember/timers";

// DELETE /api/ember/timers/<id> : cancel a running timer, or quiet a ringing one.
export const dynamic = "force-dynamic";

export async function DELETE(_req: Request, ctx: RouteContext<"/api/ember/timers/[id]">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await cancelTimer(id));
}
