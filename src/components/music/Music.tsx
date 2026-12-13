"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { AudioLines, Music2, Pause, Play, SkipBack, SkipForward, Speaker as SpeakerIcon, Volume1, Volume2 } from "lucide-react";
import { useEmber } from "@/components/ember/Ember";
import { Button, IconButton } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { useUpstream } from "@/hooks/useUpstream";
import { EMBER_CHANGED_EVENT, EMBER_ONE_VOLUME_EVENT, EMBER_QUIET_END_EVENT } from "@/lib/ember/types";
import { useDeviceClass, useMounted, usePref } from "@/lib/prefs";
import {
  activateScreenSpeaker,
  checkScreenSpeaker,
  duckScreenSpeaker,
  getScreenSpeaker,
  restScreenSpeaker,
  SCREEN_SPEAKER_OFF,
  startScreenSpeaker,
  stopScreenSpeaker,
  subscribeScreenSpeaker,
  type ScreenSpeakerState,
} from "@/lib/spotify/screenSpeaker";
import { SCREEN_SPEAKER_NAMES, type MusicPayload, type NowPlaying, type Speaker, type SpeakersPayload } from "@/lib/spotify/types";

// Music on screen. It is asked for out loud ("Ember, play some jazz"); what
// the screens add is a way to see what is on and to quiet it by touch when the
// room is too loud to be heard: a small button in the bar while something is
// playing, and a sheet with the cover, pause, skip, volume and the speakers.
//
// Nothing shows until Spotify is connected and something is playing.

/** How often a screen asks what is on: while music plays, while it doesn't, and when Spotify isn't connected. */
const REFRESH_MS = { playing: 10_000, quiet: 30_000, off: 5 * 60_000 };
/** Spotify takes a moment to act on a command: look again at these delays after one. */
const SETTLE_AT_MS = [700, 2200, 5000];

async function getMusic(): Promise<MusicPayload> {
  const res = await fetch("/api/music", { cache: "no-store" });
  if (!res.ok) throw new Error(`/api/music ${res.status}`);
  return res.json() as Promise<MusicPayload>;
}

interface MusicValue {
  /** Null until the first answer. */
  music: MusicPayload | null;
  refetch: () => Promise<void>;
  /** Run one control; resolves to a sentence when it was refused, else null. */
  control: (action: string, extra?: Record<string, unknown>) => Promise<string | null>;
}

const MusicContext = createContext<MusicValue>({ music: null, refetch: async () => {}, control: async () => null });

export const useMusic = () => useContext(MusicContext);

/** One read of the music for the whole frame (the bar's button, its sheet and Settings share it). */
export function MusicProvider({ children }: { children: ReactNode }) {
  const mounted = useMounted();
  const [every, setEvery] = useState(REFRESH_MS.quiet);
  const onData = useCallback(
    (m: MusicPayload) => setEvery(!m.connected ? REFRESH_MS.off : m.now ? REFRESH_MS.playing : REFRESH_MS.quiet),
    [],
  );
  const state = useUpstream<MusicPayload>(getMusic, { enabled: mounted, intervalMs: every, onData });
  const { refetch } = state;

  const settle = useCallback(() => {
    for (const ms of SETTLE_AT_MS) setTimeout(() => void refetch(), ms);
  }, [refetch]);

  // Ember changed the music by voice: the hook refetches at once, and this looks again as it settles.
  useEffect(() => {
    const onChanged = (e: Event) => {
      if ((e as CustomEvent<{ areas?: string[] }>).detail?.areas?.includes("music")) settle();
    };
    window.addEventListener(EMBER_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(EMBER_CHANGED_EVENT, onChanged);
  }, [settle]);

  const control = useCallback(
    async (action: string, extra: Record<string, unknown> = {}) => {
      const res = await fetch("/api/music/control", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action, ...extra }),
      }).catch(() => null);
      settle();
      if (!res) return "Hearth can't be reached right now.";
      if (res.ok) return null;
      const body = (await res.json().catch(() => null)) as { error?: unknown } | null;
      return typeof body?.error === "string" ? body.error : "That didn't work.";
    },
    [settle],
  );

  const value = useMemo(() => ({ music: state.data, refetch, control }), [state.data, refetch, control]);
  return (
    <MusicContext.Provider value={value}>
      {children}
      <ScreenSpeakerMount connected={state.data?.connected ?? false} />
    </MusicContext.Provider>
  );
}

/** True while something is playing or paused (the bar makes room for the button). */
export function useMusicShowing(): boolean {
  return Boolean(useMusic().music?.now);
}

// ── This screen as a speaker ──

