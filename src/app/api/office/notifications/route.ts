import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { officeNotifications, receiveNotifications } from "@/lib/office/actions";
import { requireOfficeToken } from "@/lib/office/auth";

// /api/office/notifications : Mission Control's notifications, the one piece of
// its text that reaches Hearth (spec D14).
//   POST  Mission Control hands over its whole current list (the Office feed's
//         own token, not the device cookie; the token can do nothing else).
//   GET   the latest list, for the tile on Mitchell's page (a paired device).
// Never a connector tool, never one of Penelope's, never in the Home Base feed.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireOfficeToken(req);
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the list as JSON.", 400));
  return toResponse(await receiveNotifications(body));
}

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await officeNotifications());
}
