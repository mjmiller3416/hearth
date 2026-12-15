"use client";

import { useEffect, useState } from "react";
import {
  BookOpen,
  Check,
  Clock,
  Flame,
  Gauge,
  Lightbulb,
  type LucideIcon,
  Salad,
  Timer,
  Users,
  Utensils,
  X,
} from "lucide-react";
import type { CardRecipe, Ingredient, MealCard, MealCardPayload } from "@/lib/spoon/types";
import { Button, IconButton, Segmented } from "@/components/ui/Button";
import { EmptyState, Loading } from "@/components/ui/Tile";
import { Pager } from "@/components/ui/Pager";
import { Sheet, SheetBody, SheetFooter } from "@/components/ui/Sheet";
import { categoryLabel, unitLabel } from "@/lib/spoon/format";
import { useIdleHold } from "@/hooks/useIdleReset";
import { FoodGlyph, mealTone, type MealTone } from "./mealVisuals";

// The meal card (spec §4.5): opens when a meal is tapped, anywhere it appears.
// Every recipe the meal is made of (main dish first, then sides), each with its
// ingredients and step-by-step directions: the same card Enchanted Spoon shows
// in its planner. Read-only (D6) but for "Mark as cooked"; planning stays in
// Enchanted Spoon.

/** "1 lb", "3 cloves", "2 tbsp"; plain numbers (JS already drops a trailing .0). */
function formatQuantity(quantity: number | null, unit: string | null): string {
  const u = unit ? unitLabel(unit) : null;
  if (quantity == null) return u ?? "";
  return u ? `${quantity} ${u}` : String(quantity);
}

// Ingredients are grouped by aisle, the way a shopping list reads. Known
// categories sort in a sensible kitchen order; anything else falls to the end.
// Enchanted Spoon sends lowercase slugs ("oils-and-vinegars"), so groups are
// keyed on the slug and labeled with `categoryLabel`.
const CATEGORY_ORDER = [
  "produce",
  "meat",
  "seafood",
  "dairy",
  "bakery",
  "bread",
  "pasta",
  "canned",
  "frozen",
  "pantry",
  "oils and vinegars",
  "spices",
  "other",
];

function groupIngredients(ingredients: Ingredient[]): Array<{ category: string; items: Ingredient[] }> {
  const byCategory = new Map<string, Ingredient[]>();
  for (const ing of ingredients) {
    const category = categoryLabel(ing.category?.trim() || "other");
    const bucket = byCategory.get(category);
    if (bucket) bucket.push(ing);
    else byCategory.set(category, [ing]);
  }
  const rank = (label: string) => {
    const i = CATEGORY_ORDER.indexOf(label.toLowerCase());
    return i === -1 ? CATEGORY_ORDER.length - 1 : i;
  };
  return [...byCategory.keys()]
    .sort((a, b) => rank(a) - rank(b) || (a === "Other" ? 1 : b === "Other" ? -1 : a.localeCompare(b)))
    .map((category) => ({ category, items: byCategory.get(category)! }));
}

function SectionHeader({ icon: Icon, label }: { icon: LucideIcon; label: string }) {
  return (
    <h4 className="mb-3 flex items-center gap-2.5 text-small font-semibold uppercase tracking-[0.08em] text-fg-soft">
      <Icon className="size-5 text-fg-faint" strokeWidth={2} aria-hidden />
      {label}
    </h4>
  );
}

