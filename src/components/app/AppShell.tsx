"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";
import {
  Backpack,
  CalendarDays,
  Check,
  CookingPot,
  Flame,
  House,
  Lightbulb,
  ListChecks,
  Settings,
  type LucideIcon,
} from "lucide-react";
import { NAV, type NavId } from "@/lib/config";
import { useTimeZone } from "@/components/common/TimeZone";
import { useClock } from "@/hooks/useNow";
import { EmberButton, EmberMount } from "@/components/ember/Ember";
import { TimerChips, TimersProvider, useTimersRunning } from "@/components/ember/Timers";
import { MusicChip, MusicProvider, useMusicShowing } from "@/components/music/Music";
import { HeaderCountdown } from "@/components/layout/HeaderCountdown";
import { LightsSwitch } from "@/components/lights/LightsSwitch";
import { FidgetsButton } from "@/components/fidgets/FidgetTile";
import { Avatar, FamilyAvatar } from "@/components/ui/Avatar";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { Backdrop, useScene } from "./Backdrop";
import { useHousehold } from "./Household";
import { UsageTracker } from "./UsageTracker";

// The frame around every screen: the scene, the page, and one bar at the
// bottom. There is no header and no side rail, so the page gets the whole
// screen the way a photo frame does.
//
//   wide   the bottom bar holds the people (who's looking), the five
//          destinations plus Lights as a dock, and any running timer, the countdown,
//          Ember's microphone, a kid's fidgets (while a kid is looking), Settings
//          and, in the corner, the whole house's lights as a round button. The
//          dock adds Lights after the five. The people strip keeps one width
//          whoever is chosen, so the dock never moves.
//   phone  a slim top line (date, a running timer, the microphone, who's
//          looking, Settings), the page scrolling beneath, and the same five
//          destinations as a floating tab bar.
//
// Ember (the voice assistant) and the timers it sets are mounted here once, so
// they are on every screen: components/ember.

const ICONS: Record<NavId, LucideIcon> = {
  today: House,
  calendar: CalendarDays,
  school: Backpack,
  chores: ListChecks,
  kitchen: CookingPot,
};

function useIsActive(): (href: string) => boolean {
  const pathname = usePathname();
  return (href) => (href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(href + "/"));
}

// ── People (the lens) ───────────────────────────────────────────────────────

/**
 * One person in the wide bar: an avatar, growing a name when selected. The
 * name's box is as wide as the longest of `labels` (every name stacked in one
 * grid cell, all but this one invisible), so the strip is the same width
 * whoever is chosen and the dock beside it doesn't move.
 */
function PersonChip({
  active,
  label,
  labels,
  avatar,
  onClick,
}: {
  active: boolean;
  label: string;
  labels: string[];
  avatar: ReactNode;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      aria-label={label}
      onClick={onClick}
      className={`flex h-12 shrink-0 items-center gap-2.5 rounded-full p-1 transition-[background-color,opacity,transform] active:scale-95 ${
        active ? "bg-accent pr-4 text-on-accent" : "opacity-75"
      }`}
    >
      {avatar}
      {active && (
        <span className="grid text-left text-small font-semibold leading-none">
          {labels.map((l) => (
            <span key={l} className={`[grid-area:1/1] ${l === label ? "" : "invisible"}`} aria-hidden={l !== label}>
              {l}
            </span>
          ))}
        </span>
      )}
    </button>
  );
}

/** The people in the wide bar. Tapping the selected person clears the choice. */
function PeopleStrip() {
  const { members, lens, setLens } = useHousehold();
  if (members.length === 0) return null;
  const labels = ["Everyone", ...members.map((m) => m.name)];
  return (
    <div className="dock flex items-center gap-1 rounded-full p-1.5" role="group" aria-label="Who's looking">
      <PersonChip
        active={lens === null}
        label="Everyone"
        labels={labels}
        avatar={<FamilyAvatar size="md" />}
        onClick={() => setLens(null)}
      />
      {members.map((m) => (
        <PersonChip
          key={m.key}
          active={lens?.key === m.key}
          label={m.name}
          labels={labels}
          avatar={<Avatar name={m.name} color={m.color} size="md" />}
          onClick={() => setLens(lens?.key === m.key ? null : m.key)}
        />
      ))}
    </div>
  );
}

