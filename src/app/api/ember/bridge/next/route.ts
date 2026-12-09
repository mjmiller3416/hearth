import { requireEmberBridge } from "@/lib/ember/auth";
import { turnForBridge } from "@/lib/ember/actions";
import { nextTurn } from "@/lib/ember/hub";

// GET /api/ember/bridge/next?wait=25 : the bridge (Ember's half on the home
// server) asks for the next turn and waits up to `wait` seconds for one. 204
// when none came. Each call is also its heartbeat. Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const asked = Number(new URL(req.url).searchParams.get("wait") ?? "25");
  const wait = Number.isFinite(asked) ? Math.min(50, Math.max(1, asked)) : 25;
  const turn = await nextTurn(wait * 1000, req.signal);
  if (!turn) return new Response(null, { status: 204 });
  return Response.json(turnForBridge(turn), { headers: { "cache-control": "no-store" } });
}
