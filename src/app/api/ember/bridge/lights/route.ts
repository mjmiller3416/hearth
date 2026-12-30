import { toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { getLightModes } from "@/lib/govee/modes";

// GET /api/ember/bridge/lights : { modes }, what each light mode does, as the
// family set it on the Lights page. The bridge works the lights through Govee
// itself and asks this before it sets a mode. Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  return toResponse(await getLightModes());
}
