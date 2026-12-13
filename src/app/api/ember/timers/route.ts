import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { changedStamps } from "@/lib/ember/changes";
import { listTimers, setTimer } from "@/lib/ember/timers";
import { noteScreen } from "@/lib/screens";
import { screenVolume } from "@/lib/volume/actions";

// GET  /api/ember/timers : the timers and alarms running or ringing, plus
//                          `changed`: when Ember last changed each area with no
//                          screen's turn to say so (lib/ember/changes.ts), and
//                          `volume`: each sound's level (lib/volume). Every
//                          screen polls this, so it doubles as both notices.
// POST /api/ember/timers : start one ({ seconds } or { at: "HH:MM" }, optional label).
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  // Every open screen asks here, which makes it the place to see what they are.
  await noteScreen();
  const listed = await listTimers();
  if (listed.status >= 400) return toResponse(listed);
  return toResponse({ ...listed, body: { ...(listed.body as object), changed: changedStamps(), volume: await screenVolume() } });
}

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the timer as JSON.", 400));
  return toResponse(await setTimer(body));
}
