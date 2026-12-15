"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { Maximize2, Shapes, Shuffle, Volume2, VolumeX, X } from "lucide-react";
import { useHousehold } from "@/components/app/Household";
import { FidgetSurface } from "@/components/fidgets/FidgetSurface";
import { Button, IconButton } from "@/components/ui/Button";
import { Tile } from "@/components/ui/Tile";
import { colorVar } from "@/lib/calendar/palette";
import { TRAY_COLOR } from "@/lib/fidgets/surface";
import { setPref, useDeviceClass, usePref } from "@/lib/prefs";

// A tray of fidget toys on a kid's own Home: something to do with your hands.
// Spin the wheel, swing the pendulum, press the bumps. There is nothing to
// win, no score and no timer; the toys just answer the finger and keep moving
// for a while after it lets go. They come from Drift's Kinetic Desk
// (src/lib/fidgets) and are drawn in the kid's own color.
//
// On a phone the tile shows two toys; "New ones" swaps them for others, and
// the corner button opens all six full screen. On a wide screen there is no
// tile: a round button in the bottom bar (`FidgetsButton`, shown while a kid is
// looking) opens the same full-screen tray (2026-12-14 handoff). Sound is off until someone turns it on; the choice is remembered on
// this device (the `fidgetSound` preference), and even then nothing sounds
// until a toy is touched.

/** Toys out at once: in the tile on a phone, in the tile on a wide screen, and in the big view. */
const PHONE_COUNT = 2;
const WIDE_COUNT = 3;
const BIG_COUNT = 6;

/**
 * Tell the reader when the root element's own styling changes. A color changed
 * in Settings doesn't arrive that way (it comes as a refreshed server tree,
 * which re-renders the tile and so reads the color again); this covers the
 * rest, such as the theme flipping at dusk.
 */
function subscribeToRoot(listener: () => void): () => void {
  const observer = new MutationObserver(listener);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["style", "class", "data-theme"],
  });
  return () => observer.disconnect();
}

/**
 * A member's color as the browser has it right now, e.g. "#7cb342". The slug
 * names a CSS variable whose value Settings can override at :root, so it is
 * read from the page rather than from a table. Null on the server and while
 * hydrating; an empty string if the variable isn't defined (the toys then fall
 * back to Drift's green).
 */
function useMemberColor(slug: string): string | null {
  return useSyncExternalStore(
    subscribeToRoot,
    () => getComputedStyle(document.documentElement).getPropertyValue(colorVar(slug)).trim(),
    () => null,
  );
}

/** The sound switch: a crossed-out speaker until it's on. */
function SoundButton({ on, className = "" }: { on: boolean; className?: string }) {
  return (
    <IconButton
      label="Sound"
      aria-pressed={on}
      variant={on ? "secondary" : "ghost"}
      onClick={() => setPref("fidgetSound", on ? null : "on")}
      className={className}
    >
      {on ? (
        <Volume2 className="size-5" strokeWidth={2.25} aria-hidden />
      ) : (
        <VolumeX className="size-5" strokeWidth={2.25} aria-hidden />
      )}
    </IconButton>
  );
}

/**
 * All six toys, full screen. Portaled to <body>: a tile is its own stacking
 * context, so from inside it this would sit under the bottom bar. Escape or the
 * X closes it. The whole layer is `touch-action: none`, so nothing behind it
 * scrolls while it's up.
 */
function BigFidgets({
  name,
  color,
  sound,
  onClose,
}: {
  /** Whose toys these are, for the layer's accessible name. */
  name: string;
  color: string;
  sound: boolean;
  onClose: () => void;
}) {
  const [dealKey, setDealKey] = useState(0);
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // Keyboard focus moves into the layer while it's up, and back to where it was after.
  useEffect(() => {
    const before = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus();
    return () => before?.focus();
  }, []);

  return createPortal(
    <div
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-label={`${name}'s fidgets`}
      tabIndex={-1}
      className="on-color fixed inset-0 z-50 flex animate-fade touch-none flex-col outline-none"
      style={{ backgroundColor: TRAY_COLOR }}
    >
      <header className="flex shrink-0 items-center gap-2 px-4 pb-2 pt-[max(0.75rem,env(safe-area-inset-top,0px))] wide:px-6 wide:pt-4">
        <h2 className="mr-auto flex min-w-0 items-center gap-2.5 text-fg">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-xl bg-fill-2">
            <Shapes className="size-[1.15rem]" strokeWidth={2.25} aria-hidden />
          </span>
          <span className="truncate font-display text-lead font-medium leading-none">Fidgets</span>
        </h2>
        <SoundButton on={sound} />
        <Button onClick={() => setDealKey((k) => k + 1)}>
          <Shuffle className="size-4" strokeWidth={2.5} aria-hidden />
          New ones
        </Button>
        <IconButton label="Close" variant="secondary" onClick={onClose}>
          <X className="size-6" strokeWidth={2.25} aria-hidden />
        </IconButton>
      </header>
      <FidgetSurface
        count={BIG_COUNT}
        color={color}
        sound={sound}
        dealKey={dealKey}
        className="min-h-0 flex-1"
      />
      {/* Room for the phone's home indicator. */}
      <div className="shrink-0 pb-safe" />
    </div>,
    document.body,
  );
}

