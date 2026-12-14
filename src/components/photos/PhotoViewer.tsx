"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronLeft, ChevronRight, EyeOff, X } from "lucide-react";
import { dateFormat } from "@/lib/intl";
import type { PhotoInfo } from "@/lib/photos/types";
import { useIdleReset } from "@/hooks/useIdleReset";

// A family photo, enlarged. Opens when the picture on Home is tapped and
// covers the whole screen: the photo shown whole (never cropped) over a
// blurred copy of itself, arrows and a swipe to move through the rest, and a
// strip of the neighbors along the bottom to pick one directly.
//
// It moves the SAME position the frame on Home uses, so closing it leaves the
// frame on the photo that was being looked at.
//
// Portaled to <body>: the frame is a tile, and a tile is its own stacking
// context, so from inside it nothing can cover the bottom bar.

/** Neighbors shown each side of the current photo in the strip. */
const STRIP_EACH_SIDE = 5;
/** Only this many each side on a phone, where the strip is short. */
const STRIP_EACH_SIDE_PHONE = 2;
/** How far a finger must travel sideways to count as a swipe (CSS px). */
const SWIPE_PX = 48;
/** Left open with nobody touching it, the viewer closes itself. */
const VIEWER_IDLE_MS = 3 * 60_000;

function takenLabel(photo: PhotoInfo): string | null {
  return photo.takenAt
    ? dateFormat({ month: "long", year: "numeric" }).format(new Date(photo.takenAt))
    : null;
}

export function PhotoViewer({
  photos,
  index,
  onIndex,
  onRemove,
  onClose,
}: {
  /** Every photo, in the order the frame shows them. Never empty. */
  photos: PhotoInfo[];
  /** Which one is showing (any integer; it wraps). */
  index: number;
  onIndex: (index: number) => void;
  /** Take a photo down for good ("Don't show"). */
  onRemove: (id: string) => void;
  onClose: () => void;
}) {
  const count = photos.length;
  const at = ((index % count) + count) % count;
  const current = photos[at];
  const src = `/api/photos/${current.id}`;
  // "Don't show" takes two taps. Armed per photo, so moving on disarms it.
  const [armedId, setArmedId] = useState<string | null>(null);
  const armed = armedId === current.id;
  const swipeFrom = useRef<{ x: number; y: number } | null>(null);

  useIdleReset(onClose, { timeoutMs: VIEWER_IDLE_MS });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      else if (e.key === "ArrowRight") onIndex(index + 1);
      else if (e.key === "ArrowLeft") onIndex(index - 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [index, onIndex, onClose]);

  // The strip: the current photo in the middle of its neighbors (wrapping
  // round the ends). With only a few photos it is simply all of them, in order.
  const strip: { photo: PhotoInfo; offset: number }[] = [];
  if (count <= STRIP_EACH_SIDE * 2 + 1) {
    photos.forEach((photo, i) => strip.push({ photo, offset: i - at }));
  } else {
    for (let offset = -STRIP_EACH_SIDE; offset <= STRIP_EACH_SIDE; offset++) {
      strip.push({ photo: photos[(((at + offset) % count) + count) % count], offset });
    }
  }

  const taken = takenLabel(current);
  const round =
    "flex size-12 items-center justify-center rounded-full bg-white/15 text-white transition-transform active:scale-90 wide:size-14";

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Family photos"
      className="fixed inset-0 z-50 flex animate-fade flex-col bg-black text-white"
    >
      {/* The same picture, blurred, so a photo that isn't the screen's shape
          sits on its own colors instead of black bars. */}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        key={`bg-${current.id}`}
        src={src}
        alt=""
        className="pointer-events-none absolute inset-0 h-full w-full scale-110 object-cover opacity-45 blur-3xl"
      />

      <div className="relative flex shrink-0 items-center justify-between gap-3 px-4 pt-4 wide:px-6 wide:pt-5">
        <p className="min-w-0 truncate font-display text-lead font-medium">
          {taken ?? "Family photo"}
          <span className="ml-3 text-small font-normal text-white/65">
            {at + 1} of {count}
          </span>
        </p>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={() => {
              if (armed) {
                setArmedId(null);
                onRemove(current.id);
              } else setArmedId(current.id);
            }}
            className={`flex min-h-12 items-center gap-1.5 rounded-full px-4 text-small font-semibold transition-transform active:scale-95 ${
              armed ? "bg-spark text-night" : "bg-white/15 text-white"
            }`}
          >
            <EyeOff className="size-4" strokeWidth={2.5} aria-hidden />
            {armed ? "Remove it?" : "Don't show"}
          </button>
          <button type="button" onClick={onClose} aria-label="Close" className={round}>
            <X className="size-6" strokeWidth={2.5} aria-hidden />
          </button>
        </div>
      </div>

      {/* The photo. A sideways swipe moves on; the arrows do the same. */}
      <div
        className="relative min-h-0 flex-1 touch-pan-y"
        onPointerDown={(e) => {
          swipeFrom.current = { x: e.clientX, y: e.clientY };
        }}
        onPointerUp={(e) => {
          const from = swipeFrom.current;
          swipeFrom.current = null;
          if (!from || count < 2) return;
          const dx = e.clientX - from.x;
          const dy = e.clientY - from.y;
          if (Math.abs(dx) >= SWIPE_PX && Math.abs(dx) > Math.abs(dy) * 1.5) onIndex(index + (dx < 0 ? 1 : -1));
        }}
        onPointerCancel={() => {
          swipeFrom.current = null;
        }}
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          key={current.id}
          src={src}
          alt={taken ? `Family photo, ${taken}` : "Family photo"}
          draggable={false}
          className="absolute inset-0 h-full w-full select-none object-contain p-3 [animation:hearth-fade-in_260ms_ease-out] wide:p-5"
        />
        {count > 1 && (
          <>
            <button
              type="button"
              onClick={() => onIndex(index - 1)}
              aria-label="Previous photo"
              className={`${round} absolute left-3 top-1/2 -translate-y-1/2 wide:left-6`}
            >
              <ChevronLeft className="size-7" strokeWidth={2.5} aria-hidden />
            </button>
            <button
              type="button"
              onClick={() => onIndex(index + 1)}
              aria-label="Next photo"
              className={`${round} absolute right-3 top-1/2 -translate-y-1/2 wide:right-6`}
            >
              <ChevronRight className="size-7" strokeWidth={2.5} aria-hidden />
            </button>
          </>
        )}
      </div>

      {/* The neighbors: tap one to jump to it. */}
      {count > 1 && (
        <ul className="relative flex shrink-0 items-center justify-center gap-2 px-3 pb-4 pt-2 pb-safe wide:gap-3 wide:pb-6">
          {strip.map(({ photo, offset }) => (
            <li
              key={`${photo.id}-${offset}`}
              className={Math.abs(offset) > STRIP_EACH_SIDE_PHONE ? "hidden wide:block" : ""}
            >
              <button
                type="button"
                onClick={() => onIndex(index + offset)}
                aria-label={offset === 0 ? "This photo" : `Photo ${((((at + offset) % count) + count) % count) + 1}`}
                aria-current={offset === 0 ? "true" : undefined}
                className={`block overflow-hidden rounded-xl transition-[opacity,transform] active:scale-95 ${
                  offset === 0 ? "opacity-100 ring-[3px] ring-white" : "opacity-60"
                }`}
              >
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={`/api/photos/${photo.id}`}
                  alt=""
                  loading="lazy"
                  decoding="async"
                  draggable={false}
                  className="size-14 object-cover wide:h-[4.5rem] wide:w-24"
                />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>,
    document.body,
  );
}
