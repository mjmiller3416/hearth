import { requireDevice } from "@/lib/auth";
import { getTurn, readTurn } from "@/lib/ember/hub";

// GET /api/ember/turns/<id>/stream : Ember's reply as it happens, for the
// screen that asked. Server-sent events: each `data:` line is one event
// (src/lib/ember/types.ts), and the stream ends after the last one.
//
// `no-transform` matters: it stops the response being compressed, which would
// hold the words back until the end instead of sending each as it comes.
export const dynamic = "force-dynamic";

export async function GET(req: Request, ctx: RouteContext<"/api/ember/turns/[id]/stream">) {
  const denied = await requireDevice();
  if (denied) return denied;
  const { id } = await ctx.params;
  if (!getTurn(id)) return new Response("Not Found", { status: 404 });

  const encoder = new TextEncoder();
  const events = readTurn(id, req.signal);
  const stream = new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const { value, done } = await events.next();
        if (done) controller.close();
        // null is a pause with nothing to say: a comment line keeps the connection open.
        else controller.enqueue(encoder.encode(value === null ? ": waiting\n\n" : `data: ${JSON.stringify(value)}\n\n`));
      } catch {
        controller.close();
      }
    },
    async cancel() {
      await events.return(undefined);
    },
  });
  return new Response(stream, {
    headers: {
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-cache, no-transform",
      "x-accel-buffering": "no",
    },
  });
}
