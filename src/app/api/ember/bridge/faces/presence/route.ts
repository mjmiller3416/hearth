import { toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { receiveFacePresence } from "@/lib/ember/faces";

// POST /api/ember/bridge/faces/presence : who is in front of the wall now ({member, several}); passed to the wall screens.
// The bridge's own token. See src/lib/ember/faces.ts and ember_bridge/faces.py.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return Response.json({ error: "Send JSON." }, { status: 400 });
  }
  return toResponse(await receiveFacePresence(body));
}
