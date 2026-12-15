"use client";

import { useState, type ReactNode } from "react";
import { AudioLines, Check, MoreHorizontal, ScanFace } from "lucide-react";
import { useHousehold } from "@/components/app/Household";
import { Avatar, FamilyAvatar } from "@/components/ui/Avatar";
import { Button, IconButton } from "@/components/ui/Button";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { WAKE_WORD } from "@/lib/ember/types";
import type { HouseholdMember } from "@/lib/household";
import { useColorPicker, type ColorEntry } from "./ColorSettings";
import { FaceTeachPanel, useFaces, type FaceState, type Faces } from "./FaceSettings";
import { useVoices, type VoiceState, type Voices } from "./VoiceSettings";

// Settings → People (2026-12-14, Mitchell's review of the wall's Settings):
// one row per person with their color, whether the wall knows their face, and
// whether Penelope knows their voice. A check when it's done, Teach when it
// isn't; no counts. Forgetting sits behind the row (the "…" sheet), not beside
// Teach. The Family color is a row with the color only.
//
// Gating as before: Face shows once the home server's helper is set up (the
// camera is the wall's), Voice once Penelope is; a voice is taught by reading
// aloud, so only on a screen with a microphone.

/** The person's color: a dot and the word, opening the palette. */
function ColorCell({ label, hex, onClick }: { label: string; hex: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={`Change ${label}'s color`}
      aria-haspopup="dialog"
      className="flex min-h-9 flex-1 items-center justify-center gap-2 whitespace-nowrap rounded-full bg-fill px-3 text-small font-semibold text-fg active:bg-fill-2 wide:w-[8rem] wide:flex-none"
    >
      <span className="size-5 shrink-0 rounded-full shadow-[inset_0_0_0_2px_rgba(255,255,255,0.6)]" style={{ backgroundColor: hex }} aria-hidden />
      Color
    </button>
  );
}

/** Known: a check. Not yet: Teach. */
function StateCell({
  known,
  what,
  icon,
  disabled,
  onTeach,
}: {
  known: boolean;
  what: string;
  icon: ReactNode;
  disabled: boolean;
  onTeach: () => void;
}) {
  if (known) {
    return (
      <span className="flex min-h-9 flex-1 items-center justify-center gap-1.5 whitespace-nowrap rounded-full bg-good-soft px-3 text-small font-semibold text-fg wide:w-[9.5rem] wide:flex-none">
        <Check className="size-4 text-good" strokeWidth={3} aria-hidden />
        {what}
      </span>
    );
  }
  return (
    <Button size="sm" variant="secondary" disabled={disabled} onClick={onTeach} className="flex-1 whitespace-nowrap px-3 wide:w-[9.5rem] wide:flex-none">
      <span className="hidden wide:contents">{icon}</span>
      Teach {what.toLowerCase()}
    </Button>
  );
}

/** One person's or the family's row. */
function Row({ mark, name, cells, more }: { mark: ReactNode; name: string; cells: ReactNode; more: ReactNode }) {
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5 wide:flex-nowrap">
      <span className="flex min-w-0 flex-1 items-center gap-3">
        {mark}
        <span className="truncate text-body font-semibold text-fg">{name}</span>
      </span>
      <span className="order-last flex basis-full gap-2 wide:order-none wide:basis-auto">{cells}</span>
      {more}
    </li>
  );
}

