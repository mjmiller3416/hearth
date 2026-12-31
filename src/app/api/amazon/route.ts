import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { addAmazonItem, amazonList } from "@/lib/amazon/actions";

// GET  /api/amazon : { items: [{ id, name, quantity, link }] }, the Amazon list (spec D20).
// POST /api/amazon : { name, quantity? }. Hearth's own list: nothing is sent to Amazon.
export const dynamic = "force-dynamic";

export async function GET() {
  const denied = await requireDevice();
  if (denied) return denied;
  return toResponse(await amazonList());
}

export async function POST(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the item as JSON."));
  return toResponse(await addAmazonItem(body));
}
