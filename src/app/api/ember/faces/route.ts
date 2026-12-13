import { requireDevice } from "@/lib/auth";
import { toResponse } from "@/lib/action";
import { controlFaceCheck, faceCheckStatus } from "@/lib/ember/faces";

// GET /api/ember/faces : the camera check's state (is the home server
// watching, is a check running, the latest still's numbers).
// POST /api/ember/faces : {action}: start / stop (the camera check), teach /
// stop_teach / forget with {member} (Settings → Faces), watch (a wall screen
// saying it is awake, every 20 s). No picture or face print ever reaches
// Hearth. See src/lib/ember/faces.ts.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await faceCheckStatus());
}

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return Response.json({ error: "Send JSON." }, { status: 400 });
  }
  return toResponse(await controlFaceCheck(body));
}
