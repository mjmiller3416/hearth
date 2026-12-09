import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { receiveGlance } from "@/lib/office/actions";
import { requireOfficeToken } from "@/lib/office/auth";

// POST /api/office/glance : Mission Control (on the home server) hands Hearth
// the Office at a glance, about once a minute. Authenticated by the feed's own
// token, not the device cookie; the token can do nothing but this.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireOfficeToken(req);
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the summary as JSON.", 400));
  return toResponse(await receiveGlance(body));
}
