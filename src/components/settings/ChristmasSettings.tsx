"use client";

import { useState } from "react";
import { useSeason, useSetSeason } from "@/components/app/Season";
import { Toggle } from "@/components/ui/Button";
import type { SeasonState } from "@/lib/season/christmas";

// Settings → Setup → Christmas: the Christmas theme on or off for every screen.
// The choice holds for this season only (lib/season/christmas): left alone, it
// comes on by itself on December 1 and goes off after January 6. Other screens
// follow within about 20 seconds (the "season" stamp in the timers poll).

export function ChristmasSettings() {
  const { christmas } = useSeason();
  const setSeason = useSetSeason();
  // What was just asked for, shown while it is being saved.
  const [asked, setAsked] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const on = asked ?? christmas;

  const change = (next: boolean) => {
    setAsked(next);
    setError(null);
    fetch("/api/settings/season", {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ christmas: next }),
    })
      .then(async (res) => {
        if (!res.ok) throw new Error(String(res.status));
        setSeason((await res.json()) as SeasonState);
      })
      .catch(() => setError("Couldn't save that. Try again."))
      .finally(() => setAsked(null));
  };

  return (
    <div className="flex items-center justify-between gap-4">
      <div className="min-w-0">
        <p className="text-body text-fg">Christmas decorations</p>
        <p className="text-small text-fg-faint">
          {error ?? "Snow, lights and a countdown on every screen. Off by itself after January 6."}
        </p>
      </div>
      <Toggle on={on} disabled={asked !== null} onChange={change} label="Christmas decorations" />
    </div>
  );
}
