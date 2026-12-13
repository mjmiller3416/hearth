import { toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { receiveFaceReading, waitForFaceCheck } from "@/lib/ember/faces";

// GET /api/ember/bridge/faces?wait=25 : the bridge waits for a screen to start
// a camera check ({wanted}). POST : one still's numbers; answers {wanted}.
// The bridge's own token. See src/lib/ember/faces.ts and ember_bridge/faces.py.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const asked = Number(new URL(req.url).searchParams.get("wait") ?? "25");
  const wait = Number.isFinite(asked) ? Math.min(50, Math.max(1, asked)) : 25;
  return toResponse(await waitForFaceCheck(wait, req.signal));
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
