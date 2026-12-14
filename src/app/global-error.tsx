"use client";

import { useEffect } from "react";

// Last-resort boundary for when the root layout itself throws. Replaces the
// whole document, so it carries its own inline styles and never shows a stack
// trace on the wall (spec §6.2, Phase 0 #11). Like the route-level boundary
// (error.tsx) it tries again by itself: the wall has nobody standing at it to
// tap, and until 2026-12-13 this one waited for a tap for good.
export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error(error);
    const id = setTimeout(() => reset(), 5000);
    return () => clearTimeout(id);
  }, [error, reset]);

  return (
    <html lang="en">
      <body
        style={{
          margin: 0,
          minHeight: "100dvh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "#2f7ff0",
          color: "#ffffff",
          fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif",
        }}
      >
        <button
          onClick={reset}
          style={{
            background: "none",
            border: "none",
            color: "inherit",
            fontSize: "1.75rem",
            cursor: "pointer",
          }}
        >
          One moment…
        </button>
      </body>
    </html>
  );
}
