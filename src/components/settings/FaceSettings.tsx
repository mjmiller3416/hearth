"use client";

import { useState } from "react";
import { CircleCheck, ScanFace, Trash2 } from "lucide-react";
import { useHousehold } from "@/components/app/Household";
import { Avatar } from "@/components/ui/Avatar";
import { Button, Toggle } from "@/components/ui/Button";
import { useUpstream } from "@/hooks/useUpstream";
import { useIdleHold } from "@/hooks/useIdleReset";
import { setPref, useDeviceClass, usePref } from "@/lib/prefs";
import { TEACH_MS, type FaceCheckStatus, type FaceVerdict } from "@/lib/ember/types";

// Settings → Faces: teach the wall each person's face, so it switches to the
// page of whoever is standing in front of it (FaceSwitch in ScreenKeepers).
// Teaching happens at the wall, because that is where the camera is: press
// Teach, look at the screen for about ten seconds. The home server keeps a face
// print per person (numbers, not a picture); Hearth only learns who is known
// (src/lib/ember/faces.ts, ember_bridge/faces.py).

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

export function FaceSettings() {
  const { members } = useHousehold();
  const device = useDeviceClass();
  const switchOff = usePref("faceSwitch") === "off";
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  // Every half second while someone is being taught, otherwise slowly.
  const [pace, setPace] = useState(15_000);
  const { data, refetch } = useUpstream(getFaces, {
    intervalMs: pace,
    onData: (next) => setPace(next.teach ? 700 : next.watching ? 15_000 : 3000),
  });
  const teach = data?.teach ?? null;
  // Someone is standing at the wall looking at it, not touching it.
  useIdleHold(teach !== null, TEACH_MS + 15_000);

  async function send(body: Record<string, string>, key: string) {
    setBusy(key);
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
      setBusy(null);
      setConfirming(null);
      void refetch();
    }
  }

  if (!data) return <p className="text-body text-fg-soft">Checking…</p>;
  if (!data.configured) {
    return <p className="text-body text-fg-soft">This needs the home server&rsquo;s helper, which isn&rsquo;t set up.</p>;
  }

  const known = data.book?.members ?? {};
  const readyAt = data.book?.readyAt ?? 15;
  const nameOf = (key: string) => members.find((m) => m.key === key)?.name ?? key;
  const teachingName = teach ? nameOf(teach.member) : null;

  let note: string | null = null;
  if (!data.watching) {
    note = "The home server isn’t watching the camera right now. After Hearth restarts this takes under a minute.";
  } else if (data.book && !data.book.available) {
    note = "Face recognition isn’t installed on the home server yet.";
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-small text-fg-soft">
        The wall switches to the page of whoever is standing in front of it. Teach it each person&rsquo;s face: stand in
        front of the wall, press Teach and look at the screen for about ten seconds. The home server keeps what it learns
        (not a picture); &ldquo;Forget&rdquo; deletes it.
      </p>

      {teach && (
        <div className={`flex items-center gap-4 rounded-2xl px-5 py-4 ${teach.verdict === "good" ? "bg-good-soft" : "bg-fill"}`}>
          <ScanFace className="size-10 shrink-0 text-fg-soft" strokeWidth={2.2} aria-hidden />
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <p className="font-display text-big leading-tight text-fg">
              {teachingName}: {TEACH_SAYS[teach.verdict ?? "unseen"]}
            </p>
            <p className="text-small text-fg-soft">
              {teach.looks} of {teach.needed} good looks
            </p>
            <div className="h-2 overflow-hidden rounded-full bg-fill-2" aria-hidden>
              <div
                className="h-full rounded-full bg-good transition-[width] duration-500"
                style={{ width: `${Math.min(100, (teach.looks / Math.max(1, teach.needed)) * 100)}%` }}
              />
            </div>
          </div>
          <Button size="sm" disabled={busy !== null} onClick={() => void send({ action: "stop_teach" }, "stop")}>
            Stop
          </Button>
        </div>
      )}

      {!teach && data.taught && (
        <p className="flex items-center gap-1.5 text-small text-fg">
          <CircleCheck className="size-4 text-good" strokeWidth={2.4} aria-hidden />
          The wall knows {nameOf(data.taught.member)}&rsquo;s face now.
        </p>
      )}

      {/* While someone is being taught the list steps aside: its buttons can't be used
          then, and on the wall the card must still fit the page. */}
      {teach ? null : note ? (
        <p className="text-small text-fg-soft">{note}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {members.map((m) => {
            const entry = known[m.key];
            const ready = entry?.ready ?? false;
            return (
              <li key={m.key} className="flex flex-wrap items-center gap-3 rounded-2xl bg-fill px-3 py-2.5">
                <Avatar name={m.name} color={m.color} size="sm" />
                <div className="min-w-0 flex-1">
                  <p className="text-body font-semibold text-fg">{m.name}</p>
                  <p className="flex items-center gap-1.5 text-small text-fg-soft">
                    {ready && <CircleCheck className="size-4 text-good" strokeWidth={2.4} aria-hidden />}
                    {ready
                      ? `Knows this face (${entry!.prints} looks)`
                      : entry
                        ? `Part way: ${entry.prints} of ${readyAt} looks`
                        : "Not taught yet"}
                  </p>
                </div>
                {confirming === m.key ? (
                  <div className="flex items-center gap-2">
                    <span className="text-small text-fg">Forget {m.name}&rsquo;s face?</span>
                    <Button size="sm" variant="secondary" onClick={() => setConfirming(null)} disabled={busy !== null}>
                      Keep
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      disabled={busy !== null}
                      onClick={() => void send({ action: "forget", member: m.key }, m.key)}
                    >
                      Forget
                    </Button>
                  </div>
                ) : (
                  <div className="flex items-center gap-2">
                    {entry && (
                      <Button size="sm" variant="ghost" onClick={() => setConfirming(m.key)} aria-label={`Forget ${m.name}'s face`}>
                        <Trash2 className="size-4" strokeWidth={2.25} aria-hidden />
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant={ready ? "secondary" : "primary"}
                      disabled={busy !== null || teach !== null}
                      onClick={() => void send({ action: "teach", member: m.key }, m.key)}
                    >
                      <ScanFace className="size-4" strokeWidth={2.25} aria-hidden />
                      {ready ? "Teach more" : "Teach"}
                    </Button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {error && <p className="text-small text-bad">{error}</p>}

      {device === "wall" && (
        <div className="flex items-center justify-between gap-4 border-t border-line pt-4">
          <div>
            <p className="text-body font-semibold text-fg">Switch to whoever is in front</p>
            <p className="text-small text-fg-soft">On this screen. Touching it always wins.</p>
          </div>
          <Toggle on={!switchOff} onChange={(on) => setPref("faceSwitch", on ? null : "off")} label="Switch to whoever is in front" />
        </div>
      )}
    </div>
  );
}
