import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { emberStatus } from "@/lib/ember/actions";

// GET /api/ember/status : whether Ember (the voice assistant) is set up, and
// whether its half on the home server is answering. Screens show the
// microphone from this.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await emberStatus());
}
