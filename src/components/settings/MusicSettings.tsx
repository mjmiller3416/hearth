"use client";

import { useCallback, useState } from "react";
import { CircleAlert, CircleCheck, RefreshCw } from "lucide-react";
import { useMusic, useScreenSpeaker, useScreenSpeakerName } from "@/components/music/Music";
import { Button, Toggle } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetFooter, SheetHeader } from "@/components/ui/Sheet";
import { useUpstream } from "@/hooks/useUpstream";
import { WAKE_WORD } from "@/lib/ember/types";
import { setPref, useDeviceClass, useMounted, usePref } from "@/lib/prefs";
import { activateScreenSpeaker, whenScreenSpeakerReady } from "@/lib/spotify/screenSpeaker";
import type { SpeakersPayload } from "@/lib/spotify/types";

// Music in Settings, in three places: the usual speaker (Sound & music), "Play
// music on this screen" (This screen) and the Spotify sign-in itself (Setup's
// status list: `SpotifyAccount`, `SpotifyAction`).

/** What the address says after coming back from Spotify's sign-in (?music=…). */
const OUTCOMES: Record<string, { good: boolean; text: string }> = {
  connected: { good: true, text: "Spotify is connected." },
  declined: { good: false, text: "The Spotify sign-in was cancelled." },
  expired: { good: false, text: "That sign-in ran out of time, or was finished in a different browser. Try again." },
  failed: { good: false, text: "Spotify didn't finish the sign-in. Check the app's secret and redirect address on the server." },
  setup: { good: false, text: "Music isn't set up on the server yet." },
};

async function getSpeakers(): Promise<SpeakersPayload> {
  const res = await fetch("/api/music/speakers", { cache: "no-store" });
  if (!res.ok) throw new Error(`/api/music/speakers ${res.status}`);
  return res.json() as Promise<SpeakersPayload>;
}

/** A plain link: the browser itself has to go to Spotify and come back. */
function ConnectLink() {
  return (
    <a
      href="/api/music/connect"
      className="inline-flex min-h-9 shrink-0 items-center justify-center rounded-full bg-accent px-3.5 text-small font-semibold text-on-accent active:opacity-85"
    >
      Connect Spotify
    </a>
  );
}

/** Sound & music → Usual speaker: where music goes when nobody names a speaker. */
export function UsualSpeaker() {
  const mounted = useMounted();
  const { music, refetch } = useMusic();
  const outcome = mounted ? (OUTCOMES[new URLSearchParams(window.location.search).get("music") ?? ""] ?? null) : null;

  if (!music) return <p className="text-body text-fg-soft">Checking…</p>;
  return (
    <div className="space-y-3">
      {outcome && (
        <p className="flex items-start gap-2.5 text-body text-fg">
          {outcome.good ? (
            <CircleCheck className="mt-0.5 size-5 shrink-0 text-good" strokeWidth={2.4} aria-hidden />
          ) : (
            <CircleAlert className="mt-0.5 size-5 shrink-0 text-bad" strokeWidth={2.4} aria-hidden />
          )}
          {outcome.text}
        </p>
      )}
      {!music.configured ? (
        <p className="text-body text-fg-soft">Music isn&rsquo;t set up on the server (see Setup).</p>
      ) : !music.connected ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-body text-fg-soft">Connect Spotify to play music by asking {WAKE_WORD}.</p>
          <ConnectLink />
        </div>
      ) : (
        <SpeakerChoice defaultId={music.defaultSpeaker?.id ?? null} defaultName={music.defaultSpeaker?.name ?? null} refetch={refetch} />
      )}
    </div>
  );
}

function SpeakerChoice({
  defaultId,
  defaultName,
  refetch,
}: {
  defaultId: string | null;
  defaultName: string | null;
  refetch: () => Promise<void>;
}) {
  const speakers = useUpstream<SpeakersPayload>(getSpeakers, { intervalMs: 60_000 });
  const reloadSpeakers = speakers.refetch;
  const list = speakers.data?.speakers ?? null;
  // A choice that didn't take: said, instead of the buttons just springing back.
  const [problem, setProblem] = useState<string | null>(null);

  const choose = useCallback(
    async (id: string | null) => {
      setProblem(null);
      const res = await fetch("/api/music/speakers", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ id }),
      }).catch(() => null);
      if (!res?.ok) {
        setProblem(res?.status === 404 ? "That speaker isn’t showing any more. Check again." : "That didn’t save. Try again in a minute.");
      }
      await Promise.all([refetch(), reloadSpeakers()]);
    },
    [refetch, reloadSpeakers],
  );

  // The usual speaker may not be switched on right now: still show it as the choice.
  const usualIsShowing = list?.some((s) => s.isDefault) ?? false;

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-3">
        <p className="text-small text-fg-faint">Where music plays when nobody names a speaker.</p>
        <Button size="sm" variant="ghost" onClick={() => void reloadSpeakers()}>
          <RefreshCw className="size-4" strokeWidth={2.25} aria-hidden />
          Check again
        </Button>
      </div>
      {list === null ? (
        <p className="text-small text-fg-soft">{speakers.failed ? "The speakers can’t be listed right now." : "Looking for speakers…"}</p>
      ) : (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Usual speaker">
          {list.map((s) => (
            <Button key={s.id} size="sm" variant={s.isDefault ? "primary" : "secondary"} aria-pressed={s.isDefault} onClick={() => void choose(s.id)}>
              {s.name}
            </Button>
          ))}
          {defaultId && !usualIsShowing && (
            <Button size="sm" variant="primary" aria-pressed disabled>
              {defaultName} (not showing)
            </Button>
          )}
          <Button size="sm" variant={defaultId ? "secondary" : "primary"} aria-pressed={!defaultId} onClick={() => void choose(null)}>
            Whichever is playing
          </Button>
        </div>
      )}
      {problem && <p className="text-small text-bad">{problem}</p>}
    </div>
  );
}

