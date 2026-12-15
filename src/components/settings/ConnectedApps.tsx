"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { CircleAlert, CircleCheck, CircleDashed, Mic, PlugZap, RefreshCw } from "lucide-react";
import { useTimeZone } from "@/components/common/TimeZone";
import { useEmber } from "@/components/ember/Ember";
import { useMusic } from "@/components/music/Music";
import { Button } from "@/components/ui/Button";
import { Tile } from "@/components/ui/Tile";
import { addDays, toDateParam, zonedNow } from "@/lib/calendar/dates";
import { ask } from "@/lib/ember/client";
import { WAKE_WORD } from "@/lib/ember/types";
import { SpotifyAccount, SpotifyAction } from "./MusicSettings";

// Setup → Connected apps: the one status list for everything Hearth talks to,
// checked live. One place to look when a card says an app isn't connected or
// can't be reached. The four data apps and Govee are probed here (a cheap read
// whose payload carries `configured`); Penelope's and Spotify's state come from
// the frame's own polls (useEmber, useMusic).

type Health = "checking" | "ok" | "off" | "signin" | "down";

interface Probed {
  app: string;
  powers: string;
  url: (today: Date) => string;
}

const PROBED: Probed[] = [
  {
    app: "Google Calendar",
    powers: "The calendar and countdowns",
    url: (t) => `/api/calendar?start=${toDateParam(t)}&end=${toDateParam(addDays(t, 1))}`,
  },
  { app: "Tada!", powers: "Kids' chores and the cleaning session", url: () => "/api/tasks/kids" },
  { app: "Tandem", powers: "The kids' school week", url: (t) => `/api/schedule?week=${toDateParam(t)}` },
  { app: "Enchanted Spoon", powers: "The meal plan and shopping list", url: () => "/api/meals" },
  // What Hearth last knew, so a check never costs a full read of every light.
  { app: "Govee", powers: "The lights", url: () => "/api/lights?cached=1" },
];

async function probe(url: string): Promise<Health> {
  try {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) return "down";
    const json = (await res.json()) as { configured?: boolean };
    return json.configured ? "ok" : "off";
  } catch {
    return "down";
  }
}

const HEALTH: Record<Health, { label: string; className: string; Icon: typeof CircleCheck }> = {
  checking: { label: "Checking…", className: "text-fg-faint", Icon: CircleDashed },
  ok: { label: "Connected", className: "text-good", Icon: CircleCheck },
  off: { label: "Not set up", className: "text-fg-faint", Icon: CircleDashed },
  signin: { label: "Not signed in", className: "text-fg-faint", Icon: CircleDashed },
  down: { label: "Not answering", className: "text-bad", Icon: CircleAlert },
};

/** One app: name and what it powers, its state (or an action) on the right, anything more beneath. */
function AppRow({
  app,
  powers,
  health,
  action,
  replaces = false,
  children,
}: {
  app: string;
  powers: ReactNode;
  health: Health;
  /** Shown beside the state (Try it, Disconnect), or in place of it with `replaces` (Connect). */
  action?: ReactNode;
  replaces?: boolean;
  children?: ReactNode;
}) {
  const h = HEALTH[health];
  return (
    <li className="py-2.5">
      <div className="flex items-center gap-3">
        <span className="min-w-0 flex-1">
          <span className="block text-body text-fg">{app}</span>
          <span className="block text-small text-fg-faint">{powers}</span>
        </span>
        {!(action && replaces) && (
          <span className={`flex shrink-0 items-center gap-1.5 text-small font-semibold ${h.className}`}>
            <h.Icon className="size-5" strokeWidth={2.25} aria-hidden />
            {h.label}
          </span>
        )}
        {action}
      </div>
      {children}
    </li>
  );
}

export function ConnectedApps() {
  const timeZone = useTimeZone();
  const { status: ember, canListen, micBlocked } = useEmber();
  const { music, refetch: refetchMusic } = useMusic();
  const [health, setHealth] = useState<Record<string, Health>>({});

  const check = useCallback(async () => {
    setHealth({});
    const today = zonedNow(timeZone);
    await Promise.all([
      ...PROBED.map(async (c) => {
        const result = await probe(c.url(today));
        setHealth((prev) => ({ ...prev, [c.app]: result }));
      }),
      refetchMusic(),
    ]);
  }, [timeZone, refetchMusic]);

  useEffect(() => {
    const t = setTimeout(() => void check(), 0);
    return () => clearTimeout(t);
  }, [check]);

  const emberHealth: Health = !ember ? "checking" : !ember.configured ? "off" : ember.online ? "ok" : "down";
  const spotifyHealth: Health = !music
    ? "checking"
    : !music.configured
      ? "off"
      : !music.connected
        ? "signin"
        : music.error
          ? "down"
          : "ok";
  const all = [...PROBED.map((c) => health[c.app] ?? "checking"), emberHealth, spotifyHealth];
  const anyOff = all.includes("off");
  const anyDown = all.includes("down");

  return (
    <Tile
      tone="paper"
      title="Connected apps"
      icon={PlugZap}
      action={
        <Button size="sm" onClick={() => void check()}>
          <RefreshCw className="size-4" strokeWidth={2.25} aria-hidden />
          Check again
        </Button>
      }
    >
    <div className="space-y-3">
      <ul className="divide-y divide-line">
        {PROBED.slice(0, 4).map((c) => (
          <AppRow key={c.app} app={c.app} powers={c.powers} health={health[c.app] ?? "checking"} />
        ))}
        <AppRow
          app={WAKE_WORD}
          powers="The voice assistant"
          health={emberHealth}
          action={
            emberHealth === "ok" && canListen ? (
              <Button size="sm" variant="primary" onClick={() => void ask()}>
                <Mic className="size-4" strokeWidth={2.25} aria-hidden />
                Try it
              </Button>
            ) : undefined
          }
        >
          {emberHealth === "down" && (
            <p className="pt-1 text-small text-fg-soft">
              Her helper on the home server checks in every few seconds. If this lasts more than a minute, the helper or
              the server is down.
            </p>
          )}
          {micBlocked && (
            <p className="pt-1 text-small text-bad">
              This browser is blocking the microphone, so {WAKE_WORD} can&rsquo;t hear on this screen. In a kiosk
              browser, turn on microphone access for web pages in its settings and give the app Android&rsquo;s
              microphone permission, then reload. Until then, tap the microphone and type your question.
            </p>
          )}
        </AppRow>
        <AppRow
          app="Spotify"
          powers={<SpotifyAccount fallback="Music by asking" />}
          health={spotifyHealth}
          action={<SpotifyAction />}
          replaces={spotifyHealth === "signin"}
        />
        <AppRow app={PROBED[4].app} powers={PROBED[4].powers} health={health[PROBED[4].app] ?? "checking"} />
      </ul>

      {anyOff && (
        <p className="text-small text-fg-faint">
          &ldquo;Not set up&rdquo;: that app&rsquo;s address or key isn&rsquo;t on the Hearth server.
        </p>
      )}
      {anyDown && (
        <p className="text-small text-fg-faint">
          &ldquo;Not answering&rdquo;: it didn&rsquo;t reply just now. Hearth keeps showing what it last heard and
          tries again every minute.
        </p>
      )}

    </div>
    </Tile>
  );
}
