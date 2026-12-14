"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useIdleReset } from "@/hooks/useIdleReset";

// Pages instead of scrolling, on a wide screen. The family asked for no
// scrolling anywhere on the wall (2026-12-13): what doesn't fit is turned to
// with a swipe left or right, like a book's pages, or with the dots and arrows
// under it.
//
// How: the content is laid out normally first. If it runs past the bottom of
// the space it has, its height is fixed at that space and it is laid out in CSS
// columns (`column-fill: auto`), so the overflow continues in further columns
// to the right, one page (or `columns` columns) wide each. A page turn slides
// the columns across. Rows (`li`, or anything with `.page-keep`) are never
// split between pages (`break-inside: avoid` in globals.css), nor, with
// `keepWhole`, any direct child.
//
// On a phone it does nothing: the content flows and the page scrolls, as
// phones do. A swipe that turns a page never also taps what it started on.
//
// Left on a later page, it turns back to the first by itself, like every other
// view's idle reset: the wall rests on Today, and a tile someone swiped to its
// second page would otherwise show that page to everyone after them.

/** A swipe turns the page when it moves this far sideways (px) and more sideways than up or down. */
const SWIPE_PX = 40;
const WIDE_QUERY = "(min-width: 900px)";
/**
 * A drag that starts on one of these is theirs, never a page turn: a slider's
 * thumb, text being selected in a field, and anything a view marks
 * `data-no-swipe`. (The room's volume slider turned Settings' page, 2026-12-13.)
 */
const NO_SWIPE = "input, textarea, select, [data-no-swipe]";

