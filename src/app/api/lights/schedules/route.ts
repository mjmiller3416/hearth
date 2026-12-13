import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { getLightSchedules, saveLightSchedules } from "@/lib/govee/schedules";

// GET /api/lights/schedules : { schedules: [...] }
// PUT /api/lights/schedules : { schedules: [...] }, the whole list. Each is
//     { id?, at: "HH:MM", days: [0-6], action: on|off|work|relax|party,
//       rooms: "all" | [room names], enabled }. The server runs them itself.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await getLightSchedules());
}

export async function PUT(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the schedules as JSON.", 400));
  return toResponse(await saveLightSchedules(body));
}
