import { createElement } from "react";
import {
  Backpack,
  Bath,
  BedDouble,
  Bird,
  Blocks,
  BookOpen,
  BrushCleaning,
  Car,
  Cat,
  CookingPot,
  DoorOpen,
  Dog,
  Dumbbell,
  Fish,
  Footprints,
  Home,
  Lamp,
  Music,
  PawPrint,
  Rabbit,
  Recycle,
  Shirt,
  Smile,
  Sofa,
  Sparkles,
  Sprout,
  Trash2,
  UtensilsCrossed,
  WashingMachine,
  type LucideIcon,
} from "lucide-react";

// A picture for a chore or a room, guessed from its name. Tada! sends names
// only (no icon field), and the kids read pictures faster than words, so the
// Chores page puts one beside every chore and room. A guess that misses falls
// back to a neutral sparkle; it never hides the name.
//
// Order matters: the first rule whose words appear wins, so the specific words
// come before the general ones ("brush teeth" is teeth, not cleaning; "feed
// the dog" is the dog, not a generic pet).

type Rule = [RegExp, LucideIcon];

const CHORE_RULES: Rule[] = [
  [/\b(teeth|tooth|floss)/, Smile],
  [/\b(dog|puppy|walk the)/, Dog],
  [/\b(cat|kitty|litter)/, Cat],
  [/\b(fish|aquarium|tank)/, Fish],
  [/\b(bird|chicken|egg)/, Bird],
  [/\b(rabbit|bunny|hamster|guinea|gerbil)/, Rabbit],
  [/\b(feed|pet)/, PawPrint],
  [/\bbed\b|\bbeds\b|pillow|sheets/, BedDouble],
  [/\b(shower|bath|wash (your )?(hair|face|hands))/, Bath],
  [/\b(laundry|clothes|socks|shirt|hamper|pajama|dress)/, Shirt],
  [/\b(dish|dishes|plate|table|dinner|lunch|breakfast|dishwasher|cup)/, UtensilsCrossed],
  [/\b(recycl)/, Recycle],
  [/\b(trash|garbage|rubbish|bin)/, Trash2],
  [/\b(toy|toys|lego|blocks|games?)\b/, Blocks],
  [/\b(homework|backpack|school|bag|lunchbox)/, Backpack],
  [/\b(read|reading|book|books)/, BookOpen],
  [/\b(plant|plants|water the|garden|flower|weed)/, Sprout],
  [/\b(shoe|shoes|boots|coat)/, Footprints],
  [/\b(piano|music|practice|guitar|violin|instrument)/, Music],
  [/\b(exercise|stretch|run|workout|outside|play outside)/, Dumbbell],
  [/\b(vacuum|sweep|mop|clean|tidy|wipe|dust|pick up)/, BrushCleaning],
];

const ROOM_RULES: Rule[] = [
  [/kitchen|pantry/, CookingPot],
  [/bath|powder|toilet/, Bath],
  [/laundry|utility/, WashingMachine],
  [/bed|nursery/, BedDouble],
  [/living|family|den|lounge/, Sofa],
  [/dining/, UtensilsCrossed],
  [/entry|hall|mud|foyer|stairs|porch/, DoorOpen],
  [/office|study/, Lamp],
  [/garage|car/, Car],
  [/yard|garden|patio|deck|outside/, Sprout],
  [/play|kids|toy/, Blocks],
];

function pick(name: string, rules: Rule[], fallback: LucideIcon): LucideIcon {
  const text = name.toLowerCase();
  for (const [pattern, icon] of rules) {
    if (pattern.test(text)) return icon;
  }
  return fallback;
}

/** The picture for a chore, from its name. */
export function choreIcon(name: string): LucideIcon {
  return pick(name, CHORE_RULES, Sparkles);
}

/** The picture for a room, from its name. */
export function roomIcon(name: string): LucideIcon {
  return pick(name, ROOM_RULES, Home);
}

/**
 * Renders a chore's or a room's picture. The lookups return stable module-level
 * lucide components (not components made during render), so they go through
 * `createElement`, which keeps the static-components lint rule from mistaking
 * the lookup for a new component (the same pattern as `FoodGlyph`).
 */
export function NameIcon({
  name,
  kind,
  className,
  strokeWidth = 2,
}: {
  name: string;
  kind: "chore" | "room";
  className?: string;
  strokeWidth?: number;
}) {
  const icon = kind === "room" ? roomIcon(name) : choreIcon(name);
  return createElement(icon, { className, strokeWidth, "aria-hidden": true });
}