/** The people on a phone: one button showing who's selected, opening a picker. */
function PeopleButton({ compact = false }: { compact?: boolean }) {
  const { members, lens, setLens } = useHousehold();
  const [open, setOpen] = useState(false);
  if (members.length === 0) return null;

  const choose = (key: string | null) => {
    setLens(key);
    setOpen(false);
  };

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`Who's looking: ${lens?.name ?? "Everyone"}. Change`}
        className={`dock flex min-h-11 items-center gap-2 rounded-full py-1 pl-1 text-small font-semibold text-fg active:scale-95 ${
          compact ? "pr-1" : "pr-3.5"
        }`}
      >
        {lens ? <Avatar name={lens.name} color={lens.color} size="sm" /> : <FamilyAvatar size="sm" />}
        {!compact && (lens?.name ?? "Everyone")}
      </button>

      {open && (
        <Sheet label="Who's looking" onClose={() => setOpen(false)} size="sm">
          <SheetHeader
            title="Who's looking?"
            subtitle="Pick yourself to see just your day. This phone remembers."
            onClose={() => setOpen(false)}
          />
          <SheetBody>
            <ul className="flex flex-col gap-2">
              <PersonRow
                label="Everyone"
                active={lens === null}
                avatar={<FamilyAvatar size="lg" />}
                onClick={() => choose(null)}
              />
              {members.map((m) => (
                <PersonRow
                  key={m.key}
                  label={m.name}
                  active={lens?.key === m.key}
                  avatar={<Avatar name={m.name} color={m.color} size="lg" />}
                  onClick={() => choose(m.key)}
                />
              ))}
            </ul>
          </SheetBody>
        </Sheet>
      )}
    </>
  );
}

function PersonRow({
  label,
  active,
  avatar,
  onClick,
}: {
  label: string;
  active: boolean;
  avatar: ReactNode;
  onClick: () => void;
}) {
  return (
    <li>
      <button
        type="button"
        aria-pressed={active}
        onClick={onClick}
        className={`flex w-full items-center gap-4 rounded-2xl px-3 py-2.5 text-left font-display text-lead text-fg transition-colors ${
          active ? "bg-fill-2" : "bg-fill active:bg-fill-2"
        }`}
      >
        {avatar}
        <span className="flex-1">{label}</span>
        {active && <Check className="size-6 text-accent" strokeWidth={3} aria-hidden />}
      </button>
    </li>
  );
}

// ── Navigation ──────────────────────────────────────────────────────────────

/**
 * The wall's extra destination: Lights. Only the wide bar has it; the phone's
 * tab bar stays at the five in NAV (the same list), which is why it isn't in NAV.
 */
const WIDE_ONLY: { id: string; label: string; href: string; icon: LucideIcon }[] = [
  { id: "lights", label: "Lights", href: "/lights", icon: Lightbulb },
];

