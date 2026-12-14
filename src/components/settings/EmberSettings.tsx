"use client";

import { CircleAlert, CircleCheck, CircleDashed, Mic } from "lucide-react";
import { useEmber } from "@/components/ember/Ember";
import { Button } from "@/components/ui/Button";
import { ask } from "@/lib/ember/client";
import { WAKE_WORD } from "@/lib/ember/types";
import { VoiceSettings } from "./VoiceSettings";

// Settings → Penelope: whether the voice assistant is connected. No screen
// listens for her name itself: the puck does (Mitchell, 2026-12-13, removed
// the per-screen "Listen for Penelope" switch); a screen listens after a tap.
// Teaching voices is its own card (`EmberVoices`, below).

export function EmberSettings() {
  const { status, canListen, micBlocked } = useEmber();

  if (!status) return <p className="text-body text-fg-soft">Checking…</p>;
  if (!status.configured) {
    return (
      <p className="text-body text-fg-soft">
        {WAKE_WORD} is Hearth&rsquo;s voice: ask for the calendar, a timer, the shopping list or the lights, out
        loud. It isn&rsquo;t set up yet. It needs its helper running on the home server (see the README).
      </p>
    );
  }

  const StatusIcon = status.online ? CircleCheck : CircleAlert;
  return (
    <div className="flex flex-col gap-5">
      <p className="flex items-center gap-2.5 text-body text-fg">
        <StatusIcon className={`size-5 shrink-0 ${status.online ? "text-good" : "text-bad"}`} strokeWidth={2.4} aria-hidden />
        {status.online
          ? `${WAKE_WORD} is ready. Tap the microphone in the bar and ask.`
          : `${WAKE_WORD} can\u2019t reach the home server right now.`}
      </p>
      {micBlocked && (
        <p className="text-small text-bad">
          This browser is blocking the microphone, so {WAKE_WORD} can&rsquo;t hear on this screen. In a kiosk
          browser, turn on microphone access for web pages in its settings and give the app Android&rsquo;s
          microphone permission, then reload. Until then, tap the microphone and type your question.
        </p>
      )}

      {canListen && status.online && (
        <Button variant="primary" className="self-start" onClick={() => void ask()}>
          <Mic className="size-5" strokeWidth={2.25} aria-hidden />
          Try it
        </Button>
      )}
      {!status.online && (
        <p className="flex items-start gap-2 text-small text-fg-soft">
          <CircleDashed className="mt-0.5 size-4 shrink-0" strokeWidth={2.2} aria-hidden />
          Its helper on the home server checks in every few seconds. If this stays for more than a minute, the
          helper or the server is down.
        </p>
      )}

    </div>
  );
}

/**
 * Settings → Penelope → Voices, a card of its own beside the one above (it
 * runs long: a row per person). It needs Penelope set up and a screen that can
 * use a microphone, since teaching means reading aloud to this screen.
 */
export function EmberVoices() {
  const { status, canListen } = useEmber();
  if (!status) return <p className="text-body text-fg-soft">Checking…</p>;
  if (!status.configured) {
    return <p className="text-body text-fg-soft">Once {WAKE_WORD} is set up, each person can teach her their voice here.</p>;
  }
  if (!canListen) {
    return (
      <p className="text-body text-fg-soft">
        Voices are taught by reading aloud to a screen with a microphone. This one can&rsquo;t use one, so teach them on the
        wall.
      </p>
    );
  }
  return <VoiceSettings />;
}
