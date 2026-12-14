"use client";

import { Briefcase, ExternalLink, Hand } from "lucide-react";
import { useTimeZone } from "@/components/common/TimeZone";
import { EmptyState, SourceGate, Tile } from "@/components/ui/Tile";
import { useOffice } from "@/hooks/useHub";
import { dateFormat } from "@/lib/intl";
import { useDeviceClass } from "@/lib/prefs";
import type { OfficeGlance, OfficePerson, OfficePresence } from "@/lib/office/types";
import { Pager } from "@/components/ui/Pager";

// The Office, on Mitchell's own page: who on his staff (Mission Control's AI
// roles) is working right now, and how many things are waiting on him.
//
// It is a glance, not a console. Mission Control sends only first names, job
// titles, presence and two counts (see lib/office/types), so nothing here can
// put a client's name or a draft on the living-room wall. Acting on any of it
// happens in Mission Control: on his own phone or laptop the tile links there;
// the wall, which can't reach it, shows no link.

const PRESENCE: Record<OfficePresence, { label: string; dot: string }> = {
  working: { label: "working", dot: "bg-good" },
  away: { label: "away", dot: "bg-spark" },
  unavailable: { label: "out", dot: "bg-fg-faint" },
};

/** "Dana", "Dana and Gus", "Dana, Gus and Rosa", "Dana, Gus and 2 more". */
function joinNames(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  if (names.length === 3) return `${names[0]}, ${names[1]} and ${names[2]}`;
  return `${names[0]}, ${names[1]} and ${names.length - 2} more`;
}

/** "7:00 AM", or "Monday at 7:00 AM" when that isn't today. */
function backLabel(iso: string, timeZone?: string): string {
  const at = new Date(iso);
  const time = dateFormat({ hour: "numeric", minute: "2-digit", timeZone }).format(at);
  const day = (d: Date) => dateFormat({ year: "numeric", month: "2-digit", day: "2-digit", timeZone }, "en-CA").format(d);
  if (day(at) === day(new Date())) return time;
  return `${dateFormat({ weekday: "long", timeZone }).format(at)} at ${time}`;
}

/** The one sentence that says what the Office is doing. */
function headline(glance: OfficeGlance, timeZone?: string): { title: string; detail: string | null } {
  if (glance.paused) return { title: "Everyone is paused", detail: "Nothing starts until you un-pause the Office." };
  if (glance.held) return { title: "Work is on hold", detail: "The staff can't start anything right now." };
  const working = glance.staff.filter((p) => p.presence === "working").map((p) => p.name);
  if (working.length > 0) {
    return { title: `${joinNames(working)} ${working.length === 1 ? "is" : "are"} working`, detail: null };
  }
  if (!glance.openNow) {
    return { title: "The staff is out", detail: glance.backAt ? `Back ${backLabel(glance.backAt, timeZone)}.` : null };
  }
  return { title: "All quiet right now", detail: null };
}

function Person({ person }: { person: OfficePerson }) {
  const presence = PRESENCE[person.presence];
  return (
    <li
      className={`flex w-[3.4rem] flex-col items-center gap-1 ${person.presence === "unavailable" ? "opacity-55" : ""}`}
      title={`${person.name}, ${person.title}: ${presence.label}`}
    >
      <span className="relative flex size-11 items-center justify-center rounded-full bg-fill-2 font-display text-lead font-semibold leading-none text-fg">
        {person.name.slice(0, 1).toUpperCase()}
        <span
          className={`absolute -bottom-0.5 -right-0.5 size-3.5 rounded-full shadow-[0_0_0_2px_rgba(255,255,255,0.9)] ${presence.dot}`}
          aria-hidden
        />
      </span>
      <span className="w-full truncate text-center text-tiny font-semibold text-fg-soft">{person.name}</span>
      <span className="sr-only">
        {person.title}, {presence.label}
      </span>
    </li>
  );
}

export function OfficeTile({ className = "" }: { className?: string }) {
  const timeZone = useTimeZone();
  const device = useDeviceClass();
  const office = useOffice(true);
  const data = office.data;
  const glance = data?.glance ?? null;
  const needs = glance ? glance.questions + glance.approvals : 0;
  // The lead first, then whoever is working, then the rest as sent.
  const rank = (p: OfficePerson) => (p.lead ? 0 : p.presence === "working" ? 1 : p.presence === "away" ? 2 : 3);
  const staff = glance ? [...glance.staff].sort((a, b) => rank(a) - rank(b)) : [];
  const said = glance ? headline(glance, timeZone) : null;
  // Mission Control lives on the tailnet: his own devices reach it, the wall doesn't.
  const link = device !== "wall" ? (data?.openUrl ?? null) : null;

  return (
    <Tile
      tone="leaf"
      title="The Office"
      icon={Briefcase}
      watermark={Briefcase}
      className={className}
      bodyClassName="flex flex-col"
      stamp={
        data?.stale && data.receivedAt ? (
          <span className="text-tiny font-semibold text-fg-soft">
            as of {dateFormat({ hour: "numeric", minute: "2-digit", timeZone }).format(new Date(data.receivedAt))}
          </span>
        ) : undefined
      }
    >
      {/* The Pager's content box is block layout: what sizes to its words is
          `w-fit` (a flex child's `self-start` does nothing there, and the pill
          ran the tile's whole width). */}
      <Pager label="Office pages" className="space-y-4">
        <SourceGate
          state={office}
          configured={data?.configured ?? false}
          app="Mission Control"
          what="Your staff at a glance"
          rows={2}
          compact
        >
          {!glance || !said ? (
            <EmptyState icon={Briefcase} title="Waiting to hear from the Office" compact>
              Mission Control sends word about once a minute.
            </EmptyState>
          ) : (
            <>
              <div>
                <h3 className="text-balance font-display text-big font-medium leading-tight text-fg">{said.title}</h3>
                {said.detail && <p className="mt-1 text-small text-fg-soft">{said.detail}</p>}
              </div>
  
              <p
                className={`flex w-fit items-center gap-2.5 rounded-full px-4 py-2 text-small font-semibold ${
                  needs > 0 ? "bg-spark text-night" : "bg-fill text-fg-soft"
                }`}
              >
                <Hand className="size-4 shrink-0" strokeWidth={2.5} aria-hidden />
                {needs === 0 ? (
                  "Nothing needs you"
                ) : (
                  <>
                    {needs} {needs === 1 ? "thing needs" : "things need"} you
                    <span className="font-normal opacity-80">
                      {[
                        glance.questions > 0 ? `${glance.questions} to answer` : null,
                        glance.approvals > 0 ? `${glance.approvals} to approve` : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </>
                )}
              </p>
  
              {staff.length > 0 && (
                <ul className="flex flex-wrap gap-x-1.5 gap-y-3" aria-label="The staff">
                  {staff.map((p) => (
                    <Person key={p.id} person={p} />
                  ))}
                </ul>
              )}
  
              {link && (
                <a
                  href={link}
                  target="_blank"
                  rel="noreferrer"
                  className="flex w-fit items-center gap-1.5 text-small font-semibold text-fg underline decoration-line-strong underline-offset-4"
                >
                  Open the Office
                  <ExternalLink className="size-4" strokeWidth={2.5} aria-hidden />
                </a>
              )}
            </>
          )}
        </SourceGate>
      </Pager>
    </Tile>
  );
}
