"use client";

import { useState, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import {
  AudioLines,
  CloudSun,
  Contact,
  House,
  Images,
  Mic,
  MonitorSmartphone,
  Music2,
  Palette,
  PlugZap,
  ScanFace,
  Smartphone,
  Volume2,
  type LucideIcon,
} from "lucide-react";
import { Tile } from "@/components/ui/Tile";
import { Page } from "@/components/ui/Page";
import { PhotoSettings } from "@/components/photos/PhotoSettings";
import { CameraCheck } from "./CameraCheck";
import { FaceSettings } from "./FaceSettings";
import { EmberSettings, EmberVoices } from "./EmberSettings";
import { WAKE_WORD } from "@/lib/ember/types";
import { MusicSettings } from "./MusicSettings";
import { VolumeSettings } from "./VolumeSettings";
import { WeatherSettings } from "@/components/weather/WeatherSettings";
import { ColorSettings, type ColorEntry } from "./ColorSettings";
import { Connections, ScreenSettings } from "./ScreenSettings";
import { Pager } from "@/components/ui/Pager";

// Settings, in five groups (Mitchell, 2026-12-13: eleven cards in one long
// book of pages felt fragmented). On a wide screen the groups are a list down
// the left and the chosen group's cards fill the rest, paged if they don't fit;
// on a phone the groups are a row of buttons above the cards. A link can open
// the right group through the address (`?s=`: the weather tile's "Choose in
// Settings" opens Family & home; coming back from connecting Spotify,
// `?music=`, opens Sound & music), but picking a group here only changes the
// page, never the address (see `SettingsView`). The page (a server component)
// resolves the colors and hands them in.

type SectionKey = "screens" | "home" | "penelope" | "sound" | "apps";

type Section = {
  key: SectionKey;
  title: string;
  /** A few words under the title in the list: what's inside. */
  blurb: string;
  icon: LucideIcon;
  cards: (entries: ColorEntry[]) => ReactNode;
};

const SECTIONS: Section[] = [
  {
    key: "screens",
    title: "Screens",
    blurb: "Look, sleep, faces",
    icon: MonitorSmartphone,
    cards: () => (
      <>
        <Tile tone="paper" title="This screen" icon={MonitorSmartphone}>
          <ScreenSettings />
        </Tile>
        <Tile tone="paper" title="Faces" icon={Contact}>
          <FaceSettings />
        </Tile>
        <Tile tone="paper" title="Add another screen" icon={Smartphone}>
          <p className="text-body text-fg-soft">
            A phone, tablet or laptop is paired once by opening Hearth&rsquo;s address with{" "}
            <code className="rounded-md bg-fill px-1.5 py-0.5 text-[0.9em]">/setup?token=…</code> on the end
            (Mitchell has the token). It then stays signed in: there is no login and no timeout. On a phone, add it
            to the home screen to open it like an app.
          </p>
        </Tile>
        <Tile tone="paper" title="Camera check" icon={ScanFace}>
          <CameraCheck />
        </Tile>
      </>
    ),
  },
  {
    key: "home",
    title: "Family & home",
    blurb: "Colors, photos, weather",
    icon: House,
    cards: (entries) => (
      <>
        <Tile tone="paper" title="Family colors" icon={Palette}>
          <p className="mb-3 text-small text-fg-faint">
            Each person&rsquo;s color is used everywhere they appear, on every screen.
          </p>
          <ColorSettings entries={entries} />
        </Tile>
        <Tile tone="paper" title="Photos" icon={Images}>
          <PhotoSettings />
        </Tile>
        <Tile tone="paper" title="Weather" icon={CloudSun}>
          <WeatherSettings />
        </Tile>
      </>
    ),
  },
  {
    key: "penelope",
    title: WAKE_WORD,
    blurb: "Listening, voices",
    icon: Mic,
    cards: () => (
      <>
        <Tile tone="paper" title={WAKE_WORD} icon={Mic}>
          <EmberSettings />
        </Tile>
        <Tile tone="paper" title="Voices" icon={AudioLines}>
          <EmberVoices />
        </Tile>
      </>
    ),
  },
  {
    key: "sound",
    title: "Sound & music",
    blurb: "Volume and music",
    icon: Volume2,
    cards: () => (
      <>
        <Tile tone="paper" title="Volume" icon={Volume2}>
          <VolumeSettings />
        </Tile>
        <Tile tone="paper" title="Music" icon={Music2}>
          <MusicSettings />
        </Tile>
      </>
    ),
  },
  {
    key: "apps",
    title: "Connected apps",
    blurb: "Calendar, chores, meals",
    icon: PlugZap,
    cards: () => (
      <Tile tone="paper" title="Connected apps" icon={PlugZap}>
        <Connections />
      </Tile>
    ),
  },
];

/** The group the address asks for; Sound & music when coming back from Spotify; else Screens. */
function sectionFrom(params: URLSearchParams | null): SectionKey {
  const asked = params?.get("s");
  const found = SECTIONS.find((s) => s.key === asked);
  if (found) return found.key;
  if (params?.has("music")) return "sound";
  return "screens";
}

/**
 * The Settings page: the group list and the chosen group's cards.
 *
 * The address picks the group a visit starts on; after that the group picked
 * here is plain page state. It used to be written into the address with
 * `history.replaceState`, and that broke the Settings button (Mitchell via
 * Penelope, 2026-12-14: "sometimes it does nothing"): once a group had been
 * picked, the `router.refresh()` that saving a family color does left Next's
 * router out of step with the address, and from then on every tap on Settings
 * from another page was ignored until the page was reloaded. A pick is
 * remembered together with the address it was made under, so a later link to
 * another `?s=` still wins.
 */
export function SettingsView({ entries }: { entries: ColorEntry[] }) {
  const params = useSearchParams();
  const address = params?.toString() ?? "";
  const [picked, setPicked] = useState<{ under: string; key: SectionKey } | null>(null);
  const current = picked && picked.under === address ? picked.key : sectionFrom(params);
  const section = SECTIONS.find((s) => s.key === current) ?? SECTIONS[0];

  const choose = (key: SectionKey) => {
    if (key === current) return;
    setPicked({ under: address, key });
  };

  return (
    <Page title="Settings">
      <div className="flex flex-col gap-4 wide:h-full wide:flex-row wide:gap-6">
        <nav
          aria-label="Settings groups"
          className="flex flex-wrap gap-2 wide:w-[16rem] wide:shrink-0 wide:flex-col wide:flex-nowrap wide:gap-2"
        >
          {SECTIONS.map((s) => {
            const on = s.key === current;
            return (
              <button
                key={s.key}
                type="button"
                aria-current={on ? "page" : undefined}
                onClick={() => choose(s.key)}
                className={`flex min-h-11 items-center gap-3 rounded-2xl px-3.5 py-2 text-left transition-colors wide:min-h-[4.25rem] wide:px-4 ${
                  on ? "paper bg-paper text-fg shadow-md" : "bg-fill text-fg active:bg-fill-2 wide:bg-transparent"
                }`}
              >
                <span className="flex size-8 shrink-0 items-center justify-center rounded-xl bg-fill-2 wide:size-10">
                  <s.icon className="size-[1.15rem] wide:size-5" strokeWidth={2.25} aria-hidden />
                </span>
                <span className="min-w-0">
                  <span className="block font-display text-body font-medium leading-tight">{s.title}</span>
                  <span className="hidden text-small leading-tight text-fg-soft wide:block">
                    {s.blurb}
                  </span>
                </span>
              </button>
            );
          })}
        </nav>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          {/* Keyed by group, so a new group starts on its first page, measured afresh. */}
          <Pager
            key={section.key}
            label={`${section.title} pages`}
            keepWhole
            columns={2}
            gapRem={1.25}
            className="space-y-4 wide:space-y-0 wide:[&>*]:mb-5"
          >
            {section.cards(entries)}
          </Pager>
        </div>
      </div>
    </Page>
  );
}
