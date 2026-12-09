import { toResponse } from "@/lib/action";
import { receiveVoices } from "@/lib/ember/actions";
import { requireEmberBridge } from "@/lib/ember/auth";

// POST /api/ember/bridge/voices : the bridge says who has taught it their voice
// (per person: sentences, name clips, ready). Counts only; held in memory.
// Posted on start, after every change and every ten minutes. Contract: docs/ember.md.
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
  return toResponse(await receiveVoices(body));
}
