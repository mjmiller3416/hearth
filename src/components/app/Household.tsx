"use client";

import { createContext, useCallback, useContext, useMemo, type ReactNode } from "react";
import type { HouseholdMember } from "@/lib/household";
import { setPref, usePref } from "@/lib/prefs";

// The household and the lens.
//
// The lens is the app's one "who's looking" choice. Nobody selected is the
// shared view: everything for everyone, the right thing for a wall across the
// room. Pick a person and every screen narrows to them: their events, their
// school day, their chores, their own tiles. A phone remembers its lens, so a
// kid's phone opens on that kid's day; a shared screen forgets it when left
// alone (IdleHome).
//
// The lens is attribution, not authentication (spec §6.3): the household trusts
// whoever is holding the device, exactly as it does for checking off a chore.

interface HouseholdValue {
  members: HouseholdMember[];
  /** The selected person, or null for everyone. */
  lens: HouseholdMember | null;
  setLens: (key: string | null) => void;
  /** Look a member up by MEMBERS key. */
  byKey: (key: string) => HouseholdMember | undefined;
  /**
   * What a person's avatar says: their initial, or two letters ("Ma", "Mi")
   * when another member's name starts with the same letter. Looked up by name,
   * so every Avatar gets it without its caller knowing; null for a name that
   * isn't a member.
   */
  initialsFor: (name: string) => string | null;
}

const HouseholdContext = createContext<HouseholdValue>({
  members: [],
  lens: null,
  setLens: () => {},
  byKey: () => undefined,
  initialsFor: () => null,
});

/** Each member's avatar letters: one, or two where first letters clash. */
function initialsOf(members: HouseholdMember[]): Map<string, string> {
  const byLetter = new Map<string, number>();
  for (const m of members) {
    const letter = m.name.slice(0, 1).toUpperCase();
    byLetter.set(letter, (byLetter.get(letter) ?? 0) + 1);
  }
  const out = new Map<string, string>();
  for (const m of members) {
    const first = m.name.slice(0, 1).toUpperCase();
    out.set(m.name, (byLetter.get(first) ?? 0) > 1 ? first + m.name.slice(1, 2).toLowerCase() : first);
  }
  return out;
}

export function HouseholdProvider({
  members,
  children,
}: {
  members: HouseholdMember[];
  children: ReactNode;
}) {
  const stored = usePref("lens");
  const setLens = useCallback((key: string | null) => setPref("lens", key), []);

  const value = useMemo<HouseholdValue>(() => {
    const map = new Map(members.map((m) => [m.key, m]));
    const initials = initialsOf(members);
    return {
      members,
      // A stored key that no longer names a member is simply "everyone".
      lens: stored ? map.get(stored) ?? null : null,
      setLens,
      byKey: (key) => map.get(key),
      initialsFor: (name) => initials.get(name) ?? null,
    };
  }, [members, stored, setLens]);

  return <HouseholdContext.Provider value={value}>{children}</HouseholdContext.Provider>;
}

export function useHousehold(): HouseholdValue {
  return useContext(HouseholdContext);
}
