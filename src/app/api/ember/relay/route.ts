import { requireDevice } from "@/lib/auth";
import { takeUntoldFacePresence } from "@/lib/ember/faces";
import { openRelay, type RelayMessage } from "@/lib/ember/hub";

// GET /api/ember/relay?device=wall : a screen that speaks for a Voice PE puck
// keeps this open. Server-sent events, one `data:` line per message
// (`RelayMessage` in lib/ember/hub.ts): the puck heard the name, the question
// is a turn to follow, nobody spoke, or it was stopped at the puck. The screen
// opens it again whenever it closes. Contract: docs/ember-satellite.md.
export const dynamic = "force-dynamic";

const DEVICES = new Set(["wall", "phone", "personal"]);
/** A comment line this often keeps proxies from closing a quiet stream. */
const KEEPALIVE_MS = 15_000;

export async function GET(req: Request) {
  const denied = await requireDevice();
  if (denied) return denied;
  const device = new URL(req.url).searchParams.get("device") ?? "";
  if (!DEVICES.has(device)) return Response.json({ error: "`device` must be wall, phone or personal." }, { status: 400 });

  const encoder = new TextEncoder();
  let close = () => {};
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      const send = (text: string) => {
        try {
          controller.enqueue(encoder.encode(text));
        } catch {
          close();
        }
      };
      const stop = openRelay(device, (message: RelayMessage) => send(`data: ${JSON.stringify(message)}\n\n`));
      const timer = setInterval(() => send(": waiting\n\n"), KEEPALIVE_MS);
      close = () => {
        clearInterval(timer);
        stop();
        try {
          controller.close();
        } catch {
          // already closed
        }
      };
      req.signal.addEventListener("abort", () => close(), { once: true });
      // Gone before this began: the listener above never fires for an abort
      // that has already happened, and the hub would count a wall that isn't
      // there (the puck then waits for a screen to speak instead of answering).
      if (req.signal.aborted) return close();
      send(": open\n\n");
      // Whoever the camera named while no wall was listening (this one was
      // reconnecting after a deploy): said now, once.
      const waiting = device === "wall" ? takeUntoldFacePresence() : null;
      if (waiting) send(`data: ${JSON.stringify(waiting)}\n\n`);
    },
    cancel() {
      close();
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
