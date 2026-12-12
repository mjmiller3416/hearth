import { toResponse } from "@/lib/action";
import { relayFromPuck } from "@/lib/ember/actions";
import { requireEmberBridge } from "@/lib/ember/auth";

// POST /api/ember/bridge/relay?device=wall : the bridge, about a Voice PE
// puck's run, for the screen that speaks for it: `{ event: "wake" | "idle" }`,
// or the recording (audio/wav) to become a turn that screen follows.
// Contract: docs/ember-satellite.md.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  return toResponse(await relayFromPuck(req));
}
