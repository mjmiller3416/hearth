import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { listSpeakers, setDefaultSpeaker } from "@/lib/spotify/actions";

// GET /api/music/speakers : the speakers Spotify can see right now.
// PUT /api/music/speakers : choose the household's usual speaker ({ id }, or { id: null }).
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await listSpeakers());
}

export async function PUT(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the speaker as JSON.", 400));
  return toResponse(await setDefaultSpeaker(body));
}
