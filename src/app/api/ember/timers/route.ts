import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { listTimers, setTimer } from "@/lib/ember/timers";

// GET  /api/ember/timers : the timers and alarms running or ringing.
// POST /api/ember/timers : start one ({ seconds } or { at: "HH:MM" }, optional label).
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await listTimers());
}

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the timer as JSON.", 400));
  return toResponse(await setTimer(body));
}
