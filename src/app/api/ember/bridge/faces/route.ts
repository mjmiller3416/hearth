import { toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { receiveFaceReading, waitForFaceCheck } from "@/lib/ember/faces";

// GET /api/ember/bridge/faces?wait=25&have=<key> : the bridge waits for the
// camera's mode (check, teach, watch, idle) to differ from `have`.
// POST : one look's numbers (a check's or a teaching's); answers the mode.
// The bridge's own token. See src/lib/ember/faces.ts and ember_bridge/faces.py.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const params = new URL(req.url).searchParams;
  const asked = Number(params.get("wait") ?? "25");
  const wait = Number.isFinite(asked) ? Math.min(50, Math.max(1, asked)) : 25;
  return toResponse(await waitForFaceCheck(wait, req.signal, (params.get("have") ?? "idle").slice(0, 80)));
}

export async function POST(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return Response.json({ error: "Send JSON." }, { status: 400 });
  }
  return toResponse(await receiveFaceReading(body));
}
