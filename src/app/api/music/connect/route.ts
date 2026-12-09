import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { disconnectMusic } from "@/lib/spotify/actions";
import { beginConnect } from "@/lib/spotify/oauth";

// GET    /api/music/connect : send this (paired) browser to Spotify to sign in.
// DELETE /api/music/connect : sign the household's Spotify account out of Hearth.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  return beginConnect(req);
}

export async function DELETE() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await disconnectMusic());
}
