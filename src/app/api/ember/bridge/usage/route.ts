import { toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { readUsage } from "@/lib/usage/store";

// GET /api/ember/bridge/usage?day=YYYY-MM-DD : the screens' record of one day,
// for the bridge to keep beside its own (`python -m ember_bridge usage screens`).
// The bridge's own token. See src/lib/usage/.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  return toResponse(await readUsage(new URL(req.url).searchParams.get("day")));
}