/**
 * Setup → Connected apps' Spotify row, under its name: the account and the
 * date Spotify wants the sign-in again by (or `fallback` when not signed in),
 * and Spotify's own complaint when it has one.
 */
export function SpotifyAccount({ fallback }: { fallback: string }) {
  const { music } = useMusic();
  if (!music?.connected) return <>{fallback}</>;
  const ends = music.signInEnds
    ? new Date(music.signInEnds).toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" })
    : null;
  return (
    <>
      {music.account ? `Signed in as ${music.account}` : "Signed in"}
      {ends ? `, again by ${ends}` : ""}
      {music.error && <span className="block text-bad">{music.error}</span>}
    </>
  );
}

/**
 * Setup → Connected apps' Spotify row, right side: Connect (a plain link: the
 * browser goes to Spotify and comes back), or Disconnect, asked once more in
 * a small sheet first.
 */
export function SpotifyAction() {
  const { music, refetch } = useMusic();
  const [leaving, setLeaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const disconnect = async () => {
    setBusy(true);
    setProblem(null);
    const res = await fetch("/api/music/connect", { method: "DELETE" }).catch(() => null);
    setBusy(false);
    if (!res?.ok) {
      setProblem("Couldn’t disconnect just now. Try again in a minute.");
      return;
    }
    setLeaving(false);
    await refetch();
  };

  if (!music?.configured) return null;
  if (!music.connected) return <ConnectLink />;
  return (
    <>
      <Button size="sm" variant="secondary" onClick={() => setLeaving(true)}>
        Disconnect
      </Button>
      {leaving && (
        <Sheet label="Disconnect Spotify" onClose={() => setLeaving(false)} size="sm">
          <SheetHeader title="Disconnect Spotify?" onClose={() => setLeaving(false)} />
          <SheetBody contentClassName="space-y-2">
            <p className="text-body text-fg">Spotify is signed out of Hearth on every screen, and {WAKE_WORD} can&rsquo;t play music until it is connected again.</p>
            {problem && <p className="text-small text-bad">{problem}</p>}
          </SheetBody>
          <SheetFooter>
            <Button variant="danger" disabled={busy} onClick={() => void disconnect()}>
              Disconnect
            </Button>
            <Button variant="secondary" onClick={() => setLeaving(false)}>
              Keep it
            </Button>
          </SheetFooter>
        </Sheet>
      )}
    </>
  );
}

/**
 * This screen → "Play music on this screen", under a rule, once Spotify is
 * connected (nothing to register with before that).
 */
export function ScreenSpeakerSetting() {
  const { music, refetch } = useMusic();
  if (!music?.configured || !music.connected) return null;
  return (
    <div className="border-t border-line pt-4">
      <ThisScreen usualName={music.defaultSpeaker?.name ?? null} refresh={refetch} />
    </div>
  );
}

/**
 * "Play music on this screen": per device, off until someone turns it on here.
 * On the wall, turning it on also makes the wall the usual speaker (that is
 * what the switch is for there); on a phone or laptop that stays a choice.
 */
function ThisScreen({ usualName, refresh }: { usualName: string | null; refresh: () => Promise<unknown> }) {
  const on = usePref("musicSpeaker") === "on";
  const name = useScreenSpeakerName();
  const wall = useDeviceClass() === "wall";
  const speaker = useScreenSpeaker();
  const registered = on && (speaker.status === "ready" || speaker.status === "needs-tap");
  // The usual speaker is remembered by name too: this screen's id changes with every page load.
  const isUsual = usualName === name;

  /** Make this screen where music goes when nobody names a speaker. */
  const makeUsual = useCallback(async () => {
    const id = await whenScreenSpeakerReady(30_000);
    if (!id) return;
    // Spotify can take a moment to list a screen that has only just registered.
    // The name goes too: Spotify lists a screen under an id of its own, never
    // the one the in-page player reports, so by id alone this never matched.
    for (let attempt = 0; attempt < 5; attempt++) {
      const res = await fetch("/api/music/speakers", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ id, name }),
      }).catch(() => null);
      if (res?.ok) break;
      await new Promise((r) => setTimeout(r, 2000));
    }
    await refresh();
  }, [refresh, name]);

  const words =
    !on || speaker.status === "off"
      ? "Off. Music plays on other speakers only."
      : speaker.status === "starting"
        ? (speaker.detail ?? "Starting…")
        : speaker.status === "needs-tap"
          ? "On. Touch the screen once so the music can play."
          : speaker.status === "ready"
            ? isUsual
              ? `On, and the usual speaker (“${name}”).`
              : `On. Listed among the speakers as “${name}”.`
            : (speaker.detail ?? "This screen can’t play right now.");
  const bad = on && (speaker.status === "unsupported" || speaker.status === "refused");
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-4">
        <span className="text-body text-fg">Play music on this screen</span>
        <Toggle
          on={on}
          label="Play music on this screen"
          onChange={(next) => {
            setPref("musicSpeaker", next ? "on" : null);
            if (!next) return;
            // This tap is the touch the browser wants before it lets a page make sound.
            setTimeout(activateScreenSpeaker, 1500);
            if (wall) void makeUsual();
          }}
        />
      </div>
      <p className={`text-small ${bad ? "text-bad" : "text-fg-faint"}`}>{words}</p>
      {registered && !isUsual && (
        <div className="pt-1">
          <Button size="sm" variant="secondary" onClick={() => void makeUsual()}>
            Make this the usual speaker
          </Button>
        </div>
      )}
    </div>
  );
}
