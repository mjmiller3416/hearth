"use client";

import { useCallback, useState } from "react";
import { ArrowLeftRight, Check, CookingPot, ShoppingBasket, UtensilsCrossed } from "lucide-react";
import { useTimeZone } from "@/components/common/TimeZone";
import { AmazonTile } from "@/components/amazon/AmazonTile";
import { MealCardPanel } from "@/components/meals/MealCardPanel";
import { MealTile } from "@/components/meals/MealTile";
import { ArrangeGrid } from "@/components/meals/ArrangeGrid";
import { AddItemBar, ShoppingItems } from "@/components/shopping/ShoppingPanel";
import { Button, Segmented } from "@/components/ui/Button";
import { AsOf, EmptyState, SourceGate, Tile } from "@/components/ui/Tile";
import { Page } from "@/components/ui/Page";
import { useAmazonList, useMealPlan, useShoppingList } from "@/hooks/useHub";
import { useIdleReset } from "@/hooks/useIdleReset";
import { zonedNow } from "@/lib/calendar/dates";
import type { PlannedMeal } from "@/lib/spoon/types";
import { Pager } from "@/components/ui/Pager";

// Kitchen: the meal plan and the shopping list together, because in the kitchen
// they are one job (what's for dinner, do we have what it needs). Both come
// from Enchanted Spoon, which still owns the plan and all the list's logic
// (spec D6): the plan takes "Mark cooked" and a new order ("Arrange", 2026-12-14,
// Maryann's ask), and the list takes additions. Adding, removing and swapping
// meals stay in Enchanted Spoon.
//
// The Amazon list (Hearth's own, spec D20) shares the shopping side while it has
// anything on it.
//
// On a wide screen the two sit side by side. A phone shows one at a time.

type Tab = "meals" | "shopping";

/** The plan's grid, the same whether it is being arranged or not. */
const GRID_CLASS = "grid gap-3 wide:gap-4";
const GRID_STYLE = { gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, 16rem), 1fr))" };

export function KitchenView({ initialTab }: { initialTab: Tab }) {
  const timeZone = useTimeZone();
  const plan = useMealPlan();
  const list = useShoppingList();
  const amazon = useAmazonList();
  const [tab, setTab] = useState<Tab>(initialTab);
  const [open, setOpen] = useState<PlannedMeal | null>(null);
  // Arranging: each meal shows its place and is dragged to a new one (ArrangeGrid).
  const [arranging, setArranging] = useState(false);
  const today = zonedNow(timeZone);
  const canArrange = plan.meals.length > 1;

  const clearPlanError = plan.clearError;
  const clearNotice = list.clearNotice;
  const saveOrder = plan.saveOrder;
  useIdleReset(
    useCallback(() => {
      setOpen(null);
      setArranging(false);
      saveOrder();
      clearPlanError();
      clearNotice();
    }, [clearPlanError, clearNotice, saveOrder]),
  );

  const meals = (
    <Tile
      tone="glass"
      title="Dinner plan"
      icon={UtensilsCrossed}
      className="wide:h-full wide:flex-[3]"
      bodyClassName="flex flex-col"
      stamp={<AsOf isStale={plan.state.isStale} lastUpdated={plan.state.lastUpdated} />}
      action={
        arranging ? (
          <Button
            size="sm"
            variant="primary"
            onClick={() => {
              setArranging(false);
              plan.saveOrder();
            }}
          >
            <Check className="size-4" strokeWidth={3} aria-hidden />
            Done
          </Button>
        ) : canArrange ? (
          <Button size="sm" onClick={() => setArranging(true)}>
            <ArrowLeftRight className="size-4" strokeWidth={2.75} aria-hidden />
            Arrange
          </Button>
        ) : undefined
      }
    >
      <Pager label="Dinner pages">
        <SourceGate
          state={plan.state}
          configured={plan.configured}
          app="Enchanted Spoon"
          what="The week's dinners"
          rows={4}
        >
          {plan.all.length === 0 ? (
            <EmptyState icon={CookingPot} title="No meals planned yet">
              Meals you plan in Enchanted Spoon show up here.
            </EmptyState>
          ) : plan.meals.length === 0 ? (
            <EmptyState icon={CookingPot} title="All cooked">
              Plan the next meals in Enchanted Spoon and they&rsquo;ll appear here.
            </EmptyState>
          ) : arranging && canArrange ? (
            <>
              <p className="pb-3 text-body text-fg-soft">
                Drag each dinner to its place. Number 1 is next.
              </p>
              <ArrangeGrid
                meals={plan.meals}
                today={today}
                onMove={plan.moveTo}
                className={GRID_CLASS}
                style={GRID_STYLE}
              />
            </>
          ) : (
            <div className={GRID_CLASS} style={GRID_STYLE}>
              {plan.meals.map((meal, index) => (
                <MealTile
                  key={meal.entryId}
                  meal={meal}
                  today={today}
                  index={index}
                  onOpen={() => setOpen(meal)}
                  onCook={() => plan.cook(meal)}
                />
              ))}
            </div>
          )}
          {plan.error && (
            <p className="pt-3 text-small text-bad" role="status">
              {plan.error}
            </p>
          )}
        </SourceGate>
      </Pager>
    </Tile>
  );

  const shopping = (
    <Tile
      tone="paper"
      title="Shopping list"
      icon={ShoppingBasket}
      className="wide:min-h-0 wide:flex-1"
      bodyClassName="flex flex-col gap-4"
      stamp={<AsOf isStale={list.state.isStale} lastUpdated={list.state.lastUpdated} />}
    >
      <SourceGate
        state={list.state}
        configured={list.configured}
        app="Enchanted Spoon"
        what="The shopping list"
        rows={5}
      >
        <AddItemBar list={list} />
        <Pager label="Shopping pages">
          <ShoppingItems list={list} />
        </Pager>
      </SourceGate>
    </Tile>
  );

  return (
    <Page
      title="Kitchen"
      controls={
        <Segmented
          className="wide:hidden"
          label="Kitchen section"
          value={tab}
          onChange={setTab}
          options={[
            { value: "meals", label: "Meals" },
            { value: "shopping", label: "Shopping" },
          ]}
        />
      }
    >
      <div className="flex flex-col gap-5 wide:h-full wide:flex-row">
        <div className={`min-h-0 wide:flex wide:flex-[3] ${tab === "meals" ? "" : "hidden"}`}>
          {meals}
        </div>
        <div
          className={`min-h-0 flex-col gap-5 wide:flex wide:flex-[2] ${tab === "shopping" ? "flex" : "hidden"}`}
        >
          {shopping}
          {amazon.items.length > 0 && <AmazonTile shelf={amazon} />}
        </div>
      </div>

      {open && (
        <MealCardPanel
          mealId={open.mealId}
          mealName={open.name}
          onClose={() => setOpen(null)}
          onCooked={() => {
            const meal = open;
            setOpen(null);
            plan.cook(meal);
          }}
        />
      )}
    </Page>
  );
}
