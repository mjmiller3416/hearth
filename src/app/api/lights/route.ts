import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { changeLights, getLights } from "@/lib/govee/actions";

// GET  /api/lights : the household's Govee lights and what each is doing.
//      `configured: false` when Hearth has no Govee key. `?cached=1` answers
//      from what Hearth last knew (see getLights).
// POST /api/lights : change lights. { lights: [ids] | "all", and one of
//      power (true/false), brightness (1-100), rgb ([r, g, b]), kelvin }.
//      Answers with every light as it now is and `failed` (the ones that refused).
export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  // ?cached=1: what Hearth last knew, without waiting on Govee (the bar's switch).
  const cached = new URL(req.url).searchParams.get("cached") === "1";
  return toResponse(await getLights({ cached }));
}

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the change as JSON.", 400));
  return toResponse(await changeLights(body));
}
