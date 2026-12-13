import { createElement } from "react";
import {
  Backpack,
  Bath,
  BedDouble,
  Bird,
  Blocks,
  BookOpen,
  Boxes,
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
  Microwave,
  Music,
  PaintBucket,
  PawPrint,
  Rabbit,
  Recycle,
  Shirt,
  Smile,
  SoapDispenserDroplet,
  Sofa,
  Sparkles,
  SprayCan,
  Sprout,
  Toilet,
  Trash2,
  UtensilsCrossed,
  WashingMachine,
  Wind,
  type LucideIcon,
} from "lucide-react";

// A picture for a chore or a room, guessed from its name. Tada! sends names
// only (no icon field), and the kids read pictures faster than words, so the
// Chores page puts one beside every chore and room. A guess that misses falls
// back to a neutral sparkle; it never hides the name.
//
// Order matters: the first rule whose words appear wins, so the specific words
// come before the general ones ("brush teeth" is teeth, not cleaning; "feed
// the dog" is the dog, not a generic pet; "clean the toilet" is the toilet).
// Whole words only where a prefix would mislead: "bath" is not "bathroom"
// ("mop the bathroom floor" is the mop), "read" is not "ready". The rules
// were checked against the family's real chore names on 2026-12-13.

type Rule = [RegExp, LucideIcon];

const CHORE_RULES: Rule[] = [
  [/\b(teeth|tooth|floss)/, Smile],
  [/\btoilet/, Toilet],
  [/\bmicrowave/, Microwave],
  [/\b(mirror|window|glass)/, SprayCan],
  [/\bsink\b|\bcounters?\b/, SoapDispenserDroplet],
  [/\b(dog|puppy|walk the)/, Dog],
  [/\b(cat|kitty|litter)\b/, Cat],
  [/\b(fish|aquarium)\b/, Fish],
  [/\b(bird|chicken|eggs?)\b/, Bird],
  [/\b(rabbit|bunny|hamster|guinea|gerbil)/, Rabbit],
  [/\b(feed|pets?)\b/, PawPrint],
  [/\bbeds?\b|pillow|sheets/, BedDouble],
  [/\b(shower|bath|bathe|wash (your )?(hair|face|hands))\b/, Bath],
  [/\b(laundry|clothes|socks|shirt|hamper|pajamas?|dress)\b/, Shirt],
  [/\b(dish|dishes|plate|table|dinner|lunch|breakfast|dishwasher|cups?)\b/, UtensilsCrossed],
  [/\brecycl/, Recycle],
  [/\b(trash|garbage|rubbish|bins?)\b/, Trash2],
  [/\b(toy|toys|lego|blocks|games?)\b/, Blocks],
  [/\b(homework|backpack|school|bag|lunchbox)\b/, Backpack],
  [/\b(read|reading|book|books)\b/, BookOpen],
  [/\b(plants?|water the|garden|flowers?|weeds?)\b/, Sprout],
  [/\b(shoes?|boots|coats?)\b/, Footprints],
  [/\b(piano|music|practice|guitar|violin|instrument)\b/, Music],
  [/\b(exercise|stretch|run|workout|play outside)\b/, Dumbbell],
  [/\bdoors?\b|handle/, DoorOpen],
  [/\b(organi[sz]e|sort|put away)\b/, Boxes],
  [/\bmop/, PaintBucket],
  [/\bvacuum/, Wind],
  [/\b(sweep|clean|tidy|wipe|dust|pick up|scrub)\b/, BrushCleaning],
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
