import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { saveLightMode } from "@/lib/govee/actions";
import { getLightModes } from "@/lib/govee/modes";

// GET /api/lights/modes : { modes: { work, relax, bedtime, party } }, what each does (ModeSetup).
// PUT /api/lights/modes : { mode, setup }, one mode; `setup: null` puts the usual one back.
//     Changes no light by itself: the mode does it the next time it is used.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await getLightModes());
}

export async function PUT(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the mode as JSON.", 400));
  return toResponse(await saveLightMode(body));
}
