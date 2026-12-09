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

  async headers() {
    return [
      {
        source: "/:path*",
        headers: securityHeaders,
      },
    ];
  },
};

export default nextConfig;