/**
 * All six toys full screen, for one kid, in their color, with this device's
 * sound choice. The bar's button mounts it; key it by the kid so each gets a
 * fresh tray. Nothing is drawn until the browser knows the color.
 */
export function FidgetsFullScreen({
  member,
  onClose,
}: {
  member: { key: string; name: string; color: string };
  onClose: () => void;
}) {
  const sound = usePref("fidgetSound") === "on";
  const color = useMemberColor(member.color);
  if (color === null) return null;
  return <BigFidgets name={member.name} color={color} sound={sound} onClose={onClose} />;
}

/**
 * The round fidgets button in the wide bar: only while the lens is a kid. A
 * tap opens their full-screen tray.
 */
export function FidgetsButton() {
  const { lens } = useHousehold();
  const [open, setOpen] = useState<string | null>(null);
  const close = useCallback(() => setOpen(null), []);
  if (!lens || lens.role !== "kid") return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(lens.key)}
        aria-label={`${lens.name}'s fidgets`}
        className="dock flex size-[3.75rem] shrink-0 items-center justify-center rounded-full text-fg transition-transform active:scale-90"
      >
        <Shapes className="size-6" strokeWidth={2.2} aria-hidden />
      </button>
      {/* Changing the lens closes it: the tray belongs to the kid it was opened for. */}
      {open === lens.key && <FidgetsFullScreen key={lens.key} member={lens} onClose={close} />}
    </>
  );
}

export function FidgetTile({
  member,
  className = "",
}: {
  /** Whose tray this is. `color` is their palette slug, as everywhere else. */
  member: { key: string; name: string; color: string };
  className?: string;
}) {
  const phone = useDeviceClass() === "phone";
  const sound = usePref("fidgetSound") === "on";
  const color = useMemberColor(member.color);
  const [dealKey, setDealKey] = useState(0);
  const [big, setBig] = useState(false);
  const closeBig = useCallback(() => setBig(false), []);

  // The tray: a set height on a phone (the page scrolls), the rest of the tile on a wide screen.
  const tray = "h-48 rounded-[1.25rem] ring-1 ring-white/15 wide:h-auto wide:min-h-0 wide:flex-1";

  return (
    <Tile
      tone="leaf"
      title="Fidgets"
      icon={Shapes}
      className={className}
      bodyClassName="flex flex-col"
      action={
        // Three controls of one size: round 44px targets on a phone, where the
        // title leaves no room for a label; a shorter row with "New ones"
        // spelled out on a wide screen.
        <span className="flex items-center gap-1">
          <SoundButton on={sound} className="wide:!size-9" />
          <Button
            size="sm"
            aria-label="New ones"
            onClick={() => setDealKey((k) => k + 1)}
            className="!min-h-11 wide:!min-h-9"
          >
            <Shuffle className="size-4" strokeWidth={2.5} aria-hidden />
            <span className="hidden wide:inline">New ones</span>
          </Button>
          <IconButton
            label={`${member.name}'s fidgets, full screen`}
            onClick={() => setBig(true)}
            className="wide:!size-9"
          >
            <Maximize2 className="size-5" strokeWidth={2.25} aria-hidden />
          </IconButton>
        </span>
      }
    >
      {color === null ? (
        // Not in the browser yet, so the color isn't known: just the empty tray.
        <div className={tray} style={{ backgroundColor: TRAY_COLOR }} aria-hidden />
      ) : (
        <>
          <FidgetSurface
            count={phone ? PHONE_COUNT : WIDE_COUNT}
            color={color}
            sound={sound}
            dealKey={dealKey}
            // Under the big view the tile's own toys wait, exactly as they were.
            paused={big}
            className={tray}
          />
          {big && <BigFidgets name={member.name} color={color} sound={sound} onClose={closeBig} />}
        </>
      )}
    </Tile>
  );
}
