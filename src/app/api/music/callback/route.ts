import { requireDevice } from "@/lib/auth";
import { finishConnect } from "@/lib/spotify/oauth";

// GET /api/music/callback : Spotify sends the browser back here after sign-in.
// The same paired browser that started it (the device cookie, and the one-time
// state cookie set by /api/music/connect) finishes it.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  return finishConnect(req);
}