/** The prep / cook / total / servings / difficulty row. */
function Stats({ recipe }: { recipe: CardRecipe }) {
  const stats: Array<{ icon: LucideIcon; label: string; value: string }> = [];
  if (recipe.prepTime != null) stats.push({ icon: Timer, label: "Prep", value: `${recipe.prepTime} min` });
  if (recipe.cookTime != null) stats.push({ icon: Flame, label: "Cook", value: `${recipe.cookTime} min` });
  if (recipe.totalTime != null) stats.push({ icon: Clock, label: "Total", value: `${recipe.totalTime} min` });
  if (recipe.servings != null) stats.push({ icon: Users, label: "Serves", value: String(recipe.servings) });
  if (recipe.difficulty) stats.push({ icon: Gauge, label: "Level", value: recipe.difficulty });
  if (stats.length === 0) return null;
  return (
    <dl className="mb-5 flex flex-wrap gap-2">
      {stats.map((s) => (
        <div key={s.label} className="flex items-center gap-2 rounded-full bg-fill px-3.5 py-2">
          <s.icon className="size-4 text-fg-faint" strokeWidth={2} aria-hidden />
          <dt className="text-tiny text-fg-faint">{s.label}</dt>
          <dd className="text-small font-semibold text-fg">{s.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * A recipe's name, its "Side" badge, its stats and its description. The name
 * is left off when it only repeats the meal's (the hero already says it: the
 * title appeared twice on the first page, UI handoff 2026-12-14).
 */
function RecipeHead({ recipe, mealTitle }: { recipe: CardRecipe; mealTitle: string }) {
  const showName = recipe.role === "side" || !sameName(recipe.name, mealTitle);
  return (
    <>
      {showName && (
        <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2">
          <h3 className="font-display text-big font-medium leading-tight text-fg">{recipe.name}</h3>
          {recipe.role === "side" && (
            <span className="rounded-full bg-fill px-3 py-1 text-tiny font-semibold uppercase tracking-wide text-fg-soft">
              Side
            </span>
          )}
        </div>
      )}
      <Stats recipe={recipe} />
      {recipe.description && (
        <p className="mb-5 text-body leading-relaxed text-fg-soft">{recipe.description}</p>
      )}
    </>
  );
}

/** Same words, ignoring case and spacing. */
function sameName(a: string, b: string): boolean {
  const norm = (t: string) => t.trim().replace(/\s+/g, " ").toLowerCase();
  return norm(a) === norm(b);
}

/** One recipe's ingredients, grouped by aisle. */
function IngredientList({ recipe, tone }: { recipe: CardRecipe; tone: MealTone }) {
  if (recipe.ingredients.length === 0) {
    return <p className="text-body text-fg-faint">No ingredients listed.</p>;
  }
  return (
    <div className="space-y-4">
      {groupIngredients(recipe.ingredients).map((group) => (
        <div key={group.category}>
          <p className="mb-1.5 break-after-avoid text-tiny font-semibold uppercase tracking-[0.1em] text-fg-faint">
            {group.category}
          </p>
          <ul className="flex flex-col gap-1.5">
            {group.items.map((ing, i) => {
              const measure = formatQuantity(ing.quantity, ing.unit).trim();
              return (
                <li key={`${ing.name}-${i}`} className="flex items-baseline gap-2.5 text-body text-fg">
                  <span
                    className="relative top-[-0.15em] size-1.5 shrink-0 rounded-full"
                    style={{ background: tone.ink }}
                    aria-hidden
                  />
                  <span className="min-w-0">
                    {measure && <span className="font-semibold">{measure} </span>}
                    {ing.name}
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** One recipe's numbered steps, then its tip. */
function Directions({ recipe }: { recipe: CardRecipe }) {
  return (
    <>
      {recipe.steps.length === 0 ? (
        <p className="text-body text-fg-faint">No directions listed.</p>
      ) : (
        <ol className="space-y-3.5">
          {recipe.steps.map((step, i) => (
            <li key={i} className="flex gap-3.5 text-body leading-relaxed text-fg">
              <span
                className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full bg-accent font-display text-small leading-none text-on-accent"
                aria-hidden
              >
                {i + 1}
              </span>
              <span className="min-w-0">{step}</span>
            </li>
          ))}
        </ol>
      )}
      {recipe.notes && (
        // Labeled: an unlabeled box under the last step read as a stray paragraph.
        <div className="page-keep mt-5 rounded-2xl bg-fill p-4">
          <p className="mb-1.5 flex items-center gap-2 text-tiny font-semibold uppercase tracking-[0.1em] text-fg-soft">
            <Lightbulb className="size-4 text-fg-faint" strokeWidth={2.25} aria-hidden />
            Tip
          </p>
          <p className="text-body text-fg-soft">{recipe.notes}</p>
        </div>
      )}
    </>
  );
}

/** A recipe whole, top to bottom: how a phone reads it (it scrolls). */
function RecipeBlock({
  recipe,
  isFirst,
  tone,
  mealTitle,
}: {
  recipe: CardRecipe;
  isFirst: boolean;
  tone: MealTone;
  mealTitle: string;
}) {
  return (
    <section className={isFirst ? "" : "border-t border-line pt-7"}>
      <RecipeHead recipe={recipe} mealTitle={mealTitle} />
      <div className="space-y-8">
        <div>
          <SectionHeader icon={BookOpen} label="Ingredients" />
          <IngredientList recipe={recipe} tone={tone} />
        </div>
        <div>
          <SectionHeader icon={Utensils} label="Directions" />
          <Directions recipe={recipe} />
        </div>
      </div>
    </section>
  );
}

/**
 * The card on a wide screen: one recipe at a time, its ingredients staying put
 * in the left column while only its directions turn pages on the right. Paging
 * the two together left later pages with an empty left column (UI handoff,
 * 2026-12-14), and a cook wants the list in view at every step. A meal with
 * sides gets a switch along the top, main dish first; the ingredients page by
 * themselves only if one recipe's list can't fit.
 */
function WideRecipes({ card, tone, mealTitle }: { card: MealCard; tone: MealTone; mealTitle: string }) {
  const [picked, setPicked] = useState(card.recipes[0]?.id ?? "");
  const recipe = card.recipes.find((r) => r.id === picked) ?? card.recipes[0];
  if (!recipe) return null;
  return (
    <div className="hidden min-h-0 flex-1 flex-col gap-4 px-7 py-5 wide:flex">
      {card.recipes.length > 1 && (
        <Segmented
          label="Recipe"
          className="self-start"
          value={recipe.id}
          onChange={setPicked}
          options={card.recipes.map((r) => ({
            value: r.id,
            label: r.role === "side" ? `${r.name} (side)` : r.name,
          }))}
        />
      )}
      <div className="flex min-h-0 flex-1 gap-10">
        <aside className="flex min-h-0 w-[36%] shrink-0 flex-col">
          <SectionHeader icon={BookOpen} label="Ingredients" />
          <Pager key={recipe.id} label="Ingredient pages">
            <IngredientList recipe={recipe} tone={tone} />
          </Pager>
        </aside>
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <Pager key={recipe.id} label="Direction pages">
            <RecipeHead recipe={recipe} mealTitle={mealTitle} />
            <SectionHeader icon={Utensils} label="Directions" />
            <Directions recipe={recipe} />
          </Pager>
        </div>
      </div>
    </div>
  );
}

export function MealCardPanel({
  mealId,
  mealName,
  onClose,
  onCooked,
}: {
  mealId: string;
  /** The name from the plan row, shown as the header until the card loads. */
  mealName: string;
  onClose: () => void;
  /** Mark this meal cooked and dismiss. Omit to hide the action. */
  onCooked?: () => void;
}) {
  const [card, setCard] = useState<MealCard | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error" | "gone">("loading");
  const [attempt, setAttempt] = useState(0);

  // A recipe is read while cooking, hands busy, nobody touching the screen:
  // hold off the idle resets that would close it and send the wall home.
  useIdleHold(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await fetch(`/api/meals/${encodeURIComponent(mealId)}`, { cache: "no-store" });
        if (!res.ok) throw new Error(`card ${res.status}`);
        const data = (await res.json()) as MealCardPayload;
        if (cancelled) return;
        if (!data.card) {
          setState("gone");
          return;
        }
        setCard(data.card);
        setState("ready");
      } catch {
        if (!cancelled) setState("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [mealId, attempt]);

  const title = card?.mealName ?? mealName;
  const tone = mealTone(card?.mealId ?? mealId);
  const heroImage =
    card?.recipes.find((r) => r.role === "main")?.imageUrl ?? card?.recipes[0]?.imageUrl ?? null;

  return (
    <Sheet label={title} onClose={onClose} size="xl">
      {/* Hero: a photo when Enchanted Spoon has one, else the meal's tone. */}
      <div className="relative h-36 w-full shrink-0 wide:h-44">
        {heroImage ? (
          <>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={heroImage} alt="" className="h-full w-full object-cover" />
            <div className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/10 to-transparent" />
            <h2 className="absolute inset-x-0 bottom-0 px-5 pb-4 font-display text-big font-medium leading-tight text-white wide:px-7">
              {title}
            </h2>
          </>
        ) : (
          <div
            className="relative h-full w-full overflow-hidden"
            style={{ backgroundColor: tone.bg, backgroundImage: tone.gradient }}
          >
            <FoodGlyph
              name={title}
              className="pointer-events-none absolute -bottom-8 -right-4 size-48 text-white opacity-25"
              strokeWidth={1.25}
            />
            <h2 className="absolute inset-x-0 bottom-0 px-5 pb-4 pr-16 font-display text-big font-medium leading-tight text-white wide:px-7">
              {title}
            </h2>
          </div>
        )}
        <IconButton
          label="Close"
          onClick={onClose}
          variant="secondary"
          className="absolute right-3 top-3 !bg-white !text-night shadow-float"
        >
          <X className="size-6" strokeWidth={2} aria-hidden />
        </IconButton>
      </div>

      {state === "ready" && card ? (
        <>
          <WideRecipes card={card} tone={tone} mealTitle={title} />
          {/* A phone: each recipe whole, one after another, scrolling. */}
          <SheetBody className="wide:hidden" contentClassName="space-y-7">
            {card.recipes.map((recipe, i) => (
              <RecipeBlock key={recipe.id} recipe={recipe} isFirst={i === 0} tone={tone} mealTitle={title} />
            ))}
          </SheetBody>
        </>
      ) : (
        <SheetBody>
          {state === "gone" ? (
            <EmptyState icon={Salad} title="This meal isn't on the plan anymore" />
          ) : state === "error" ? (
            <EmptyState
              icon={Salad}
              title="Couldn't open this recipe"
              action={<Button onClick={() => { setState("loading"); setAttempt((n) => n + 1); }}>Try again</Button>}
            >
              Enchanted Spoon didn&rsquo;t answer.
            </EmptyState>
          ) : (
            <Loading rows={5} />
          )}
        </SheetBody>
      )}

      {onCooked && (
        <SheetFooter>
          <span className="hidden flex-1 text-tiny text-fg-faint wide:block">
            Cooked meals leave the plan. Bring one back in Enchanted Spoon.
          </span>
          <Button variant="primary" className="flex-1 wide:flex-none" onClick={onCooked}>
            <Check className="size-5" strokeWidth={2.75} aria-hidden />
            Mark as cooked
          </Button>
        </SheetFooter>
      )}
    </Sheet>
  );
}

/** A meal's supporting facts (time, sides), the same wherever a meal shows. */
export function MealMeta({
  totalTime,
  sideDishCount,
}: {
  totalTime: number | null;
  sideDishCount: number;
}) {
  const items: Array<{ icon: LucideIcon; text: string }> = [];
  if (totalTime != null) items.push({ icon: Clock, text: `${totalTime} min` });
  if (sideDishCount > 0) {
    items.push({ icon: Salad, text: `${sideDishCount} ${sideDishCount === 1 ? "side" : "sides"}` });
  }
  if (items.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-small text-fg-soft">
      {items.map(({ icon: Icon, text }) => (
        <span key={text} className="flex items-center gap-1.5">
          <Icon className="size-4" strokeWidth={2.25} aria-hidden />
          {text}
        </span>
      ))}
    </div>
  );
}
