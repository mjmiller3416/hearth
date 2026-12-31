import { requireDevice } from "@/lib/auth";
import { fail, NOT_JSON, readJson, toResponse } from "@/lib/action";
import { approveAmazonItem, chooseAmazonProduct, removeAmazonItem } from "@/lib/amazon/actions";

// POST   /api/amazon/items/<id> : a yes to texting it to Alexa Shopping (or to texting it again).
// PUT    /api/amazon/items/<id> : { link }, text holding an Amazon product link. Remembered for that name.
// DELETE /api/amazon/items/<id> : take it off the list.
export const dynamic = "force-dynamic";

export async function POST(_req: Request, ctx: RouteContext<"/api/amazon/items/[id]">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await approveAmazonItem(id));
}

export async function PUT(req: Request, ctx: RouteContext<"/api/amazon/items/[id]">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const body = await readJson(req);
  if (body === NOT_JSON) return toResponse(fail("Send the link as JSON."));
  const { id } = await ctx.params;
  return toResponse(await chooseAmazonProduct(id, body));
}

export async function DELETE(_req: Request, ctx: RouteContext<"/api/amazon/items/[id]">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await removeAmazonItem(id));
}
