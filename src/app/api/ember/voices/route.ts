import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { voicesStatus } from "@/lib/ember/actions";

// GET /api/ember/voices : every household member and how far they are with
// teaching the assistant their voice (counts the home server reports; no audio
// is kept here). Settings → Penelope reads it. Contract: docs/ember.md.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await voicesStatus());
}
