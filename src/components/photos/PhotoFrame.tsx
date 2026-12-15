"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Maximize2 } from "lucide-react";
import { dateFormat } from "@/lib/intl";
import type { PhotoInfo } from "@/lib/photos/types";
import { PhotoViewer } from "./PhotoViewer";

// The family photo on Home: one picture at a time, changing slowly, with
// whatever is passed as children (the clock) laid over the top of it.
//
// A photo that roughly matches the frame's shape fills it. One that doesn't (a
// wide shot in a tall frame) is shown whole at the bottom of the frame, over a
// blurred copy of itself, so nobody's face is cropped off and the clock sits
// mostly on the blur above it.
//
// Tapping the picture enlarges it (PhotoViewer): the photo whole and full
// screen, with the rest of the photos to move through, and "Don't show" to take
// one down. The slideshow waits while the viewer is open and carries on from
// whichever photo it was left on.

const ADVANCE_MS = 45_000;
/** How far a photo's shape may be from the frame's and still fill it. */
const FILL_TOLERANCE = 1.4;

/** A small stable hash, for a shuffle that is the same all day. */
function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function Picture({ id, fresh }: { id: string; fresh: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  // null until the picture has loaded and its shape is known.
  const [fill, setFill] = useState<boolean | null>(null);
  const src = `/api/photos/${id}`;
  return (
    <div
      ref={ref}
      className={`absolute inset-0 overflow-hidden bg-night ${fresh ? "[animation:hearth-fade-in_1400ms_ease-out]" : ""}`}
    >
      {fill === false && (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={src} alt="" className="absolute inset-0 h-full w-full scale-125 object-cover blur-2xl brightness-75" />
      )}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={src}
        alt=""
        onLoad={(e) => {
          const frame = ref.current;
          const img = e.currentTarget;
          if (!frame || !img.naturalWidth || !frame.clientHeight) return setFill(true);
          const photo = img.naturalWidth / img.naturalHeight;
          const box = frame.clientWidth / frame.clientHeight;
          setFill(Math.max(photo / box, box / photo) <= FILL_TOLERANCE);
        }}
        className={`absolute inset-0 h-full w-full transition-opacity duration-500 ${
          fill === null ? "opacity-0" : "opacity-100"
        } ${fill === false ? "object-contain object-bottom" : "object-cover"}`}
      />
    </div>
  );
}

export function PhotoFrame({
  photos,
  daySeed,
  onRemove,
  children,
  className = "",
}: {
  photos: PhotoInfo[];
  /** Changes once a day (e.g. the date), so the order does too. */
  daySeed: string;
  /** Take a photo down for good. */
  onRemove: (id: string) => void;
  /** Laid over the top of the picture (the clock). */
  children?: ReactNode;
  className?: string;
}) {
  const order = useMemo(
    () => [...photos].sort((a, b) => hash(a.id + daySeed) - hash(b.id + daySeed)),
    [photos, daySeed],
  );
  // Where the slideshow is, and the photo it just left (kept underneath while
  // the new one fades in). `step` is wrapped into the list when it is written
  // (2026-12-13): left to grow, it stood for a different photo as soon as the
  // list changed length, so after "Don't show" (or a photo added) the frame
  // jumped somewhere else in the order instead of on to the next one. Reads
  // still wrap, for the render between a shorter list and the next write.
  const [shown, setShown] = useState<{ step: number; from: string | null }>({ step: 0, from: null });
  const [viewing, setViewing] = useState(false);
  const count = order.length;
  const wrap = (step: number) => (count > 0 ? ((step % count) + count) % count : 0);
  const idAt = (step: number) => (count > 0 ? order[wrap(step)].id : null);

  /** Show the photo at `step`, remembering the one being left. */
  const go = (step: number) => setShown((s) => ({ step: wrap(step), from: idAt(s.step) }));

  useEffect(() => {
    if (count < 2 || viewing) return;
    const t = setInterval(
      () =>
        setShown((s) => {
          const at = ((s.step % count) + count) % count;
          return { step: (at + 1) % count, from: order[at].id };
        }),
      ADVANCE_MS,
    );
    return () => clearInterval(t);
  }, [count, viewing, order]);

  if (count === 0) return null;
  const current = order[wrap(shown.step)];
  const taken = current.takenAt
    ? dateFormat({ month: "long", year: "numeric" }).format(new Date(current.takenAt))
    : null;

  return (
    <section className={`on-color tile relative ${className}`} aria-label="Family photo">
      <button
        type="button"
        onClick={() => setViewing(true)}
        aria-label="Enlarge this photo"
        className="absolute inset-0 block"
      >
        {shown.from && shown.from !== current.id && (
          <Picture key={`prev-${shown.from}`} id={shown.from} fresh={false} />
        )}
        <Picture key={current.id} id={current.id} fresh={shown.from !== null} />
        {/* Shade under the clock and under the caption. */}
        <span className="absolute inset-x-0 top-0 h-[55%] bg-gradient-to-b from-black/60 via-black/25 to-transparent" aria-hidden />
        <span className="absolute inset-x-0 bottom-0 h-[22%] bg-gradient-to-t from-black/55 to-transparent" aria-hidden />
      </button>

      {/* The clock is read across the room over any photo (faces, sky, snow):
          a dark wash from the top keeps it legible. Literal colors, not
          Tailwind's gradient variables (the wall's WebView has dropped those). */}
      {children && (
        <span
          className="pointer-events-none absolute inset-x-0 top-0 h-[62%]"
          style={{ backgroundImage: "linear-gradient(180deg, rgba(8,10,30,0.62) 0%, rgba(8,10,30,0.38) 55%, rgba(8,10,30,0) 100%)" }}
          aria-hidden
        />
      )}
      {children && <div className="pointer-events-none relative p-4 wide:p-6">{children}</div>}

      <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-end justify-between gap-3 p-4 wide:p-5">
        <p className="text-small font-semibold text-white/85">{taken}</p>
        {/* A quiet cue that the picture opens. */}
        <Maximize2 className="size-5 text-white/70" strokeWidth={2.25} aria-hidden />
      </div>

      {viewing && (
        <PhotoViewer
          photos={order}
          index={shown.step}
          onIndex={go}
          onRemove={onRemove}
          onClose={() => setViewing(false)}
        />
      )}
    </section>
  );
}
