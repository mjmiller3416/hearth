import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { sayOnWall } from "@/lib/ember/actions";
import { requireOfficeToken } from "@/lib/office/auth";

// POST /api/office/say : Mission Control has Penelope say a message on the
// wall, `{ text }` (spec D14 amendment, 2026-12-18). The Office feed's own
// token, not the device cookie; it opens nothing else. The message is said
// word for word by the bridge and never reaches Claude. Never a connector
// tool, never one of Penelope's.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireOfficeToken(req);
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the message as JSON.", 400));
  return toResponse(await sayOnWall(body));
}
