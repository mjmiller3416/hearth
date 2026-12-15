import type { NextConfig } from "next";

// Baseline security headers. Hearth holds all upstream credentials server-side
// (route handlers only) and never ships them to the browser, so the browser is
// treated as untrusted: a wall-mounted tablet that guests walk past.
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "SAMEORIGIN" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  {
    key: "Permissions-Policy",
    // Screen Wake Lock keeps the display awake, and the microphone is for
    // Ember (the voice assistant), this site only; everything else off.
    value: "camera=(), microphone=(self), geolocation=(), interest-cohort=()",
  },
];

const nextConfig: NextConfig = {
  // Standalone output for the Railway Docker deploy.
  output: "standalone",

  // The old per-app addresses still work (a bookmark, the wall's saved start
  // page, a link in an old email): each goes to where that screen lives now.
  async redirects() {
    return [
      { source: "/clean", destination: "/chores?view=clean", permanent: false },
      { source: "/schedule", destination: "/school", permanent: false },
      { source: "/meals", destination: "/kitchen", permanent: false },
      { source: "/shopping", destination: "/kitchen?tab=shopping", permanent: false },
      { source: "/lists", destination: "/", permanent: false },
    ];
  },

  // Every destination's page is prefetched in full (`prefetch` on the bar's
  // links) and kept for ten minutes, so switching pages on the wall doesn't
  // wait on a round trip to the server first (it did: ~155 ms each time,
  // measured on the wall 2026-12-13). The pages only check the device and
  // hand over to a client view; their data is fetched by the view itself.
  experimental: {
    staleTimes: { dynamic: 120, static: 600 },
  },

  async headers() {
    return [
      {
        // The icon was asked for three times on every page change.
        source: "/icon.svg",
        headers: [{ key: "Cache-Control", value: "public, max-age=86400" }],
      },
      {
        // The wall's page-load guard: always fetched fresh, so a fix to it
        // reaches the wall at its next page load.
        source: "/wall-sw.js",
        headers: [{ key: "Cache-Control", value: "no-cache, no-store, must-revalidate" }],
      },
      {
        source: "/:path*",
        headers: securityHeaders,
      },
    ];
  },
};

export default nextConfig;
