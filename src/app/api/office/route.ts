import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { officeGlance } from "@/lib/office/actions";

// GET /api/office : the Office at a glance (who is working, what waits on
// Mitchell), for the tile on his page. Only a paired device gets it.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await officeGlance());
}
