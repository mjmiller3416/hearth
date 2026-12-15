import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { setLightsMode } from "@/lib/govee/actions";

// POST /api/lights/mode : { action: "on" | "off" | "work" | "relax" | "bedtime" | "party" | "toggle",
//      rooms?: [room names] | "all" }. A mode or all on/off for the whole house
//      or some rooms; "toggle" (the bar's switch) turns everything off when any
//      light is on, else on. Answers like POST /api/lights, plus `done`.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the action as JSON.", 400));
  return toResponse(await setLightsMode(body));
}
