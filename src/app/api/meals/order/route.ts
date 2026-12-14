import { type NextRequest } from "next/server";
import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { reorderPlan } from "@/lib/spoon/actions";

// PUT /api/meals/order  (Kitchen — "Arrange")
//
// Put the planned meals in a new order: `{ entryIds: [...] }`, top to bottom.
// Added 2026-12-14 (spec D6 amended: Maryann wants to rearrange dinners from the
// wall). Enchanted Spoon keeps unlisted entries (the cooked ones the wall hides)
// in their places. 409 when an entry left the plan since the wall read it.
//
// SECURITY: `requireDevice()` is the first statement — the device token never
// reaches the browser (Phase 0.1, spec §3.2).
export const dynamic = "force-dynamic";

export async function PUT(req: NextRequest) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("invalid JSON body"));
  return toResponse(await reorderPlan(body));
}
