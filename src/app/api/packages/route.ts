import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { currentPackages, receivePackages } from "@/lib/packages/actions";
import { requirePackagesToken } from "@/lib/packages/auth";

// /api/packages : packages on the way, read from shipping emails on the home
// server (spec D19).
//   POST  the home server hands over its whole current list (its own token,
//         not the device cookie; the token can do nothing else).
//   GET   the latest list, for the tile on Mitchell's page (a paired device).
// Never a connector tool, never one of Penelope's, never in the Home Base feed.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requirePackagesToken(req);
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the list as JSON.", 400));
  return toResponse(await receivePackages(body));
}

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await currentPackages());
}
