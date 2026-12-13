"use client";

import { useState } from "react";
import { ArrowBigUp, ChevronDown, Delete } from "lucide-react";

// A themed, in-app on-screen keyboard (Phase 2 #7).
//
// On the shared wall a field never focuses a native input, so the OS keyboard
// never appears over half the display. Text fields render as tappable displays
// that open THIS keyboard instead; it drives the value through the callbacks
// below. Phones and laptops use their own keyboards (see useTouchWall).
//
// It owns only its transient shift/layer state; the field's value lives in the
// parent (insert/backspace/done are the whole contract).

type Layer = "letters" | "symbols";

const LETTER_ROWS = [
  ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p"],
  ["a", "s", "d", "f", "g", "h", "j", "k", "l"],
  ["z", "x", "c", "v", "b", "n", "m"],
];

const SYMBOL_ROWS = [
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"],
  ["-", "/", ":", ";", "(", ")", "$", "&", "@"],
  [".", ",", "?", "!", "'", "\""],
];

function Key({
  label,
  onClick,
  className = "",
  ariaLabel,
  grow = 1,
  onRelease = false,
}: {
  label: React.ReactNode;
  onClick: () => void;
  className?: string;
  ariaLabel?: string;
  grow?: number;
  /** Act when the finger lifts (a click) instead of when it lands. */
  onRelease?: boolean;
}) {
  // A key acts the moment the finger lands, the way a real keyboard does. A
  // click needs the finger to lift on the same key without having moved, and
  // on the wall's panel a quick or slightly sliding tap often didn't: the
  // letter was simply lost. The click handler stays for a key pressed from a
  // physical keyboard or a switch (detail 0), and for Done, which closes the
  // keyboard and must not leave the lifting finger over whatever is beneath.
  return (
    <button
      type="button"
      onPointerDown={
        onRelease
          ? undefined
          : (e) => {
              if (e.pointerType === "mouse" && e.button !== 0) return;
              e.preventDefault();
              onClick();
            }
      }
      onClick={(e) => {
        if (onRelease || e.detail === 0) onClick();
      }}
      aria-label={ariaLabel}
      style={{ flexGrow: grow, flexBasis: 0 }}
      className={`flex h-14 min-w-0 items-center justify-center rounded-xl text-lead font-medium transition-colors active:scale-95 ${className}`}
    >
      {label}
    </button>
  );
}

export function OnScreenKeyboard({
  onInsert,
  onBackspace,
  onDone,
  doneLabel = "Done",
}: {
  onInsert: (text: string) => void;
  onBackspace: () => void;
  onDone: () => void;
  doneLabel?: string;
}) {
  const [shift, setShift] = useState(true); // start capitalized, like a title
  const [layer, setLayer] = useState<Layer>("letters");

  const rows = layer === "letters" ? LETTER_ROWS : SYMBOL_ROWS;

  const press = (k: string) => {
    onInsert(shift && layer === "letters" ? k.toUpperCase() : k);
    if (shift && layer === "letters") setShift(false); // one-shot shift
  };

  const base = "bg-fill text-fg shadow-[0_1px_0_var(--color-line-strong)]";
  const accent = "bg-fill-2 text-fg-soft";

  return (
    // data-no-usage: keys are never recorded (src/lib/usage), so nothing typed is.
    <div data-no-usage className="paper flex flex-col gap-2 px-4 pb-5 pt-3">
      {rows.map((row, i) => (
        <div key={i} className="flex justify-center gap-1.5">
          {/* Shift sits at the left of the last letter row. */}
          {layer === "letters" && i === rows.length - 1 && (
            <Key
              ariaLabel="Shift"
              grow={1.5}
              onClick={() => setShift((s) => !s)}
              className={shift ? "bg-accent text-on-accent" : accent}
              label={<ArrowBigUp className="size-7" strokeWidth={2} aria-hidden />}
            />
          )}
          {row.map((k) => (
            <Key
              key={k}
              label={shift && layer === "letters" ? k.toUpperCase() : k}
              onClick={() => press(k)}
              className={base}
            />
          ))}
          {/* Backspace sits at the right of the last row. */}
          {i === rows.length - 1 && (
            <Key
              ariaLabel="Backspace"
              grow={1.5}
              onClick={onBackspace}
              className={accent}
              label={<Delete className="size-7" strokeWidth={2} aria-hidden />}
            />
          )}
        </div>
      ))}

      {/* Bottom row: layer toggle · space · done. */}
      <div className="flex justify-center gap-1.5">
        <Key
          ariaLabel="Toggle symbols"
          grow={1.5}
          onClick={() => setLayer((l) => (l === "letters" ? "symbols" : "letters"))}
          className={accent}
          label={<span className="text-small font-semibold">{layer === "letters" ? "123" : "ABC"}</span>}
        />
        <Key
          ariaLabel="Space"
          grow={5}
          onClick={() => onInsert(" ")}
          className={base}
          label={<span className="text-small text-fg-faint">space</span>}
        />
        <Key
          ariaLabel={doneLabel}
          grow={2}
          onClick={onDone}
          onRelease
          className="bg-accent text-on-accent"
          label={
            <span className="flex items-center gap-1.5 text-small font-semibold">
              <ChevronDown className="size-6" strokeWidth={2.25} aria-hidden />
              {doneLabel}
            </span>
          }
        />
      </div>
    </div>
  );
}
