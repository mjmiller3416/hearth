"use client";

import { useState } from "react";
import { Mic, Music2, Pause, Play, SkipBack, SkipForward } from "lucide-react";
import { useEmber } from "@/components/ember/Ember";
import { IconButton } from "@/components/ui/Button";
import { Loading, NotConnected, Tile } from "@/components/ui/Tile";
import { ask, openPanel } from "@/lib/ember/client";
import { WAKE_WORD } from "@/lib/ember/types";
import { useMusic } from "./Music";

// What is playing, on Mitchell's page: the cover, the song, and previous /
// play-pause / next, through the frame's one music read (`useMusic`) and
// /api/music/control. Nothing playing: ask Penelope for some. No browsing and
// no library (spec D16: the account's playback scopes only).

export function MusicTile({ className = "" }: { className?: string }) {
  const { music, control } = useMusic();
  const ember = useEmber();
  const [note, setNote] = useState<string | null>(null);
  const now = music?.now ?? null;
  const item = now?.item ?? null;
  const act = (action: string) => void control(action).then(setNote);

  const canAsk = Boolean(ember.status?.configured);
  const askForMusic = () => {
    if (ember.phase !== "idle") return;
    if (!ember.status?.online || !ember.canListen) openPanel();
    else void ask();
  };

  return (
    <Tile tone="grape" title="Music" icon={Music2} watermark={Music2} className={className} bodyClassName="flex flex-col justify-center">
      {music === null ? (
        <Loading rows={2} />
      ) : !music.connected ? (
        <NotConnected app="Spotify" what="What's playing" compact />
      ) : !now ? (
        <div className="flex items-center gap-4">
          {canAsk && (
            <button
              type="button"
              onClick={askForMusic}
              aria-label={`Ask ${WAKE_WORD} for music`}
              className="flex size-16 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent transition-transform active:scale-90"
            >
              <Mic className="size-7" strokeWidth={2.2} aria-hidden />
            </button>
          )}
          <div className="min-w-0">
            <p className="font-display text-big leading-tight text-fg">Nothing playing</p>
            <p className="text-body text-fg-soft">
              {canAsk ? `Ask ${WAKE_WORD} for music.` : "Start some music in Spotify."}
            </p>
          </div>
        </div>
      ) : (
        <div className="flex min-h-0 flex-col gap-4">
          <div className="flex min-w-0 items-center gap-4">
            <div
              className="flex size-20 shrink-0 items-center justify-center rounded-2xl bg-fill bg-cover bg-center"
              style={item?.art ? { backgroundImage: `url("${item.art}")`, backgroundColor: "#1f2937" } : undefined}
              role="img"
              aria-label={item?.album ? `Cover of ${item.album}` : "No cover"}
            >
              {!item?.art && <Music2 className="size-8 text-fg-faint" strokeWidth={2} aria-hidden />}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate font-display text-big leading-tight text-fg">{item?.name ?? "Something is playing"}</p>
              {item?.by && <p className="truncate text-body text-fg-soft">{item.by}</p>}
              <p className="truncate text-small text-fg-faint">
                {now.playing ? "On" : "Paused on"} {now.speaker?.name ?? "Spotify"}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            <IconButton label="Previous song" variant="secondary" className="size-12" onClick={() => act("previous")}>
              <SkipBack className="size-5" strokeWidth={2.25} aria-hidden />
            </IconButton>
            <IconButton
              label={now.playing ? "Pause" : "Play"}
              variant="primary"
              className="size-14"
              onClick={() => act(now.playing ? "pause" : "resume")}
            >
              {now.playing ? (
                <Pause className="size-6" strokeWidth={2.25} aria-hidden />
              ) : (
                <Play className="size-6 translate-x-0.5" strokeWidth={2.25} aria-hidden />
              )}
            </IconButton>
            <IconButton label="Next song" variant="secondary" className="size-12" onClick={() => act("next")}>
              <SkipForward className="size-5" strokeWidth={2.25} aria-hidden />
            </IconButton>
          </div>
          {note && (
            <p role="status" className="text-small text-bad">
              {note}
            </p>
          )}
        </div>
      )}
    </Tile>
  );
}
