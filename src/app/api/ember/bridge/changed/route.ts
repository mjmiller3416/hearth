import { toResponse } from "@/lib/action";
import { changedByBridge } from "@/lib/ember/actions";
import { requireEmberBridge } from "@/lib/ember/auth";

// POST /api/ember/bridge/changed : `{ areas: ["lights"] }`. The bridge says it
// changed something without one of Hearth's tools (the lights, which it works
// through Govee itself), so Hearth reads it again and the screens catch up.
// Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  return toResponse(await changedByBridge(await req.json().catch(() => null)));
}
