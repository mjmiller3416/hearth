import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { recordUsage } from "@/lib/usage/store";

// POST /api/usage : a screen's batch of what it saw (pages, taps, errors).
// See src/lib/usage/. Sent with navigator.sendBeacon too, so the device
// cookie is the only credential.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the events as JSON.", 400));
  return toResponse(await recordUsage(body));
}