/** This screen's state as a Spotify speaker, live. */
export function useScreenSpeaker(): ScreenSpeakerState {
  return useSyncExternalStore(subscribeScreenSpeaker, getScreenSpeaker, () => SCREEN_SPEAKER_OFF);
}

/** The name this screen takes among Spotify's speakers. */
export function useScreenSpeakerName(): string {
  return SCREEN_SPEAKER_NAMES[useDeviceClass()];
}

/**
 * Keeps "Play music on this screen" true to its switch: registers the page
 * with Spotify while it is on and Spotify is connected (lib/spotify/screenSpeaker
 * keeps it registered), and turns the music down while Ember is listening or
 * talking. When Penelope couldn't find the usual speaker she stamps "speakers",
 * and this screen checks at once that Spotify still has it.
 */
function ScreenSpeakerMount({ connected }: { connected: boolean }) {
  const mounted = useMounted();
  const on = usePref("musicSpeaker") === "on";
  const name = useScreenSpeakerName();
  const busy = useEmber().phase !== "idle";
  const speaker = useScreenSpeaker();

  useEffect(() => {
    if (!mounted || !on || !connected) return;
    void startScreenSpeaker(name);
    return () => stopScreenSpeaker();
  }, [mounted, on, connected, name]);

  useEffect(() => {
    if (!mounted || !on || !connected) return;
    const onChanged = (e: Event) => {
      if ((e as CustomEvent<{ areas?: string[] }>).detail?.areas?.includes("speakers")) void checkScreenSpeaker(true);
    };
    window.addEventListener(EMBER_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(EMBER_CHANGED_EVENT, onChanged);
  }, [mounted, on, connected]);

  useEffect(() => {
    duckScreenSpeaker(busy);
  }, [busy]);

  useEffect(() => {
    // A turn that ended without a word (music started, paused, skipped): full volume at once.
    const onQuietEnd = () => duckScreenSpeaker(false, true);
    window.addEventListener(EMBER_QUIET_END_EVENT, onQuietEnd);
    // The screen's own volume is the room's knob: the player keeps to its usual level.
    window.addEventListener(EMBER_ONE_VOLUME_EVENT, restScreenSpeaker);
    return () => {
      window.removeEventListener(EMBER_QUIET_END_EVENT, onQuietEnd);
      window.removeEventListener(EMBER_ONE_VOLUME_EVENT, restScreenSpeaker);
    };
  }, []);

  if (!mounted || speaker.status !== "needs-tap") return null;
  // Music was sent here and the browser is holding the sound back until the
  // page is touched. Any touch anywhere does it; this says so, on every page.
  return createPortal(
    <button
      type="button"
      onClick={activateScreenSpeaker}
      className="paper fixed left-1/2 top-5 z-[70] flex -translate-x-1/2 items-center gap-3 rounded-full px-6 py-3.5 text-body font-semibold text-fg shadow-xl active:scale-95"
    >
      <Music2 className="size-5 shrink-0 text-accent" strokeWidth={2.4} aria-hidden />
      Touch the screen so the music can play
    </button>,
    document.body,
  );
}

// ── The bar's button and its sheet ──

const describe = (now: NowPlaying) => (now.item ? `${now.item.name}${now.item.by ? ` by ${now.item.by}` : ""}` : "Music");

/** A round button in the bar while music is on; tap for the controls. */
export function MusicChip({ className = "" }: { className?: string }) {
  const now = useMusic().music?.now ?? null;
  const [open, setOpen] = useState(false);
  if (!now) return null;
  const Icon = now.playing ? AudioLines : Music2;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`${describe(now)}${now.playing ? "" : ", paused"}. Show music controls`}
        className={`dock flex size-12 shrink-0 items-center justify-center rounded-full active:scale-95 ${className}`}
      >
        <Icon className={`size-5 ${now.playing ? "text-spark" : "text-fg-soft"}`} strokeWidth={2.4} aria-hidden />
      </button>
      {open && <MusicSheet now={now} onClose={() => setOpen(false)} />}
    </>
  );
}