export function Pager({
  children,
  className = "",
  columns = 1,
  gapRem = 1.5,
  label = "Pages",
  keepWhole = false,
}: {
  children: ReactNode;
  /** Classes for the content box (lists put their gap/padding here). */
  className?: string;
  /** Columns on one page (Settings uses two). */
  columns?: number;
  /** Space between columns and between pages, in rem. */
  gapRem?: number;
  /** What the page controls are for, for a screen reader. */
  label?: string;
  /** Never split a direct child between pages (Settings' cards) unless it is taller than a page. Rows (`li`, `.page-keep`) never split anyway. */
  keepWhole?: boolean;
}) {
  const outer = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLDivElement>(null);
  /** The content's fixed height once it needs pages; null while it fits (or on a phone). */
  const [height, setHeight] = useState<number | null>(null);
  const [pages, setPages] = useState(1);
  const [page, setPage] = useState(0);
  const swipe = useRef<{ x: number; y: number; id: number } | null>(null);
  const swallowClick = useRef(false);

  /**
   * Look again: does it fit, and if not, how many pages is it? The height is
   * fixed once, when the content first runs past its space, and let go only
   * when the window changes size (then it is measured afresh): following the
   * space while paged would chase itself inside a sheet, whose height is the
   * content's own.
   */
  const measure = useCallback(() => {
    const o = outer.current;
    const i = inner.current;
    if (!o || !i) return;
    if (!window.matchMedia(WIDE_QUERY).matches) {
      setHeight(null);
      setPages(1);
      setPage(0);
      return;
    }
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
    const gap = gapRem * rem;
    setHeight((h) => {
      if (h !== null) return h;
      // Several columns to a page always lay out in pages; one column only once it overflows.
      if (columns === 1 && i.scrollHeight <= o.clientHeight + 1) return null;
      // Room for the page controls (2.75rem) under the content.
      return Math.max(1, Math.floor(o.clientHeight - 2.75 * rem));
    });
    // A child kept whole that is taller than a page can't be kept whole: it
    // would run off the bottom and be cut off (and cover the page dots). Let
    // that one carry on onto the next page instead (`data-tall`, globals.css).
    // Its height is the sum of its pieces, so it reads the same split or not.
    if (keepWhole && i.classList.contains("pager-on")) {
      const room = i.clientHeight;
      for (const child of Array.from(i.children)) {
        const total = Array.from(child.getClientRects()).reduce((sum, r) => sum + r.height, 0);
        child.toggleAttribute("data-tall", total > room + 1);
      }
      // Reading scrollWidth below lays the split out first, so the count is right.
    }
    // (scrollWidth + gap) / (width + gap) is columns-in-all over columns-a-page.
    // Rounded UP, less half a column so the whole-pixel widths can't tip it:
    // with two columns a page, three columns is 1.5, and `Math.round` made
    // that one page whenever the pixels fell just short (the last page lost).
    const n = Math.max(1, Math.ceil((i.scrollWidth + gap) / (o.clientWidth + gap) - 1 / (2 * columns)));
    setPages(n);
    setPage((p) => Math.min(p, n - 1));
  }, [gapRem, columns, keepWhole]);

  // Measure after every render's layout, and whenever the content changes or the window resizes.
  useLayoutEffect(() => {
    const id = requestAnimationFrame(measure);
    return () => cancelAnimationFrame(id);
  });
  useEffect(() => {
    const i = inner.current;
    if (!i) return;
    const changed = new MutationObserver(() => requestAnimationFrame(measure));
    changed.observe(i, { childList: true, subtree: true, characterData: true });
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onResize = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        setHeight(null);
        requestAnimationFrame(measure);
      }, 150);
    };
    window.addEventListener("resize", onResize);
    return () => {
      changed.disconnect();
      window.removeEventListener("resize", onResize);
      if (timer) clearTimeout(timer);
    };
  }, [measure]);

  const paged = height !== null;
  const turn = (to: number) => setPage(Math.max(0, Math.min(pages - 1, to)));

  // Back to the first page once the screen has been left alone (it waits for
  // an idle hold, so a recipe being cooked from stays on its page).
  useIdleReset(() => setPage(0), { enabled: page > 0 });

  return (
    // The swipe is caught on the whole area, not just the content box: the
    // content box is one page wide and slides left as the pages turn, so from
    // page 2 on its own box is off screen and only the cards stick out of it.
    // A swipe that started on the background between or under them used to go
    // nowhere (Mitchell, via Penelope, 2026-12-13).
    <div
      ref={outer}
      className="relative flex min-h-0 flex-1 flex-col wide:h-full wide:overflow-hidden wide:touch-pan-y"
      onPointerDown={(e) => {
        // A swipe whose click never reached here must not eat the next tap.
        swallowClick.current = false;
        if (!paged || pages < 2) return;
        // Not this pager's to turn: something portaled out of it (a sheet, the
        // wall keyboard), whose events only reach here through React, or a
        // drag that belongs to the control it started on.
        const target = e.target;
        if (!(target instanceof Element) || !e.currentTarget.contains(target)) return;
        if (target.closest(NO_SWIPE)) return;
        swipe.current = { x: e.clientX, y: e.clientY, id: e.pointerId };
      }}
      onPointerUp={(e) => {
        const start = swipe.current;
        swipe.current = null;
        if (!start || start.id !== e.pointerId) return;
        const dx = e.clientX - start.x;
        const dy = e.clientY - start.y;
        if (Math.abs(dx) < SWIPE_PX || Math.abs(dx) < Math.abs(dy) * 1.5) return;
        swallowClick.current = true;
        turn(page + (dx < 0 ? 1 : -1));
      }}
      onPointerCancel={() => {
        swipe.current = null;
      }}
      onClickCapture={(e) => {
        if (!swallowClick.current) return;
        swallowClick.current = false;
        e.preventDefault();
        e.stopPropagation();
      }}
      // A keyboard's Tab can land on a field of a later page. The browser then
      // scrolls this (clipped, never meant to scroll) box sideways to show it,
      // and the pages and the dots stop agreeing. Turn to that page instead,
      // and put the box back.
      onFocusCapture={(e) => {
        const i = inner.current;
        if (!paged || pages < 2 || !i || !(e.target instanceof Element) || !i.contains(e.target)) return;
        const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
        const pageWidth = e.currentTarget.clientWidth + gapRem * rem;
        // Both boxes slide together, so the distance between them holds mid-turn.
        const along = e.target.getBoundingClientRect().left - i.getBoundingClientRect().left;
        const at = Math.floor((along + 1) / pageWidth);
        if (at !== page) turn(at);
      }}
      onScroll={(e) => {
        if (paged && e.target === e.currentTarget && e.currentTarget.scrollLeft !== 0) e.currentTarget.scrollLeft = 0;
      }}
    >
      <div
        ref={inner}
        className={`pager-content ${paged ? "pager-on" : ""} ${keepWhole ? "pager-keep" : ""} ${className}`}
        style={
          paged
            ? {
                height,
                columnCount: columns,
                columnGap: `${gapRem}rem`,
                transform: `translateX(calc(${-page} * (100% + ${gapRem}rem)))`,
              }
            : undefined
        }
      >
        {children}
      </div>
      {paged && pages > 1 && (
        <nav aria-label={label} className="pager-footer flex shrink-0 items-center justify-center gap-1 pt-1.5">
          <button
            type="button"
            aria-label="Previous page"
            disabled={page === 0}
            onClick={() => turn(page - 1)}
            className="flex size-9 items-center justify-center rounded-full text-fg-soft active:bg-fill-2 disabled:opacity-30"
          >
            <ChevronLeft className="size-5" strokeWidth={2.5} aria-hidden />
          </button>
          {Array.from({ length: pages }, (_, n) => (
            <button
              key={n}
              type="button"
              aria-label={`Page ${n + 1} of ${pages}`}
              aria-current={n === page ? "page" : undefined}
              onClick={() => turn(n)}
              className="flex size-7 items-center justify-center"
            >
              <span className={`block rounded-full transition-all ${n === page ? "h-2.5 w-6 bg-fg" : "size-2.5 bg-fg-faint"}`} />
            </button>
          ))}
          <button
            type="button"
            aria-label="Next page"
            disabled={page === pages - 1}
            onClick={() => turn(page + 1)}
            className="flex size-9 items-center justify-center rounded-full text-fg-soft active:bg-fill-2 disabled:opacity-30"
          >
            <ChevronRight className="size-5" strokeWidth={2.5} aria-hidden />
          </button>
        </nav>
      )}
    </div>
  );
}
