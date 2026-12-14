// Railway health check (Phase 0 #15). Public (on the list in
// scripts/check-route-guards.mjs; there is no middleware), cheap, and always
// 200 while the process is up.
export const dynamic = "force-dynamic";

export function GET() {
  return new Response("ok", {
    status: 200,
    headers: { "content-type": "text/plain; charset=utf-8" },
  });
}
