import { NextResponse, type NextRequest } from "next/server";
import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { listEvents } from "@/lib/calendar/actions";
import { resolveTimeZone, zonedWallToUtc } from "@/lib/calendar/recurrence";

// GET /api/calendar?start=YYYY-MM-DD&end=YYYY-MM-DD  (Phase 1 #2)
//
// Returns every event overlapping [start, end) across the family calendars,
// normalized for the wall, plus the member list for the filter chips. `start`
// and `end` come from the client, computed for whichever view (month grid or
// week) is showing, so the server stays view-agnostic.
//
// The dates are days on the HOUSEHOLD's calendar, so each becomes the
// household's midnight. Read in the server's own zone (UTC in production) the
// range ended at 7 p.m. local, and an evening event on the last day of a week
// or month went missing.
//
// Credentials never reach the browser (spec §3.2): the Google refresh token is
// read only server-side. This handler self-authorizes — the (protected) layout
// does not gate route handlers, so per the Phase 0.1 auth model every /api
// handler verifies the device token itself, before any other work.
export const dynamic = "force-dynamic";

const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A "YYYY-MM-DD" as the household's midnight; anything else as the instant it names, or null. */
function boundary(value: string, tz: string): Date | null {
  const m = DATE_ONLY.exec(value);
  const at = m ? zonedWallToUtc(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0, tz) : new Date(value);
  return Number.isNaN(at.getTime()) ? null : at;
}

export async function GET(req: NextRequest) {
  const denied = await requireDevice();
  if (denied) return denied;

  const { searchParams } = req.nextUrl;
  const startParam = searchParams.get("start");
  const endParam = searchParams.get("end");
  if (!startParam || !endParam) {
    return NextResponse.json(
      { error: "start and end are required (YYYY-MM-DD)" },
      { status: 400 },
    );
  }
  const tz = resolveTimeZone();
  const start = boundary(startParam, tz);
  const end = boundary(endParam, tz);
  if (!start || !end) {
    return NextResponse.json({ error: "start and end must be dates (YYYY-MM-DD)" }, { status: 400 });
  }
  return toResponse(await listEvents(start, end));
}
