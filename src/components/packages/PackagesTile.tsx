"use client";

import { Check, Package as PackageIcon, PackageOpen, Truck, TriangleAlert } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { EmptyState, SourceGate, Tile } from "@/components/ui/Tile";
import { Pager } from "@/components/ui/Pager";
import { useTimeZone } from "@/components/common/TimeZone";
import type { UpstreamState } from "@/hooks/useUpstream";
import { useClock } from "@/hooks/useNow";
import { zonedFields } from "@/lib/calendar/dates";
import { dateFormat } from "@/lib/intl";
import type { Package, PackageCarrier, PackageStatus, PackagesPayload } from "@/lib/packages/types";

// Packages on the way, on Mitchell's own page (spec D19). The home server reads
// his shipping emails and sends only the carrier, the status and the expected
// day (the store only if it is told to): no item names, because the wall is
// the family's and a package may be a gift. Read-only; a package leaves when
// the home server stops sending it (a day after it is delivered).
//
// Shown only once a push key is set on Hearth (`configured`), so his page
// keeps its old layout until the home server is connected. `data-no-usage` on
// the tile, like Notifications: what a tapped row says never goes in the
// record of use.

const CARRIER: Record<PackageCarrier, string> = {
  ups: "UPS",
  usps: "USPS",
  fedex: "FedEx",
  amazon: "Amazon",
  dhl: "DHL",
  ontrac: "OnTrac",
  lasership: "LaserShip",
  other: "Package",
};

const STATUS: Record<PackageStatus, { word: string; icon: LucideIcon; tint: string }> = {
  out_for_delivery: { word: "Out for delivery", icon: Truck, tint: "bg-spark text-night" },
  delayed: { word: "Running late", icon: TriangleAlert, tint: "bg-bad text-white" },
  shipped: { word: "On the way", icon: PackageIcon, tint: "bg-fill-2 text-fg" },
  ordered: { word: "Ordered", icon: PackageIcon, tint: "bg-fill text-fg-soft" },
  delivered: { word: "Delivered", icon: Check, tint: "bg-good text-white" },
};

/** Most pressing first: out for delivery, late, on the way (soonest first), ordered, delivered. */
const ORDER: Record<PackageStatus, number> = { out_for_delivery: 0, delayed: 1, shipped: 2, ordered: 3, delivered: 4 };

function sortPackages(list: Package[]): Package[] {
  return [...list].sort(
    (a, b) => ORDER[a.status] - ORDER[b.status] || (a.expected ?? "9999").localeCompare(b.expected ?? "9999"),
  );
}

/** YYYY-MM-DD for the household's today and tomorrow. */
function householdDays(now: Date, timeZone: string | undefined): { today: string; tomorrow: string } {
  const f = zonedFields(now, timeZone);
  const t = new Date(Date.UTC(f.y, f.m - 1, f.d));
  const iso = (d: Date) => d.toISOString().slice(0, 10);
  return { today: iso(t), tomorrow: iso(new Date(t.getTime() + 86_400_000)) };
}

/** "Today", "Tomorrow", "Wed", "Dec 16" for one household date. */
function dayWord(day: string, days: { today: string; tomorrow: string }): string {
  if (day === days.today) return "Today";
  if (day === days.tomorrow) return "Tomorrow";
  const date = new Date(`${day}T12:00:00Z`);
  const away = (date.getTime() - Date.parse(`${days.today}T12:00:00Z`)) / 86_400_000;
  if (away > 0 && away < 7) return dateFormat({ weekday: "short", timeZone: "UTC" }).format(date);
  return dateFormat({ month: "short", day: "numeric", timeZone: "UTC" }).format(date);
}

/** When it comes (or came), in a few words. */
function whenLabel(p: Package, now: Date | null, timeZone: string | undefined): string | null {
  if (!now) return null;
  if (p.status === "delivered") {
    if (!p.deliveredAt) return null;
    const hours = Math.round((now.getTime() - Date.parse(p.deliveredAt)) / 3_600_000);
    return hours < 1 ? "just now" : hours < 24 ? `${hours} hr ago` : "yesterday";
  }
  if (!p.expected) return null;
  const days = householdDays(now, timeZone);
  const first = dayWord(p.expected, days);
  if (!p.expectedEnd) return first;
  return `${first}–${dayWord(p.expectedEnd, days)}`;
}

function Row({ pkg, now, timeZone }: { pkg: Package; now: Date | null; timeZone: string | undefined }) {
  const status = STATUS[pkg.status];
  const Icon = status.icon;
  // Out for delivery with no day given is today.
  const when = whenLabel(pkg, now, timeZone) ?? (pkg.status === "out_for_delivery" ? "Today" : null);
  const name = pkg.store ? `${CARRIER[pkg.carrier]} · ${pkg.store}` : CARRIER[pkg.carrier];
  return (
    <li className="page-keep flex items-center gap-3 border-b border-line py-2 last:border-b-0">
      <span className={`flex size-8 shrink-0 items-center justify-center rounded-full ${status.tint}`} aria-hidden>
        <Icon className="size-[1.1rem]" strokeWidth={2.5} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-body font-semibold leading-snug text-fg">{status.word}</span>
        <span className="block truncate text-small text-fg-soft">
          {name}
          {when && (
            <>
              {" · "}
              <span className="font-semibold text-fg">{when}</span>
            </>
          )}
        </span>
      </span>
    </li>
  );
}

export function PackagesTile({
  feed,
  className = "",
}: {
  /** `usePackages`, read once by the page (it decides whether the tile shows). */
  feed: UpstreamState<PackagesPayload>;
  className?: string;
}) {
  const now = useClock();
  const timeZone = useTimeZone();
  const data = feed.data;
  const packages = sortPackages(data?.packages ?? []);
  const coming = packages.filter((p) => p.status !== "delivered").length;

  return (
    <section data-no-usage className={`flex min-h-0 min-w-0 flex-col ${className}`}>
      <Tile
        tone="glass"
        title="Packages"
        icon={coming > 0 ? Truck : PackageOpen}
        className="min-h-0 flex-1"
        bodyClassName="flex flex-col"
        stamp={
          data?.stale ? (
            <span className="text-tiny font-semibold text-fg-soft">may be out of date</span>
          ) : coming > 0 ? (
            <span className="text-tiny font-semibold text-fg-soft">{coming} coming</span>
          ) : undefined
        }
      >
        <SourceGate state={feed} configured={data?.configured ?? false} app="The home server" what="Packages" rows={3} compact>
          {packages.length === 0 ? (
            <EmptyState icon={PackageOpen} title="Nothing on the way." compact>
              {data?.receivedAt ? null : "The home server hasn't checked yet."}
            </EmptyState>
          ) : (
            <Pager label="Package pages">
              <ul>
                {packages.map((p) => (
                  <Row key={p.id} pkg={p} now={now} timeZone={timeZone} />
                ))}
              </ul>
            </Pager>
          )}
        </SourceGate>
      </Tile>
    </section>
  );
}
