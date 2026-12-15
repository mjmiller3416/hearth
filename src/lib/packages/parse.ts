import { PACKAGE_CARRIERS, PACKAGE_LIMITS, PACKAGE_STATUSES, type Package, type PackageCarrier, type PackageStatus } from "./types";

// Reading the home server's packages summary. Like the Office feeds, only the
// fields Hearth knows are kept, as plain short values; anything else in the
// body is dropped, so a new field never reaches a screen without a change here
// (and a spec amendment, D19).

/** The version of the summary this reads. */
export const PACKAGES_SCHEMA = 1;

const ID = /^[A-Za-z0-9_-]{1,64}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

function day(value: unknown): string | null {
  if (typeof value !== "string" || !DAY.test(value)) return null;
  return Number.isFinite(Date.parse(`${value}T12:00:00Z`)) ? value : null;
}

function iso(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
}

function store(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const clean = value.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim();
  if (!clean) return null;
  return clean.length > PACKAGE_LIMITS.store ? `${clean.slice(0, PACKAGE_LIMITS.store - 1).trimEnd()}…` : clean;
}

export interface ParsedPackages {
  generatedAt: string;
  packages: Package[];
}

/**
 * The summary the home server sent, or null when it isn't one (wrong schema,
 * no time, no list). Entries without an id, a known carrier or a known status
 * are skipped; at most PACKAGE_LIMITS.count are kept, in the order sent.
 * snake_case (as the home server sends it) and camelCase are both read.
 */
export function parsePackages(input: unknown): ParsedPackages | null {
  if (!input || typeof input !== "object") return null;
  const raw = input as Record<string, unknown>;
  if (raw.schema !== PACKAGES_SCHEMA) return null;
  const generatedAt = iso(raw.generated_at ?? raw.generatedAt);
  if (!generatedAt || !Array.isArray(raw.packages)) return null;

  const out: Package[] = [];
  const seen = new Set<string>();
  for (const entry of raw.packages.slice(0, PACKAGE_LIMITS.count * 3)) {
    if (!entry || typeof entry !== "object") continue;
    const p = entry as Record<string, unknown>;
    const id = typeof p.id === "string" && ID.test(p.id) ? p.id : null;
    if (!id || seen.has(id)) continue;
    if (!PACKAGE_CARRIERS.includes(p.carrier as PackageCarrier)) continue;
    if (!PACKAGE_STATUSES.includes(p.status as PackageStatus)) continue;
    seen.add(id);
    const expected = day(p.expected);
    const end = day(p.expected_end ?? p.expectedEnd);
    out.push({
      id,
      carrier: p.carrier as PackageCarrier,
      status: p.status as PackageStatus,
      expected,
      expectedEnd: expected && end && end > expected ? end : null,
      deliveredAt: iso(p.delivered_at ?? p.deliveredAt),
      store: store(p.store),
    });
    if (out.length >= PACKAGE_LIMITS.count) break;
  }
  return { generatedAt, packages: out };
}
