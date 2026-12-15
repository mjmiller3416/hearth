import { toResponse } from "@/lib/action";
import { forgetImported, keepPhoto, photoBytes } from "@/lib/photos/actions";
import { requirePhotosToken } from "@/lib/photos/auth";
import { readPhoto } from "@/lib/photos/store";

// PUT    /api/photos/import/<id> : the bulk importer (or the Photos app) adds
//        one photo under a stable id, so sending it again changes nothing. A
//        photo someone removed on the wall is not put back.
// GET    /api/photos/import/<id> : one listed photo back, so the Photos app
//        can match the photos on the wall today to its library.
// DELETE /api/photos/import/<id> : the Photos app took it off its "On the
//        wall" album. Unlike "Don't show" it isn't remembered: it may come back.
export const dynamic = "force-dynamic";

export async function GET(req: Request, ctx: RouteContext<"/api/photos/import/[id]">) {
  const denied = await requirePhotosToken(req);
  if (denied) return denied;
  const { id } = await ctx.params;
  const bytes = await readPhoto(id);
  if (!bytes) return new Response("Not Found", { status: 404 });
  return new Response(new Uint8Array(bytes), { headers: { "content-type": "image/jpeg", "cache-control": "no-store" } });
}

export async function DELETE(req: Request, ctx: RouteContext<"/api/photos/import/[id]">) {
  const denied = await requirePhotosToken(req);
  if (denied) return denied;
  const { id } = await ctx.params;
  return toResponse(await forgetImported(id));
}

export async function PUT(req: Request, ctx: RouteContext<"/api/photos/import/[id]">) {
  const denied = await requirePhotosToken(req);
  if (denied) return denied;
  const { id } = await ctx.params;
  const bytes = await photoBytes(req);
  if (!(bytes instanceof Uint8Array)) return toResponse(bytes);
  return toResponse(
    await keepPhoto(bytes, { id, takenAt: req.headers.get("x-photo-taken"), byPerson: false }),
  );
}
