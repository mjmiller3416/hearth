import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { startVoiceSample } from "@/lib/ember/actions";

// POST /api/ember/voices/samples?member=<key>&purpose=sentence|wake : one
// recording (audio/wav, 16 kHz mono) of a person reading a sentence or saying
// the assistant's name. It goes to the home server as a turn and is kept only
// there. Answers { id }; read /api/ember/turns/<id>/stream for done or error.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await startVoiceSample(req));
}
