// The wall's page-load guard (a service worker), installed only by the screen
// told it is the wall (`WallReloadGuard` in src/components/app/ScreenKeepers.tsx).
//
// Why: a full page load on the wall that lands while Hearth is restarting for
// an update (a few seconds of "connection refused" on every deploy) or while
// the Wi-Fi is down gets the hosting service's error page, and nothing on the
// wall ever leaves it: no Hearth code runs there and nobody reloads a kiosk.
// On 2026-12-14 the wall sat on that page from 21:10 to 21:37; with no wall to
// speak for it, the Voice PE puck answered out of its own small speaker
// (Mitchell via Penelope: "the sound is coming out of the puck").
//
// What: page loads (GET navigations to this site) go to the network as usual.
// Only when the answer is "not reachable" (no answer at all, or 502/503/504)
// does the wall get a quiet page of its own instead, which tries the same
// address again every few seconds until Hearth answers. Nothing is cached and
// nothing else (data, sound, the relay stream) passes through here.

/** Answers that mean "Hearth isn't up right now", not "this page is wrong". */
const NOT_REACHABLE = new Set([502, 503, 504]);

/** How often the waiting page tries again, in seconds. */
const RETRY_SECONDS = 5;

self.addEventListener("install", () => {
  // A new version takes over at once rather than after every wall tab closes
  // (the kiosk never closes its one tab).
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

/** The page shown while Hearth can't be reached: dark, calm, and it reloads itself. */
function waitingPage() {
  const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="${RETRY_SECONDS}">
<title>Hearth</title>
<style>
html,body{margin:0;height:100%;background:#0b1020;color:#9aa4bf;font:500 28px/1.4 system-ui,sans-serif}
body{display:flex;align-items:center;justify-content:center;text-align:center}
</style></head>
<body><p>Hearth is updating.<br>Back in a moment.</p></body></html>`;
  return new Response(html, {
    status: 503,
    headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" },
  });
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.mode !== "navigate" || request.method !== "GET") return;
  if (new URL(request.url).origin !== self.location.origin) return;
  event.respondWith(
    fetch(request).then(
      (response) => (NOT_REACHABLE.has(response.status) ? waitingPage() : response),
      () => waitingPage(),
    ),
  );
});
