import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { startTurn } from "@/lib/ember/actions";

// POST /api/ember/turns : a screen asks Ember something. The body is the
// recording (audio/wav, 16 kHz mono) or JSON { text }. Answers { id,
// conversation }; the reply is read from /api/ember/turns/<id>/stream.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await startTurn(req));
}