function MusicSheet({ now, onClose }: { now: NowPlaying; onClose: () => void }) {
  const { control } = useMusic();
  const wall = useDeviceClass() === "wall";
  /** What the last tap was refused with, if it was. */
  const [note, setNote] = useState<string | null>(null);
  /** The speakers to move to, once asked for. */
  const [speakers, setSpeakers] = useState<Speaker[] | null>(null);
  const [choosing, setChoosing] = useState(false);

  const act = (action: string, extra?: Record<string, unknown>) => void control(action, extra).then(setNote);
  const showSpeakers = async () => {
    setChoosing(true);
    const res = await fetch("/api/music/speakers", { cache: "no-store" }).catch(() => null);
    const body = res?.ok ? ((await res.json().catch(() => null)) as SpeakersPayload | null) : null;
    setSpeakers(body?.speakers ?? []);
  };

  const item = now.item;
  const volume = now.speaker?.volume ?? null;
  return (
    <Sheet label="Music" onClose={onClose} size="sm">
      <SheetHeader title="Music" onClose={onClose} />
      <SheetBody>
        <div className="flex items-center gap-4">
          <div
            className="flex size-24 shrink-0 items-center justify-center rounded-2xl bg-fill bg-cover bg-center"
            style={item?.art ? { backgroundImage: `url("${item.art}")`, backgroundColor: "#1f2937" } : undefined}
            role="img"
            aria-label={item?.album ? `Cover of ${item.album}` : "No cover"}
          >
            {!item?.art && <Music2 className="size-8 text-fg-faint" strokeWidth={2} aria-hidden />}
          </div>
          <div className="min-w-0 flex-1">
            <p className="truncate font-display text-big leading-tight text-fg">{item?.name ?? "Something is playing"}</p>
            {item?.by && <p className="truncate text-body text-fg-soft">{item.by}</p>}
            {/* Spotify asks that its covers and titles say where they come from, and link there. */}
            <p className="mt-1 text-small text-fg-faint">
              {item?.url && !wall ? (
                <a href={item.url} target="_blank" rel="noreferrer" className="underline underline-offset-2">
                  On Spotify
                </a>
              ) : (
                "On Spotify"
              )}
            </p>
          </div>
        </div>

        <div className="mt-6 flex items-center justify-center gap-5">
          <IconButton label="Previous song" variant="secondary" className="size-14" onClick={() => act("previous")}>
            <SkipBack className="size-6" strokeWidth={2.25} aria-hidden />
          </IconButton>
          <IconButton
            label={now.playing ? "Pause" : "Play"}
            variant="primary"
            className="size-20"
            onClick={() => act(now.playing ? "pause" : "resume")}
          >
            {now.playing ? (
              <Pause className="size-8" strokeWidth={2.25} aria-hidden />
            ) : (
              <Play className="size-8 translate-x-0.5" strokeWidth={2.25} aria-hidden />
            )}
          </IconButton>
          <IconButton label="Next song" variant="secondary" className="size-14" onClick={() => act("next")}>
            <SkipForward className="size-6" strokeWidth={2.25} aria-hidden />
          </IconButton>
        </div>

        {volume !== null && (
          <div className="mt-5 flex items-center justify-center gap-4">
            <IconButton label="Quieter" variant="secondary" onClick={() => act("quieter")}>
              <Volume1 className="size-5" strokeWidth={2.25} aria-hidden />
            </IconButton>
            <span className="w-16 text-center font-display text-lead tabular-nums text-fg" aria-label={`Volume ${volume} percent`}>
              {volume}
            </span>
            <IconButton label="Louder" variant="secondary" onClick={() => act("louder")}>
              <Volume2 className="size-5" strokeWidth={2.25} aria-hidden />
            </IconButton>
          </div>
        )}

        {note && (
          <p role="status" className="mt-4 text-center text-small text-bad">
            {note}
          </p>
        )}

        <div className="mt-6 border-t border-line pt-4">
          {!choosing ? (
            <button
              type="button"
              onClick={() => void showSpeakers()}
              className="flex w-full items-center gap-3 rounded-2xl bg-fill px-4 py-3 text-left active:bg-fill-2"
            >
              <SpeakerIcon className="size-5 shrink-0 text-fg-soft" strokeWidth={2.2} aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="block text-small text-fg-soft">Playing on</span>
                <span className="block truncate text-body text-fg">{now.speaker?.name ?? "a speaker"}</span>
              </span>
              <span className="text-small font-semibold text-accent">Change</span>
            </button>
          ) : speakers === null ? (
            <p className="text-small text-fg-soft">Looking for speakers…</p>
          ) : speakers.length === 0 ? (
            <p className="text-small text-fg-soft">No other speaker is showing. Open Spotify on the one you want.</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {speakers.map((s) => (
                <li key={s.id}>
                  <Button
                    variant={s.active ? "primary" : "secondary"}
                    className="w-full justify-start"
                    onClick={() => {
                      if (!s.active) act("move", { speaker: s.name });
                      setChoosing(false);
                    }}
                  >
                    <SpeakerIcon className="size-5" strokeWidth={2.2} aria-hidden />
                    <span className="truncate">{s.name}</span>
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </SheetBody>
    </Sheet>
  );
}
