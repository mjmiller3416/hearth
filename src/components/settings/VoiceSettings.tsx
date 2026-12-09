"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AudioLines, CircleCheck, Trash2 } from "lucide-react";
import { useHousehold } from "@/components/app/Household";
import { Avatar } from "@/components/ui/Avatar";
import { Button } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetFooter, SheetHeader } from "@/components/ui/Sheet";
import { useUpstream } from "@/hooks/useUpstream";
import { useIdleHold } from "@/hooks/useIdleReset";
import { forgetVoice, recordVoiceSample, type SampleOutcome } from "@/lib/ember/client";
import { WAKE_WORD, type MemberVoice, type VoicesStatus } from "@/lib/ember/types";

// Settings → Penelope → Voices: each person teaches her their voice once (a
// few sentences read aloud, then her name said over and over), so she knows
// who is talking and answers a kid as a kid. The recordings go to the home
// server and stay there (docs/ember.md, "Voices"); Hearth only learns the
// counts. "Forget" deletes everything kept for that person.

/** Sentences for a grown-up to read. Varied sounds; nothing personal. */
const ADULT_SENTENCES = [
  "The quick brown fox jumps over the lazy dog.",
  "Please add apples, bread and milk to the shopping list.",
  "We need to leave for practice in about ten minutes.",
  "The weather looks cloudy this afternoon, with rain tonight.",
  "Can you remind me to call the dentist tomorrow morning?",
  "Our family went camping by the lake last summer.",
  "Turn the music down a little, the kids are sleeping.",
  "What time does the soccer game start on Saturday?",
  "I would like pancakes with blueberries for breakfast.",
  "The library closes at six o'clock on weekdays.",
];

/** Shorter sentences a kid can read (or repeat after a grown-up). */
const KID_SENTENCES = [
  "My favorite animal is a big orange tiger.",
  "I like pizza with lots of cheese.",
  "Can we go to the park after school?",
  "The dog jumped over the fence and ran away.",
  "I made my bed and fed the fish today.",
  "Blue and green are the colors of the ocean.",
  "Let's build a fort with all the pillows.",
  "One, two, three, four, five, six, seven.",
  "My bike is red and it goes really fast.",
  "Good night, see you in the morning!",
];

const WAKE_TIMES = { adult: 20, kid: 15 } as const;

async function getVoices(): Promise<VoicesStatus> {
  const res = await fetch("/api/ember/voices", { cache: "no-store" });
  if (!res.ok) throw new Error(`voices ${res.status}`);
  return (await res.json()) as VoicesStatus;
}

/** One line about where a person is: not started, part way, or known. */
function progressWords(v: MemberVoice, readyAt: number): string {
  if (v.ready) {
    const names = v.wake > 0 ? ` · said “${WAKE_WORD}” ${v.wake} times` : "";
    return `Knows this voice${names}`;
  }
  if (v.sentences > 0) return `Part way: ${v.sentences} of ${readyAt} sentences`;
  return "Not taught yet";
}

