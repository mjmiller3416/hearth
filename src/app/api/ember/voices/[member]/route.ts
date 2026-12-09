import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { forgetVoice } from "@/lib/ember/actions";

// DELETE /api/ember/voices/<member> : forget a person's voice. The home server
// deletes their fingerprint and every recording of them. Answers { id }; read
// /api/ember/turns/<id>/stream for done or error.
export const dynamic = "force-dynamic";

export async function DELETE(_req: Request, ctx: RouteContext<"/api/ember/voices/[member]">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { member } = await ctx.params;
  return toResponse(await forgetVoice(member));
}
