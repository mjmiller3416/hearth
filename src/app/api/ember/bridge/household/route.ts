import { householdForBridge } from "@/lib/ember/actions";
import { requireEmberBridge } from "@/lib/ember/auth";

// GET /api/ember/bridge/household : the family's time zone, the time there now
// and the household's members, exactly as a turn carries them. For a turn the
// hub never saw: one that began at a Voice PE puck, which the bridge serves by
// itself (docs/ember-satellite.md). Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  return Response.json({ household: householdForBridge() }, { headers: { "cache-control": "no-store" } });
}