/** The destinations in the wide bar: the five in NAV, then the wall-only ones. */
function Dock() {
  const isActive = useIsActive();
  const items = [...NAV.map((item) => ({ ...item, icon: ICONS[item.id] })), ...WIDE_ONLY];
  return (
    <nav aria-label="Primary" className="dock flex items-center gap-1 rounded-full p-1.5">
      {items.map((item) => {
        const Icon = item.icon;
        const active = isActive(item.href);
        return (
          <Link
            prefetch
            key={item.id}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={`flex h-12 items-center gap-2 rounded-full px-3.5 text-small font-semibold leading-none transition-[background-color,color,transform] active:scale-95 ${
              active ? "bg-accent text-on-accent" : "text-fg-soft"
            }`}
          >
            <Icon className="size-6" strokeWidth={active ? 2.4 : 2} aria-hidden />
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}

function WideBar() {
  const isActive = useIsActive();
  const settings = isActive("/settings");
  // The bar is full: while a timer's chip or the music button is showing, the
  // countdown gives up its name.
  const timing = useTimersRunning();
  const music = useMusicShowing();
  return (
    <footer className="relative hidden h-[5.5rem] shrink-0 items-center justify-between gap-4 px-7 wide:flex">
      <div className="flex shrink-0 items-center">
        <PeopleStrip />
      </div>
      <Dock />
      <div className="flex min-w-0 flex-1 items-center justify-end gap-2.5">
        <MusicChip />
        <TimerChips />
        {/* The countdown takes what's left of the bar. On a narrow wall (the root
            font stops shrinking below about 1250px) that can be too little for its
            numbers: it steps aside then instead of sliding under Settings. */}
        <div className="@container flex min-w-0 flex-1 justify-end">
          <div className="hidden min-w-0 max-w-full @min-[16rem]:flex">
            <HeaderCountdown compact={timing || music} />
          </div>
        </div>
        <EmberButton />
        <FidgetsButton />
        <Link
          prefetch
          href="/settings"
          aria-label="Settings"
          aria-current={settings ? "page" : undefined}
          className={`dock flex size-[3.75rem] shrink-0 items-center justify-center rounded-full transition-transform active:scale-90 ${
            settings ? "text-fg" : "text-fg-soft"
          }`}
        >
          <Settings className="size-6" strokeWidth={settings ? 2.4 : 2} aria-hidden />
        </Link>
        {/* Every light in the house, from any page: the bottom right corner. */}
        <LightsSwitch />
      </div>
    </footer>
  );
}

function TabBar() {
  const isActive = useIsActive();
  return (
    <nav aria-label="Primary" className="relative shrink-0 px-3 pb-2 pt-1 wide:hidden">
      <ul className="dock flex rounded-[1.75rem] p-1.5 pb-safe">
        {NAV.map((item) => {
          const Icon = ICONS[item.id];
          const active = isActive(item.href);
          return (
            <li key={item.id} className="flex-1">
              <Link
                prefetch
                href={item.href}
                aria-current={active ? "page" : undefined}
                className={`flex min-h-[3.25rem] flex-col items-center justify-center gap-1 rounded-[1.25rem] text-[0.6875rem] font-semibold transition-colors ${
                  active ? "bg-accent text-on-accent" : "text-fg-soft"
                }`}
              >
                <Icon className="size-[1.35rem]" strokeWidth={active ? 2.4 : 2} aria-hidden />
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function PhoneBar() {
  const timeZone = useTimeZone();
  const now = useClock();
  const isActive = useIsActive();
  const date = now
    ? now.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", timeZone })
    : "";
  // A phone's top line is full: while a timer's chip or the music button is
  // showing, the date and the name beside the avatar step aside for it.
  const running = useTimersRunning();
  const music = useMusicShowing();
  const timing = running || music;
  return (
    <header className="relative flex h-14 shrink-0 items-center justify-between gap-3 px-4 wide:hidden">
      <span className="flex min-w-0 items-center gap-2 font-display text-lead font-medium text-fg">
        <Flame className="size-5 shrink-0 text-spark" strokeWidth={2.4} aria-hidden />
        {!timing && <span className="truncate">{date || "Hearth"}</span>}
      </span>
      <span className="flex shrink-0 items-center gap-1.5">
        <MusicChip className="size-11" />
        <TimerChips className="h-11 text-body" />
        <EmberButton size="sm" />
        <PeopleButton compact={timing} />
        <Link
          prefetch
          href="/settings"
          aria-label="Settings"
          aria-current={isActive("/settings") ? "page" : undefined}
          className={`dock flex size-11 items-center justify-center rounded-full ${
            isActive("/settings") ? "text-fg" : "text-fg-soft"
          }`}
        >
          <Settings className="size-5" strokeWidth={2} aria-hidden />
        </Link>
      </span>
    </header>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const scene = useScene();
  return (
    <TimersProvider>
      <MusicProvider>
        <div
          className={`scene ${scene.className} relative flex h-dvh w-full flex-col overflow-hidden text-fg`}
          style={scene.style}
        >
          <Backdrop />
          <PhoneBar />
          <main className="relative min-h-0 flex-1 overflow-y-auto wide:overflow-hidden">{children}</main>
          <WideBar />
          <TabBar />
        </div>
        <EmberMount />
        <UsageTracker />
      </MusicProvider>
    </TimersProvider>
  );
}
