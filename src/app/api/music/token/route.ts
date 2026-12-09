import { requireDevice } from "@/lib/auth";
import { screenToken } from "@/lib/spotify/actions";

// GET /api/music/token : a short-lived Spotify access token for a paired screen
// that has "Play music on this screen" on. Spotify's in-page player can only
// be started with one, so this is the single place an upstream token reaches a
// browser (see CLAUDE.md → Music). It lasts an hour at most and is never cached.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  const result = await screenToken();
  return Response.json(result.body, { status: result.status, headers: { "cache-control": "no-store" } });
}
