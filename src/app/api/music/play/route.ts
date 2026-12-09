import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { playMusic } from "@/lib/spotify/actions";

// POST /api/music/play : find something by name and play it on a speaker
// ({ query, kind, artist?, speaker?, queue? }).
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send what to play as JSON.", 400));
  return toResponse(await playMusic(body));
}
