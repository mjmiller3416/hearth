import { NextResponse } from "next/server";
import { requireDevice } from "@/lib/auth";
import { noteChanged } from "@/lib/ember/changes";
import { getSeasonState, setChristmas } from "@/lib/settings/store";

// GET /api/settings/season: is the Christmas theme showing ({christmas, chosen}).
// PUT /api/settings/season: turn it on or off for this season: {christmas: boolean}.
//
// Household-wide: every screen follows it. A change is stamped "season" in the
// timers poll's `changed`, so open screens pick it up within about 20 seconds.
// `requireDevice()` is the first statement in every handler (Phase 0.1).
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return NextResponse.json(await getSeasonState());
}

export async function PUT(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;

  let body: { christmas?: unknown };
  try {
    body = (await req.json()) as { christmas?: unknown };
  } catch {
    return NextResponse.json({ error: "Request body must be JSON." }, { status: 400 });
  }
  if (typeof body.christmas !== "boolean") {
    return NextResponse.json({ error: "christmas must be true or false." }, { status: 400 });
  }

  await setChristmas(body.christmas);
  noteChanged(["season"]);
  return NextResponse.json(await getSeasonState());
}
