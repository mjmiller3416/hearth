"use client";

import { useState } from "react";
import { CircleCheck, ScanFace } from "lucide-react";
import { Button, Toggle } from "@/components/ui/Button";
import { useUpstream } from "@/hooks/useUpstream";
import { useIdleHold } from "@/hooks/useIdleReset";
import { setPref, usePref } from "@/lib/prefs";
import { TEACH_MS, type FaceCheckStatus, type FaceVerdict } from "@/lib/ember/types";

// Faces: the wall switches to the page of whoever is standing in front of it
// (FaceSwitch in ScreenKeepers). Each person's face is taught at the wall,
// because that is where the camera is: Teach, then look at the screen for about
// ten seconds. The home server keeps a face print per person (numbers, not a
// picture); Hearth only learns who is known (src/lib/ember/faces.ts,
// ember_bridge/faces.py). Settings → People draws the Teach/Forget controls
// per person; this file holds the state behind them, the panel shown while
// someone is being taught, and This screen's on/off switch.

async function getFaces(): Promise<FaceCheckStatus> {
  const res = await fetch("/api/ember/faces", { cache: "no-store" });
  if (!res.ok) throw new Error(`faces ${res.status}`);
  return (await res.json()) as FaceCheckStatus;
}

/** What the person being taught should read, for each verdict of the last look. */
const TEACH_SAYS: Record<FaceVerdict, string> = {
  none: "Stand in front of the wall and look at the screen.",
  far: "Come a little closer.",
  dark: "It’s too dark. Turn a light on.",
  blurry: "Hold still for a moment.",
  good: "That’s it, keep looking at the screen.",
  several: "Just one person in front of the wall, please.",
  unseen: "Starting the camera…",
};

/** One person's face, as People shows it. */
export type FaceState = "known" | "partway" | "none";

export interface Faces {
  /** Null until the first read. */
  data: FaceCheckStatus | null;
  /** The bridge is set up at all; false hides the Face control. */
  configured: boolean;
  /** Why faces can't be taught right now (a sentence), or null when they can. */
  blocked: string | null;
  /** Where a person stands. */
  stateOf: (member: string) => FaceState;
  /** A request in flight (teach, stop, forget). */
  busy: boolean;
  error: string | null;
  teach: (member: string) => Promise<void>;
  stopTeach: () => Promise<void>;
  forget: (member: string) => Promise<void>;
}

/**
 * The faces' state and the three things People can do with them. Polls every
 * 0.7 s while someone is being taught, every few seconds while the home server
 * isn't watching (it is reconnecting), else every 15 s.
 */
export function useFaces(): Faces {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pace, setPace] = useState(15_000);
  const { data, refetch } = useUpstream(getFaces, {
    intervalMs: pace,
    onData: (next) => setPace(next.teach ? 700 : next.watching ? 15_000 : 3000),
  });
  // Someone is standing at the wall looking at it, not touching it.
  useIdleHold(data?.teach != null, TEACH_MS + 15_000);

  async function send(body: Record<string, string>) {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/ember/faces", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const answer = (await res.json().catch(() => null)) as { error?: string } | null;
        setError(answer?.error ?? "That didn’t work. Try again in a minute.");
      } else if (body.action === "teach") {
        setPace(700);
      }
    } catch {
      // No answer at all (Wi-Fi, or Hearth restarting): say so, or the button just springs back.
      setError("Couldn’t reach Hearth. Try again in a minute.");
    } finally {
      setBusy(false);
      void refetch();
    }
  }

  const known = data?.book?.members ?? {};
  let blocked: string | null = null;
  if (data && data.configured) {
    if (!data.watching) blocked = "The home server isn’t watching the camera right now. After Hearth restarts this takes under a minute.";
    else if (data.book && !data.book.available) blocked = "Face recognition isn’t installed on the home server yet.";
  }

  return {
    data,
    configured: data?.configured ?? false,
    blocked,
    stateOf: (member) => (known[member]?.ready ? "known" : known[member] ? "partway" : "none"),
    busy,
    error,
    teach: (member) => send({ action: "teach", member }),
    stopTeach: () => send({ action: "stop_teach" }),
    forget: (member) => send({ action: "forget", member }),
  };
}

/**
 * While someone is being taught: what they should do, and how far along it
 * is. After a teaching ends, one line saying it worked.
 */
export function FaceTeachPanel({ faces, nameOf }: { faces: Faces; nameOf: (key: string) => string }) {
  const teach = faces.data?.teach ?? null;
  if (!teach) {
    const taught = faces.data?.taught;
    return taught ? (
      <p className="flex items-center gap-1.5 text-small text-fg">
        <CircleCheck className="size-4 text-good" strokeWidth={2.4} aria-hidden />
        The wall knows {nameOf(taught.member)}&rsquo;s face now.
      </p>
    ) : null;
  }
  return (
    <div className={`flex items-center gap-4 rounded-2xl px-5 py-4 ${teach.verdict === "good" ? "bg-good-soft" : "bg-fill"}`}>
      <ScanFace className="size-10 shrink-0 text-fg-soft" strokeWidth={2.2} aria-hidden />
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <p className="font-display text-big leading-tight text-fg">
          {nameOf(teach.member)}: {TEACH_SAYS[teach.verdict ?? "unseen"]}
        </p>
        <div className="h-2 overflow-hidden rounded-full bg-fill-2" aria-hidden>
          <div
            className="h-full rounded-full bg-good transition-[width] duration-500"
            style={{ width: `${Math.min(100, (teach.looks / Math.max(1, teach.needed)) * 100)}%` }}
          />
        </div>
      </div>
      <Button size="sm" disabled={faces.busy} onClick={() => void faces.stopTeach()}>
        Stop
      </Button>
    </div>
  );
}

/** This screen: "Switch to whoever is in front" (`hearth.faceSwitch`, walls only). */
export function FaceSwitchRow() {
  const switchOff = usePref("faceSwitch") === "off";
  return (
    <div className="flex items-center justify-between gap-4">
      <div className="min-w-0">
        <p className="text-body text-fg">Switch to whoever is in front</p>
        <p className="text-small text-fg-faint">Opens their page when the camera sees them. Touching the screen always wins.</p>
      </div>
      <Toggle on={!switchOff} onChange={(on) => setPref("faceSwitch", on ? null : "off")} label="Switch to whoever is in front" />
    </div>
  );
}
