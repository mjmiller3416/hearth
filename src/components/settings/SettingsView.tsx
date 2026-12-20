"use client";

import { useState, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import {
  CloudSun,
  Images,
  MonitorSmartphone,
  ScanFace,
  Settings2,
  Smartphone,
  Speaker,
  TreePine,
  Users,
  Volume2,
  type LucideIcon,
} from "lucide-react";
import { Tile } from "@/components/ui/Tile";
import { Page } from "@/components/ui/Page";
import { PhotoSettings } from "@/components/photos/PhotoSettings";
import { WeatherSettings } from "@/components/weather/WeatherSettings";
import { Pager } from "@/components/ui/Pager";
import { CameraCheck } from "./CameraCheck";
import { ChristmasSettings } from "./ChristmasSettings";
import type { ColorEntry } from "./ColorSettings";
import { ConnectedApps } from "./ConnectedApps";
import { UsualSpeaker } from "./MusicSettings";
import { PeopleSettings } from "./PeopleSettings";
import { ScreenSetup, ThisScreenSettings } from "./ScreenSettings";
import { VolumeSettings } from "./VolumeSettings";

// Settings, in four groups (Mitchell's review of the wall's Settings,
// 2026-12-14; five since 2026-12-13, eleven cards in one book before that):
// People (colors, faces, voices), This screen (what this device does day to
// day), Sound & music, and Setup (set once, plus what's connected). On a wide
// screen the groups are a list down the left and the chosen group's cards fill
// the rest, paged if they don't fit; on a phone the groups are a row of
// buttons above the cards. A link can open a group through the address (`?s=`;
// the old keys still work, see ALIASES; coming back from connecting Spotify,
// `?music=`, opens Sound & music), but picking a group here only changes the
// page, never the address (see `SettingsView`). The page (a server component)
// resolves the colors and hands them in.

type SectionKey = "people" | "screen" | "sound" | "setup";

/** The keys of the five groups before 2026-12-14, so old links still land somewhere sensible. */
const ALIASES: Record<string, SectionKey> = {
  home: "setup",
  apps: "setup",
  screens: "screen",
  penelope: "people",
};

type Section = {
  key: SectionKey;
  title: string;
  /** A few words under the title in the list: what's inside. */
  blurb: string;
  icon: LucideIcon;
  /** Columns on one page on a wide screen. People's rows need the width of one. */
  columns: number;
  cards: (entries: ColorEntry[]) => ReactNode;
};

const SECTIONS: Section[] = [
  {
    key: "people",
    title: "People",
    blurb: "Colors, faces, voices",
    icon: Users,
    columns: 1,
    cards: (entries) => (
      <Tile tone="paper" title="People" icon={Users} className="wide:max-w-[58rem]">
        <PeopleSettings entries={entries} />
      </Tile>
    ),
  },
  {
    key: "screen",
    title: "This screen",
    blurb: "Look, sleep, music here",
    icon: MonitorSmartphone,
    columns: 2,
    cards: () => (
      <Tile tone="paper" title="This screen" icon={MonitorSmartphone}>
        <ThisScreenSettings />
      </Tile>
    ),
  },
  {
    key: "sound",
    title: "Sound & music",
    blurb: "Volume, usual speaker",
    icon: Volume2,
    columns: 2,
    cards: () => (
      <>
        <Tile tone="paper" title="Volume" icon={Volume2}>
          <VolumeSettings />
        </Tile>
        <Tile tone="paper" title="Usual speaker" icon={Speaker}>
          <UsualSpeaker />
        </Tile>
      </>
    ),
  },
  {
    key: "setup",
    title: "Setup",
    blurb: "Apps, weather, photos",
    icon: Settings2,
    columns: 2,
    cards: () => (
      <>
        {/* Its own tile: "Check again" sits in the title row. */}
        <ConnectedApps />
        <Tile tone="paper" title="Weather" icon={CloudSun}>
          <WeatherSettings />
        </Tile>
        <Tile tone="paper" title="Photos" icon={Images}>
          <PhotoSettings />
        </Tile>
        <Tile tone="paper" title="Christmas" icon={TreePine}>
          <ChristmasSettings />
        </Tile>
        <Tile tone="paper" title="Screens" icon={Smartphone}>
          <ScreenSetup />
        </Tile>
        <Tile tone="paper" title="Camera check" icon={ScanFace}>
          <CameraCheck />
        </Tile>
      </>
    ),
  },
];

/** The group the address asks for (old keys included); Sound & music when coming back from Spotify; else People. */
function sectionFrom(params: URLSearchParams | null): SectionKey {
  const asked = params?.get("s") ?? "";
  const found = SECTIONS.find((s) => s.key === asked)?.key ?? (Object.hasOwn(ALIASES, asked) ? ALIASES[asked] : null);
  if (found) return found;
  if (params?.has("music")) return "sound";
  return "people";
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
            columns={section.columns}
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