export function PeopleSettings({ entries }: { entries: ColorEntry[] }) {
  const { members } = useHousehold();
  const colors = useColorPicker(entries);
  const faces = useFaces();
  const voices = useVoices();
  const [open, setOpen] = useState<HouseholdMember | null>(null);

  const showFace = faces.configured;
  const showVoice = voices.configured;
  const teachingFace = faces.data?.teach != null;
  const nameOf = (key: string) => members.find((m) => m.key === key)?.name ?? key;
  const slugOf = (m: HouseholdMember) => entries.find((e) => e.member === m.key)?.slug ?? m.color;
  const family = entries.find((e) => !e.member);
  // An empty cell keeps the columns lined up on rows with nothing behind them.
  const spacer = showFace || showVoice ? <span className="size-11 shrink-0" aria-hidden /> : null;
  const voiceNeedsMic =
    showVoice && !voices.canTeachHere && members.some((m) => voices.stateOf(m.key) !== "known");

  return (
    <div className="space-y-3">
      {showFace && <FaceTeachPanel faces={faces} nameOf={nameOf} />}

      <ul className="divide-y divide-line">
        {members.map((m) => {
          const face = faces.stateOf(m.key);
          const voice = voices.stateOf(m.key);
          const hasMore = (showFace && face !== "none") || (showVoice && voice !== "none");
          return (
            <Row
              key={m.key}
              mark={<Avatar name={m.name} color={m.color} size="md" />}
              name={m.name}
              cells={
                <>
                  <ColorCell label={m.name} hex={colors.hexOf(slugOf(m))} onClick={() => colors.edit(slugOf(m))} />
                  {showFace && (
                    <StateCell
                      known={face === "known"}
                      what="Face"
                      icon={<ScanFace className="size-4" strokeWidth={2.25} aria-hidden />}
                      disabled={faces.busy || teachingFace || faces.blocked !== null}
                      onTeach={() => void faces.teach(m.key)}
                    />
                  )}
                  {showVoice && (
                    <StateCell
                      known={voice === "known"}
                      what="Voice"
                      icon={<AudioLines className="size-4" strokeWidth={2.25} aria-hidden />}
                      disabled={!voices.canTeachHere || voices.blocked !== null || voices.busy}
                      onTeach={() => voices.teach(m.key)}
                    />
                  )}
                </>
              }
              more={
                hasMore ? (
                  <IconButton label={`More for ${m.name}`} variant="secondary" onClick={() => setOpen(m)}>
                    <MoreHorizontal className="size-5" strokeWidth={2.25} aria-hidden />
                  </IconButton>
                ) : (
                  spacer
                )
              }
            />
          );
        })}
        {family && (
          <Row
            mark={<FamilyAvatar size="md" />}
            name={family.label}
            cells={<ColorCell label={family.label} hex={colors.hexOf(family.slug)} onClick={() => colors.edit(family.slug)} />}
            more={spacer}
          />
        )}
      </ul>

      {/* Longer words only in the state they explain. */}
      {showFace && faces.blocked && <p className="text-small text-fg-soft">{faces.blocked}</p>}
      {showVoice && voices.blocked && <p className="text-small text-fg-soft">{voices.blocked}</p>}
      {voiceNeedsMic && !voices.blocked && (
        <p className="text-small text-fg-soft">A voice is taught by reading aloud to a screen with a microphone, like the wall.</p>
      )}
      {faces.error && <p className="text-small text-bad">{faces.error}</p>}
      {voices.error && <p className="text-small text-bad">{voices.error}</p>}
      {colors.element}
      {voices.element}

      {open && (
        <PersonSheet
          person={open}
          faces={showFace ? faces : null}
          voices={showVoice ? voices : null}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

const FACE_WORDS: Record<FaceState, string> = { known: "The wall knows this face.", partway: "Part way taught.", none: "Not taught yet." };
const VOICE_WORDS: Record<VoiceState, string> = {
  known: `${WAKE_WORD} knows this voice.`,
  partway: "Part way taught.",
  none: "Not taught yet.",
};

/** One thing to forget (a face or a voice): what it is now, Teach more, and Forget asked once more. */
function ForgetBlock({
  title,
  words,
  canTeach,
  teachLabel,
  onTeach,
  canForget,
  confirmWords,
  busy,
  onForget,
}: {
  title: string;
  words: string;
  canTeach: boolean;
  teachLabel: string;
  onTeach: () => void;
  canForget: boolean;
  confirmWords: string;
  busy: boolean;
  onForget: () => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  return (
    <section className="page-keep space-y-2 rounded-2xl border border-line px-4 py-3">
      <p className="text-body font-semibold text-fg">{title}</p>
      <p className="text-small text-fg-soft">{words}</p>
      {confirming ? (
        <div className="space-y-2">
          <p className="text-small text-fg">{confirmWords}</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => setConfirming(false)}>
              Keep
            </Button>
            <Button
              size="sm"
              variant="danger"
              disabled={busy}
              onClick={() => void onForget().then(() => setConfirming(false))}
            >
              Forget
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {canTeach && (
            <Button size="sm" variant="secondary" disabled={busy} onClick={onTeach}>
              {teachLabel}
            </Button>
          )}
          {canForget && (
            <Button size="sm" variant="danger" disabled={busy} onClick={() => setConfirming(true)}>
              Forget
            </Button>
          )}
        </div>
      )}
    </section>
  );
}

/** Behind a person's row: their face and voice, each with Teach more and Forget. */
function PersonSheet({
  person,
  faces,
  voices,
  onClose,
}: {
  person: HouseholdMember;
  faces: Faces | null;
  voices: Voices | null;
  onClose: () => void;
}) {
  const face = faces?.stateOf(person.key) ?? "none";
  const voice = voices?.stateOf(person.key) ?? "none";
  return (
    <Sheet label={person.name} onClose={onClose} size="sm">
      <SheetHeader title={person.name} leading={<Avatar name={person.name} color={person.color} size="md" />} onClose={onClose} />
      <SheetBody contentClassName="space-y-3">
        {faces && (
          <ForgetBlock
            title="Face"
            words={FACE_WORDS[face]}
            canTeach={faces.blocked === null && faces.data?.teach == null}
            teachLabel={face === "known" ? "Teach more" : "Teach"}
            onTeach={() => {
              onClose();
              void faces.teach(person.key);
            }}
            canForget={face !== "none"}
            confirmWords={`Forget ${person.name}’s face? The wall stops switching to their page.`}
            busy={faces.busy}
            onForget={() => faces.forget(person.key)}
          />
        )}
        {voices && (
          <ForgetBlock
            title="Voice"
            words={VOICE_WORDS[voice]}
            canTeach={voices.canTeachHere && voices.blocked === null}
            teachLabel={voice === "known" ? "Teach more" : "Teach"}
            onTeach={() => {
              onClose();
              voices.teach(person.key);
            }}
            canForget={voice !== "none"}
            confirmWords={`Forget ${person.name}’s voice? Everything ${WAKE_WORD} kept of it is deleted.`}
            busy={voices.busy}
            onForget={() => voices.forget(person.key)}
          />
        )}
      </SheetBody>
    </Sheet>
  );
}
