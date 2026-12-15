"use client";

import { ON_LIGHT } from "@/components/ui/Avatar";
import { useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { Check } from "lucide-react";
import { Sheet, SheetBody, SheetHeader } from "@/components/ui/Sheet";
import { SWATCHES } from "@/lib/settings/swatches";

// The family colors (spec D12). Settings → People shows each person's color on
// their row (and Family's on a row of its own); tapping it opens the palette,
// and picking a color recolors that person everywhere, on every device.
//
// The choice is saved to Hearth's shared settings file and applied by
// refreshing the server tree. The optimistic selection rolls back only if the
// save truly fails.

export interface ColorEntry {
  slug: string;
  label: string;
  /** The household member this color belongs to (MEMBERS key); absent for Family. */
  member?: string;
  activeSwatchId: string | null;
}

const hexFor = (swatchId: string | null): string =>
  SWATCHES.find((s) => s.id === swatchId)?.hex ?? "var(--color-neutral)";

export interface ColorPicker {
  /** The color a slug shows now (the optimistic choice while it saves). */
  hexOf: (slug: string) => string;
  /** Open the palette for one slug. */
  edit: (slug: string) => void;
  /** The palette sheet and any save error: render once, anywhere in the card. */
  element: ReactNode;
}

/**
 * The family colors' state and their palette sheet. The People card draws the
 * buttons (one per row) and renders `element` once.
 */
export function useColorPicker(entries: ColorEntry[]): ColorPicker {
  const router = useRouter();
  const [selection, setSelection] = useState<Record<string, string | null>>(() =>
    Object.fromEntries(entries.map((e) => [e.slug, e.activeSwatchId])),
  );
  const [error, setError] = useState<string | null>(null);
  const [editingSlug, setEditingSlug] = useState<string | null>(null);
  const editing = editingSlug ? entries.find((e) => e.slug === editingSlug) ?? null : null;

  async function choose(slug: string, swatchId: string) {
    setEditingSlug(null);
    if (selection[slug] === swatchId) return;
    const prev = selection[slug];
    setSelection((s) => ({ ...s, [slug]: swatchId })); // optimistic
    setError(null);
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ slug, swatchId }),
      });
      if (!res.ok) throw new Error(String(res.status));
      // Re-run the server tree so the :root color overrides update everywhere.
      router.refresh();
    } catch {
      setSelection((s) => ({ ...s, [slug]: prev })); // roll back
      setError("Couldn't save that color. Try again.");
    }
  }

  const element = (
    <>
      {error && (
        <p role="alert" className="text-small text-bad">
          {error}
        </p>
      )}
      {editing && (
        <Sheet label={`${editing.label}'s color`} onClose={() => setEditingSlug(null)} size="sm">
          <SheetHeader title={`${editing.label}'s color`} onClose={() => setEditingSlug(null)} />
          <SheetBody>
            <div className="grid grid-cols-4 justify-items-center gap-4" role="group" aria-label="Colors">
              {SWATCHES.map((sw) => {
                const on = selection[editing.slug] === sw.id;
                return (
                  <button
                    key={sw.id}
                    type="button"
                    aria-label={sw.name}
                    aria-pressed={on}
                    onClick={() => void choose(editing.slug, sw.id)}
                    className={`flex size-14 items-center justify-center rounded-full transition-transform active:scale-95 ${
                      on ? "ring-[3px] ring-accent ring-offset-2 ring-offset-paper" : ""
                    }`}
                    style={{ backgroundColor: sw.hex, color: sw.text === "dark" ? ON_LIGHT : "#ffffff" }}
                  >
                    {on && <Check className="size-7" strokeWidth={3} aria-hidden />}
                  </button>
                );
              })}
            </div>
          </SheetBody>
        </Sheet>
      )}
    </>
  );

  return { hexOf: (slug) => hexFor(selection[slug] ?? null), edit: setEditingSlug, element };
}
