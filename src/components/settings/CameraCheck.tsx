"use client";

import { useRef, useState } from "react";
import { CircleAlert, CircleCheck, ScanFace } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { useUpstream } from "@/hooks/useUpstream";
import { useIdleHold } from "@/hooks/useIdleReset";
import { CHECK_MS, type FaceCheckStatus, type FaceVerdict } from "@/lib/ember/types";

// Settings → Camera check: can the wall's camera make out a face well enough to
// tell who is standing there? Someone starts it, stands in front of the wall,
// and this says what the camera makes of them. The home server measures each
// still in memory and throws it away: the check keeps no picture and learns no
// face, and only numbers reach Hearth (src/lib/ember/faces.ts). Learning faces
// is Settings → Faces (FaceSettings).

async function getCheck(): Promise<FaceCheckStatus> {
  const res = await fetch("/api/ember/faces", { cache: "no-store" });
  if (!res.ok) throw new Error(`faces ${res.status}`);
  return (await res.json()) as FaceCheckStatus;
}

/** What a person standing there should read, for each verdict. */
const SAYS: Record<FaceVerdict, { line: string; good: boolean }> = {
  none: { line: "Looking… stand in front of the wall and face it.", good: false },
  far: { line: "I can see a face. Come a little closer.", good: false },
  dark: { line: "It’s too dark for the camera. Turn a light on.", good: false },
  blurry: { line: "A bit blurry. Hold still for a moment.", good: false },
  good: { line: "Got it! Your face is clear enough.", good: true },
  several: { line: "I can see more than one face.", good: true },
  unseen: { line: "The camera isn’t answering yet…", good: false },
};

const percent = (share: number) => `${Math.round(share * 100)}%`;

export function CameraCheck() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Once a second during a check; every few seconds while the home server isn't
  // watching (it is reconnecting after Hearth restarted), so the button comes back
  // by itself; otherwise slowly.
  const [pace, setPace] = useState(15_000);
  const wasRunning = useRef(false);
  const stopping = useRef(false);
  const { data, refetch } = useUpstream(getCheck, {
    intervalMs: pace,
    onData: (next) => {
      setPace(next.running ? 1000 : next.watching ? 15_000 : 3000);
      // A check that vanished with its tally: Hearth restarted (a new version going
      // live) and forgot it. Say so, instead of a bare "not watching".
      if (wasRunning.current && !next.running && !stopping.current && next.tally === null) {
        setNotice("Hearth restarted in the middle of the check. Start it again.");
      }
      if (next.running) setNotice(null);
      if (next.watching) setError(null);
      wasRunning.current = next.running;
    },
  });
  const running = data?.running ?? false;
  // Someone is standing and reading, not touching: don't go back to Today.
  useIdleHold(running, CHECK_MS);

  async function control(action: "start" | "stop") {
    setBusy(true);
    setError(null);
    setNotice(null);
    stopping.current = action === "stop";
    try {
      const res = await fetch("/api/ember/faces", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { error?: string } | null;
        setError(body?.error ?? "That didn’t work. Try again in a minute.");
      }
      if (action === "start" && res.ok) setPace(1000);
    } catch {
      // No answer at all (Wi-Fi, or Hearth restarting): say so, or the button just springs back.
      setError("Couldn’t reach Hearth. Try again in a minute.");
    } finally {
      setBusy(false);
      void refetch();
    }
  }

  if (!data) return <p className="text-body text-fg-soft">Checking…</p>;
  if (!data.configured) {
    return <p className="text-body text-fg-soft">This needs the home server&rsquo;s helper, which isn&rsquo;t set up.</p>;
  }

  const reading = data.reading;
  const says = reading ? SAYS[reading.verdict] : SAYS.none;
  const tally = data.tally;
  const Icon = says.good ? CircleCheck : running ? ScanFace : CircleAlert;

  return (
    <div className="flex flex-col gap-4">
      <p className="text-small text-fg-soft">
        Can the wall&rsquo;s camera see a face well enough to tell who&rsquo;s standing there? Start the check, stand in
        front of the wall and face it. The check keeps nothing and learns nobody&rsquo;s face (that&rsquo;s Faces): it only
        measures how big and clear a face is. It stops by itself after three minutes.
      </p>

      {running && (
        <div className={`flex items-center gap-4 rounded-2xl px-5 py-4 ${says.good ? "bg-good-soft" : "bg-fill"}`}>
          <Icon className={`size-10 shrink-0 ${says.good ? "text-good" : "text-fg-soft"}`} strokeWidth={2.2} aria-hidden />
          <div className="flex flex-col gap-1">
            <p className="font-display text-big leading-tight text-fg">{says.line}</p>
            {reading && reading.faces.length > 0 && (
              <p className="text-small text-fg-soft">
                {reading.faces
                  .map((f) => `face ${percent(f.size)} of the picture, ${Math.round(f.score * 100)}% sure`)
                  .join(" · ")}
              </p>
            )}
          </div>
        </div>
      )}

      {tally && tally.looks > 0 && (
        <p className="text-small text-fg-soft">
          {running ? "So far" : "Last check"}: a face in {tally.withFace} of {tally.looks} looks, clear enough in{" "}
          {tally.good}
          {tally.best !== null ? `. Closest: ${percent(tally.best)} of the picture.` : "."}
        </p>
      )}

      {notice && <p className="text-small text-fg">{notice}</p>}
      {!data.watching && !running ? (
        <p className="text-small text-fg-soft">
          The home server isn&rsquo;t watching the camera yet. After Hearth restarts this takes under a minute, and the
          button turns on by itself.
        </p>
      ) : (
        error && <p className="text-small text-bad">{error}</p>
      )}

      {running ? (
        <Button className="self-start" disabled={busy} onClick={() => void control("stop")}>
          Stop the check
        </Button>
      ) : (
        <Button
          variant="primary"
          className="self-start"
          disabled={busy || !data.watching}
          onClick={() => void control("start")}
        >
          <ScanFace className="size-5" strokeWidth={2.25} aria-hidden />
          Start the camera check
        </Button>
      )}
    </div>
  );
}
