import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { controlMusic } from "@/lib/spotify/actions";

// POST /api/music/control : pause, resume, skip, volume, shuffle, or move the
// music to another speaker ({ action, volume?, speaker? }).
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the action as JSON.", 400));
  return toResponse(await controlMusic(body));
}
