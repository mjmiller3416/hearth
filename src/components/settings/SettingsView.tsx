"use client";

import { CloudSun, Contact, Images, Mic, MonitorSmartphone, Music2, Palette, PlugZap, ScanFace, Smartphone, Volume2 } from "lucide-react";
import { Tile } from "@/components/ui/Tile";
import { Page } from "@/components/ui/Page";
import { PhotoSettings } from "@/components/photos/PhotoSettings";
import { CameraCheck } from "./CameraCheck";
import { FaceSettings } from "./FaceSettings";
import { EmberSettings } from "./EmberSettings";
import { WAKE_WORD } from "@/lib/ember/types";
import { MusicSettings } from "./MusicSettings";
import { VolumeSettings } from "./VolumeSettings";
import { WeatherSettings } from "@/components/weather/WeatherSettings";
import { ColorSettings, type ColorEntry } from "./ColorSettings";
import { Connections, ScreenSettings } from "./ScreenSettings";
import { Pager } from "@/components/ui/Pager";

// Settings, laid out: how this screen behaves, the family's colors, the
// weather town, the photos, Ember (the voice), faces (who the wall switches to), the camera check, music, what Hearth is connected to, and
// how a new screen is paired. The page (a server component) resolves the colors and hands them in.

export function SettingsView({ entries }: { entries: ColorEntry[] }) {
  return (
    <Page title="Settings">
      <Pager label="Settings pages" keepWhole columns={2} gapRem={1.25} className="space-y-4 wide:space-y-0 wide:[&>*]:mb-5">
        <Tile tone="paper" title="This screen" icon={MonitorSmartphone}>
          <ScreenSettings />
        </Tile>

        <Tile tone="paper" title="Family colors" icon={Palette}>
          <p className="mb-3 text-small text-fg-faint">
            Each person&rsquo;s color is used everywhere they appear, on every screen.
          </p>
          <ColorSettings entries={entries} />
        </Tile>

        <Tile tone="paper" title="Weather" icon={CloudSun}>
          <WeatherSettings />
        </Tile>

        <Tile tone="paper" title="Photos" icon={Images}>
          <PhotoSettings />
        </Tile>

        <Tile tone="paper" title={WAKE_WORD} icon={Mic}>
          <EmberSettings />
        </Tile>

        <Tile tone="paper" title="Faces" icon={Contact}>
          <FaceSettings />
        </Tile>

        <Tile tone="paper" title="Camera check" icon={ScanFace}>
          <CameraCheck />
        </Tile>

        <Tile tone="paper" title="Volume" icon={Volume2}>
          <VolumeSettings />
        </Tile>

        <Tile tone="paper" title="Music" icon={Music2}>
          <MusicSettings />
        </Tile>

        <Tile tone="paper" title="Connected apps" icon={PlugZap}>
          <Connections />
        </Tile>

        <Tile tone="paper" title="Add another screen" icon={Smartphone}>
          <p className="text-body text-fg-soft">
            A phone, tablet or laptop is paired once by opening Hearth&rsquo;s address with{" "}
            <code className="rounded-md bg-fill px-1.5 py-0.5 text-[0.9em]">
              /setup?token=…
            </code>{" "}
            on the end (Mitchell has the token). It then stays signed in: there is no
            login and no timeout. On a phone, add it to the home screen to open it like
            an app.
          </p>
        </Tile>
      </Pager>
    </Page>
  );
}
