"use client";

import type { ButtonHTMLAttributes, ReactNode } from "react";

// The app's buttons. They are drawn from the contextual tokens, so the same
// button is a white pill on a colored tile and a vivid blue one on paper.
// Every size clears a 44px touch target on a phone and scales up on the wall.

type Variant = "primary" | "secondary" | "ghost" | "danger";
type Size = "sm" | "md" | "lg";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-accent text-on-accent shadow-[0_0.4rem_1rem_-0.5rem_rgba(6,10,40,0.6)] active:opacity-85",
  secondary: "bg-fill text-fg active:bg-fill-2",
  ghost: "text-fg-soft active:bg-fill-2 hover:bg-fill",
  danger: "bg-bad-soft text-bad active:opacity-85",
};

const SIZES: Record<Size, string> = {
  sm: "min-h-9 px-3.5 text-small gap-1.5",
  md: "min-h-11 px-5 text-small gap-2",
  lg: "min-h-14 px-7 text-body gap-2.5",
};

export function Button({
  variant = "secondary",
  size = "md",
  className = "",
  children,
  ...rest
}: {
  variant?: Variant;
  size?: Size;
  children: ReactNode;
} & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      {...rest}
      className={`inline-flex shrink-0 items-center justify-center rounded-full font-semibold leading-none transition-[opacity,background-color,transform] active:scale-[0.97] disabled:pointer-events-none disabled:opacity-40 ${VARIANTS[variant]} ${SIZES[size]} ${className}`}
    >
      {children}
    </button>
  );
}

/** A round, icon-only button. `label` is what a screen reader hears. */
export function IconButton({
  label,
  variant = "ghost",
  className = "",
  children,
  ...rest
}: {
  label: string;
  variant?: Variant;
  children: ReactNode;
} & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      aria-label={label}
      {...rest}
      className={`inline-flex size-11 shrink-0 items-center justify-center rounded-full transition-[opacity,background-color,transform] active:scale-90 disabled:pointer-events-none disabled:opacity-40 ${VARIANTS[variant]} ${className}`}
    >
      {children}
    </button>
  );
}

/** A segmented choice: one of a few options, the current one filled. */
export function Segmented<T extends string>({
  options,
  value,
  onChange,
  label,
  className = "",
}: {
  options: { value: T; label: ReactNode }[];
  value: T;
  onChange: (value: T) => void;
  /** What the group chooses, for a screen reader. */
  label: string;
  className?: string;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className={`inline-flex shrink-0 items-center rounded-full bg-fill p-1 ${className}`}
    >
      {options.map((o) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(o.value)}
            className={`min-h-9 flex-1 whitespace-nowrap rounded-full px-4 text-small font-semibold leading-none transition-colors ${
              active ? "bg-accent text-on-accent" : "text-fg-soft"
            }`}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

/** A wrapping row of choice pills (repeat frequency, reminder, rooms). */
export function ChoicePills<T extends string>({
  options,
  value,
  onChange,
  label,
}: {
  options: { value: T; label: ReactNode }[];
  value: T;
  onChange: (value: T) => void;
  label: string;
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {options.map((o) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(o.value)}
            className={`min-h-10 rounded-full px-4 text-small font-semibold leading-none transition-colors active:scale-95 ${
              active ? "bg-accent text-on-accent" : "bg-fill text-fg-soft"
            }`}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

/**
 * An on/off switch, the same everywhere: a fixed blue track and a white knob
 * when on, a quiet track when off. It deliberately does NOT use `accent`,
 * which is white on a tile and blue on paper, so the Lights page's switches
 * (white with a dark knob) and Settings' (blue) looked like two controls
 * (handoff 2026-12-14). The blue is paper's accent, written as a literal so
 * it is the same on a tile, on paper and in the evening theme.
 */
export function Toggle({
  on,
  onChange,
  label,
  disabled = false,
}: {
  on: boolean;
  onChange: (on: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={`flex h-8 w-14 shrink-0 items-center rounded-full p-1 transition-colors disabled:opacity-40 ${
        on ? "bg-[#3f5bff] shadow-[inset_0_0_0_1px_rgba(255,255,255,0.28)]" : "bg-line-strong"
      }`}
    >
      <span
        className={`size-6 rounded-full bg-white shadow-[0_0.1rem_0.3rem_rgba(6,10,40,0.35)] transition-transform ${
          on ? "translate-x-6" : "translate-x-0"
        }`}
      />
    </button>
  );
}
