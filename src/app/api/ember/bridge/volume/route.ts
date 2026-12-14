import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { requireEmberBridge } from "@/lib/ember/auth";
import { receiveVolumeReport, waitForVolume } from "@/lib/volume/actions";

// GET  /api/ember/bridge/volume?known=<version>&period=<key>&alarm=<level>&wait=25 : the bridge
//      waits for something to do with the wall's volume (src/lib/volume/actions.ts).
// POST /api/ember/bridge/volume : the levels after a change ({master, hardware, done?}).
// The bridge's own token; ember_bridge/volume.py is the other side.
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const q = new URL(req.url).searchParams;
  const known = Number(q.get("known") ?? "0");
  const asked = Number(q.get("wait") ?? "25");
  const wait = Number.isFinite(asked) ? Math.min(50, Math.max(1, asked)) : 25;
  const alarm = Number(q.get("alarm") ?? "0");
  return toResponse(
    await waitForVolume(Number.isFinite(known) ? known : 0, q.get("period") ?? "", Number.isFinite(alarm) ? alarm : 0, wait, req.signal),
  );
}

export async function POST(req: Request) {
  const denied = await requireEmberBridge(req);
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the levels as JSON.", 400));
  return toResponse(await receiveVolumeReport(body));
}
