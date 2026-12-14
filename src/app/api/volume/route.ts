import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { getVolume, saveVolumeSettings, setMasterVolume } from "@/lib/volume/actions";

// GET  /api/volume : the room's volume settings and the levels the bridge last reported.
// PUT  /api/volume : change the settings ({schedule?, alarm?}).
// POST /api/volume : set the master level now ({master}); the bridge turns the tablet.
// See src/lib/volume/.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await getVolume());
}

export async function PUT(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the settings as JSON.", 400));
  return toResponse(await saveVolumeSettings(body));
}

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the level as JSON.", 400));
  return toResponse(await setMasterVolume(body));
}