export function VoiceSettings() {
  const voices = useUpstream<VoicesStatus>(getVoices, { intervalMs: 60_000 });
  const { members } = useHousehold();
  const [teaching, setTeaching] = useState<MemberVoice | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [forgetError, setForgetError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const data = voices.data;
  const colorOf = (key: string) => members.find((m) => m.key === key)?.color ?? "slate";

  const forget = async (key: string) => {
    setBusyKey(key);
    setForgetError(null);
    const outcome = await forgetVoice(key);
    setBusyKey(null);
    setConfirming(null);
    if (outcome.kind === "error") setForgetError(outcome.message);
    await voices.refetch();
  };

  let note: string | null = null;
  if (!data) note = voices.failed ? "Couldn’t check the voices." : "Checking…";
  else if (!data.online) note = "The home server isn’t answering, so voices can’t be taught right now.";
  else if (!data.known) note = "Waiting to hear from the home server. Try again in a minute.";
  else if (!data.available) note = "Voice recognition isn’t installed on the home server yet.";

  return (
    <div className="flex flex-col gap-3 border-t border-line pt-5">
      <div>
        <h3 className="text-body font-semibold text-fg">Voices</h3>
        <p className="mt-1 text-small text-fg-soft">
          Teach {WAKE_WORD} each person&rsquo;s voice and she&rsquo;ll know who is talking, so kids get answers made for
          kids. It takes about three minutes. The recordings stay on the home server, never in Hearth or anywhere else.
        </p>
      </div>
      {note ? (
        <p className="text-small text-fg-soft">{note}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {data!.members.map((v) => (
            <li key={v.key} className="flex flex-wrap items-center gap-3 rounded-2xl bg-fill px-3 py-2.5">
              <Avatar name={v.name} color={colorOf(v.key)} size="sm" />
              <div className="min-w-0 flex-1">
                <p className="text-body font-semibold text-fg">{v.name}</p>
                <p className="flex items-center gap-1.5 text-small text-fg-soft">
                  {v.ready && <CircleCheck className="size-4 text-good" strokeWidth={2.4} aria-hidden />}
                  {progressWords(v, data!.readyAt)}
                </p>
              </div>
              {confirming === v.key ? (
                <div className="flex items-center gap-2">
                  <span className="text-small text-fg">Forget {v.name}&rsquo;s voice?</span>
                  <Button size="sm" variant="secondary" onClick={() => setConfirming(null)} disabled={busyKey === v.key}>
                    Keep
                  </Button>
                  <Button size="sm" variant="danger" onClick={() => void forget(v.key)} disabled={busyKey === v.key}>
                    Forget
                  </Button>
                </div>
              ) : (
                <div className="flex items-center gap-2">
                  {(v.sentences > 0 || v.wake > 0) && (
                    <Button size="sm" variant="ghost" onClick={() => setConfirming(v.key)} aria-label={`Forget ${v.name}'s voice`}>
                      <Trash2 className="size-4" strokeWidth={2.25} aria-hidden />
                    </Button>
                  )}
                  <Button size="sm" variant={v.ready ? "secondary" : "primary"} onClick={() => setTeaching(v)}>
                    <AudioLines className="size-4" strokeWidth={2.25} aria-hidden />
                    {v.ready ? "Teach more" : "Teach"}
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {forgetError && <p className="text-small text-bad">{forgetError}</p>}
      {teaching && (
        <TeachVoice
          person={teaching}
          onClose={() => {
            setTeaching(null);
            void voices.refetch();
          }}
        />
      )}
    </div>
  );
}

type Step = "intro" | "sentences" | "wake" | "done";

/**
 * The teaching sheet: read the sentences, then say the name, one recording at
 * a time. Each recording goes to the home server before the next one starts,
 * so a refused one ("read it again") is asked for again straight away.
 */
function TeachVoice({ person, onClose }: { person: MemberVoice; onClose: () => void }) {
  const kid = person.role === "kid";
  const sentences = kid ? KID_SENTENCES : ADULT_SENTENCES;
  const wakeTimes = WAKE_TIMES[person.role];
  const [step, setStep] = useState<Step>("intro");
  const [index, setIndex] = useState(0);
  const [phase, setPhase] = useState<"listening" | "sending" | "paused">("paused");
  const [message, setMessage] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const meterRef = useRef<HTMLDivElement | null>(null);

  // Nobody touches the wall while reading: don't let it wander back to Today.
  useIdleHold(step === "sentences" || step === "wake", 10 * 60_000);
  useEffect(() => () => abortRef.current?.abort(), []);

  /** Loudness straight onto the meter: it changes too often for React. */
  const onLevel = useCallback((value: number) => {
    meterRef.current?.style.setProperty("--level", value.toFixed(3));
  }, []);

  /** Record from `from` in `stage` onwards (sentences, then the name), until done, paused or stopped. */
  const run = useCallback(
    async (stage: "sentences" | "wake", from: number) => {
      abortRef.current?.abort();
      const abort = new AbortController();
      abortRef.current = abort;
      setMessage(null);
      const stages = stage === "sentences" ? (["sentences", "wake"] as const) : (["wake"] as const);
      for (const current of stages) {
        const total = current === "sentences" ? sentences.length : wakeTimes;
        setStep(current);
        for (let i = current === stage ? from : 0; i < total; i++) {
          setIndex(i);
          setPhase("listening");
          const outcome: SampleOutcome = await recordVoiceSample({
            member: person.key,
            purpose: current === "sentences" ? "sentence" : "wake",
            signal: abort.signal,
            onLevel,
          });
          if (abort.signal.aborted) return;
          if (outcome.kind === "nothing") {
            setPhase("paused");
            setMessage("I didn\u2019t hear anything. Tap Go on when you\u2019re ready.");
            return;
          }
          if (outcome.kind === "error") {
            // Ask for the same one again, after a moment to read why.
            setMessage(outcome.message);
            setPhase("sending");
            i -= 1;
            await new Promise((r) => setTimeout(r, 1500));
            if (abort.signal.aborted) return;
            continue;
          }
          setMessage(null);
        }
      }
      setStep("done");
      setPhase("paused");
    },
    [onLevel, person.key, sentences.length, wakeTimes],
  );

  const stopAll = () => {
    abortRef.current?.abort();
    onClose();
  };

  const prompt =
    step === "sentences" ? sentences[index] : step === "wake" ? `“${WAKE_WORD}”` : null;
  const counter =
    step === "sentences"
      ? `Sentence ${index + 1} of ${sentences.length}`
      : step === "wake"
        ? `Say my name: ${index + 1} of ${wakeTimes}`
        : null;

  // Portaled: a tile is its own stacking context, and the tiles after this one would paint over it.
  return createPortal(
    <Sheet label={`Teach ${WAKE_WORD} ${person.name}'s voice`} onClose={stopAll} size="lg">
      <SheetHeader
        title={`${person.name}’s voice`}
        subtitle={counter ?? (kid ? "A grown-up can read each line first, then repeat it together." : undefined)}
        onClose={stopAll}
      />
      <SheetBody className="flex flex-col items-center gap-6 py-8 text-center">
        {step === "intro" && (
          <>
            <p className="max-w-[34rem] font-display text-lead text-fg">
              {kid ? `Hi ${person.name}! ` : ""}Read each sentence out loud in your normal voice when it shows up. Then
              say &ldquo;{WAKE_WORD}&rdquo; a few times. Stand where you usually talk to her.
            </p>
            <p className="max-w-[34rem] text-small text-fg-soft">
              About three minutes. Each recording is sent to the home server and kept there so she can recognise{" "}
              {person.name}. You can forget it any time in Settings.
            </p>
          </>
        )}
        {(step === "sentences" || step === "wake") && (
          <>
            <p className="max-w-[40rem] font-display text-huge leading-tight text-fg">{prompt}</p>
            <div
              ref={meterRef}
              className="h-2 w-48 overflow-hidden rounded-full bg-fill-2"
              aria-hidden
              style={{ ["--level" as string]: "0" }}
            >
              <div className="h-full origin-left rounded-full bg-accent transition-transform duration-75 [transform:scaleX(var(--level))]" />
            </div>
            <p className={`min-h-[1.5em] text-body ${message ? "text-bad" : "text-fg-soft"}`}>
              {message ?? (phase === "listening" ? "Listening…" : phase === "sending" ? "One moment…" : "")}
            </p>
          </>
        )}
        {step === "done" && (
          <>
            <CircleCheck className="size-14 text-good" strokeWidth={2} aria-hidden />
            <p className="max-w-[34rem] font-display text-lead text-fg">
              {kid ? `Great job, ${person.name}!` : "All done."} {WAKE_WORD} knows {kid ? "your" : `${person.name}’s`}{" "}
              voice now.
            </p>
          </>
        )}
      </SheetBody>
      <SheetFooter>
        {step === "intro" && (
          <Button variant="primary" onClick={() => void run("sentences", 0)}>
            Start
          </Button>
        )}
        {(step === "sentences" || step === "wake") && phase === "paused" && (
          <Button variant="primary" onClick={() => void run(step, index)}>
            Go on
          </Button>
        )}
        {step === "done" ? (
          <Button variant="primary" onClick={onClose}>
            Done
          </Button>
        ) : (
          <Button variant="secondary" onClick={stopAll}>
            {step === "intro" ? "Not now" : "Stop"}
          </Button>
        )}
      </SheetFooter>
    </Sheet>,
    document.body,
  );
}
