import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { getMusic } from "@/lib/spotify/actions";

// GET /api/music : whether music is set up and connected, and what is playing.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await getMusic());
}
