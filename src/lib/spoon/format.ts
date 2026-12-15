import { dateFormat } from "@/lib/intl";
import type { PlannedMeal, ShoppingItem } from "./types";

// Client-safe presentation helpers for Enchanted Spoon data, shared by Today
// and the Kitchen page.

// ── Meal plan ───────────────────────────────────────────────────────────────

export interface PlanDay {
  /** "Tonight", "Tomorrow", a weekday, or "Up next" for an unscheduled entry. */
  label: string;
  /** "Nov 20", or null for an unscheduled entry. */
  sub: string | null;
  /** Whole days from today (0 = today), or null when unscheduled. */
  offset: number | null;
}

/** "YYYY-MM-DD" for a Date's local fields. */
export function isoDay(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/**
 * How a plan entry's day reads relative to `today` (a household-zone "now").
 * Enchanted Spoon's planner is a queue, so an entry may have no date at all.
 */
export function planDay(iso: string | null, today: Date): PlanDay {
  const parts = iso ? iso.split("-").map(Number) : [];
  const [y, m, d] = parts;
  if (!y || !m || !d) return { label: "Up next", sub: null, offset: null };
  const date = new Date(y, m - 1, d);
  const base = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  const offset = Math.round((date.getTime() - base.getTime()) / 86_400_000);
  const sub = dateFormat({ month: "short", day: "numeric" }).format(date);
  if (offset === 0) return { label: "Tonight", sub, offset };
  if (offset === 1) return { label: "Tomorrow", sub, offset };
  if (offset === -1) return { label: "Yesterday", sub, offset };
  return { label: dateFormat({ weekday: "long" }).format(date), sub, offset };
}

/**
 * Tonight's dinner: the entry scheduled for today, else the first entry still
 * waiting in the queue with no date (what Enchanted Spoon would cook next).
 */
export function tonightsMeal(meals: PlannedMeal[], today: Date): PlannedMeal | null {
  const iso = isoDay(today);
  return (
    meals.find((m) => m.scheduledDate === iso) ??
    meals.find((m) => m.scheduledDate === null) ??
    null
  );
}

// ── Shopping list ───────────────────────────────────────────────────────────

/** Where uncategorized rows go, and the group that always sorts last. */
const OTHER = "other";

/**
 * "oils-and-vinegars" → "Oils and vinegars"; Enchanted Spoon stores slugs (the
 * recipe card's ingredient groups too, where "OILS-AND-VINEGARS" showed raw).
 * A label that is already words ("Produce") comes back as it was.
 */
export function categoryLabel(slug: string): string {
  const words = slug.replace(/[-_]+/g, " ").replace(/\s+/g, " ").trim().toLowerCase();
  return words ? words[0].toUpperCase() + words.slice(1) : "Other";
}

// The kitchen's usual spellings of a unit, from what recipes and Enchanted
// Spoon write ("tbs", "Tbsp.", "T"). Formatted here rather than in Enchanted
// Spoon so stored recipes need no change. Only abbreviations whose meaning is
// sure; anything else is shown as written.
const UNIT_SPELLINGS: Record<string, string> = {
  t: "tsp",
  tsp: "tsp",
  tsps: "tsp",
  teaspoon: "tsp",
  teaspoons: "tsp",
  T: "tbsp",
  tb: "tbsp",
  tbs: "tbsp",
  tbl: "tbsp",
  tbls: "tbsp",
  tbsp: "tbsp",
  tbsps: "tbsp",
  tablespoon: "tbsp",
  tablespoons: "tbsp",
  oz: "oz",
  ozs: "oz",
  lb: "lb",
  lbs: "lb",
  c: "cup",
  gal: "gal",
  qt: "qt",
  pt: "pt",
  ml: "ml",
  l: "L",
  g: "g",
  kg: "kg",
};

/**
 * One unit in the usual kitchen spelling: "tbs" → "tbsp", "Tsp." → "tsp".
 * A capital "T" alone is a tablespoon and a small "t" a teaspoon, as cookbooks
 * write them; everything else is matched without case and a trailing period.
 */
export function unitLabel(unit: string): string {
  const raw = unit.trim();
  if (raw === "T") return "tbsp";
  const key = raw.replace(/\.$/, "");
  return UNIT_SPELLINGS[key] ?? UNIT_SPELLINGS[key.toLowerCase()] ?? raw;
}

function formatNumber(n: number): string {
  return Number.isInteger(n) ? String(n) : String(Math.round(n * 100) / 100);
}

/** "1 lb", "6", or nothing for a bare quantity-1 item (the manual default). */
export function quantityText(item: ShoppingItem): string | null {
  const { quantity, unit } = item;
  if (unit) return quantity ? `${formatNumber(quantity)} ${unitLabel(unit)}` : unitLabel(unit);
  if (quantity && quantity !== 1) return formatNumber(quantity);
  return null;
}

export interface CategoryGroup {
  slug: string;
  items: ShoppingItem[];
}

/** Rows grouped by category the way the app groups them: A→Z, "other" last. */
export function groupByCategory(items: ShoppingItem[]): CategoryGroup[] {
  const groups = new Map<string, ShoppingItem[]>();
  for (const item of items) {
    const slug = (item.category ?? "").trim().toLowerCase() || OTHER;
    const list = groups.get(slug);
    if (list) list.push(item);
    else groups.set(slug, [item]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => {
      if (a === OTHER) return 1;
      if (b === OTHER) return -1;
      return a.localeCompare(b);
    })
    .map(([slug, list]) => ({
      slug,
      items: [...list].sort((x, y) => x.name.localeCompare(y.name)),
    }));
}
