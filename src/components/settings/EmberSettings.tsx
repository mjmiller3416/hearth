"use client";

import { CircleAlert, CircleCheck, CircleDashed, Mic } from "lucide-react";
import { useEmber } from "@/components/ember/Ember";
import { Button, Toggle } from "@/components/ui/Button";
import { armWake, ask } from "@/lib/ember/client";
import { WAKE_WORD } from "@/lib/ember/types";
import { setPref, usePref } from "@/lib/prefs";
import { VoiceSettings } from "./VoiceSettings";

// Settings → Penelope: whether the voice assistant is connected, and whether
// THIS screen listens for its name. Listening is a per-screen choice, off until
// someone turns it on here, because it means an open microphone in the room.
// Teaching voices is its own card (`EmberVoices`, below).

export function EmberSettings() {
  const { status, canListen, wakeArmed, micBlocked } = useEmber();
  const wake = usePref("emberWake") === "on";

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

      <div className="flex flex-col gap-2 border-t border-line pt-5">
        <div className="flex items-center justify-between gap-4">
          <span className="text-body text-fg">Listen for &ldquo;{WAKE_WORD}&rdquo; on this screen</span>
          <Toggle
            on={wake}
            label={`Listen for ${WAKE_WORD} on this screen`}
            disabled={!canListen}
            onChange={(on) => {
              setPref("emberWake", on ? "on" : null);
              // Turning it on is the tap the browser needs to open the microphone.
              void armWake(on);
            }}
          />
        </div>
        <p className="text-small text-fg-soft">
          {!canListen
            ? "This browser can\u2019t use a microphone here."
            : wake
              ? wakeArmed
                ? `On. This screen\u2019s microphone stays open. Each thing it hears is sent through Hearth to the home server, which checks for \u201c${WAKE_WORD}\u201d. Nothing is kept, and only a question for ${WAKE_WORD} goes any further.`
                : micBlocked
                  ? "On, but it can\u2019t listen while this browser blocks the microphone."
                  : "On, but the microphone isn\u2019t open yet. Touch the screen once to start it."
              : `Off: ${WAKE_WORD} only listens after you tap the microphone.`}
        </p>
      </div>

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
