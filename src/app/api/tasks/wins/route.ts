import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { myWins } from "@/lib/tada/actions";

// GET /api/tasks/wins
//
// What Tada! celebrates for Maryann, for the tile on her own page: her streak,
// how much she has done today and this week, and her badges. Every number only
// counts up; nothing here says or implies what is left (spec D4).
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await myWins());
}
