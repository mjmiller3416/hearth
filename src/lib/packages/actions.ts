import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { packagesFeedConfigured } from "./auth";
import { parsePackages } from "./parse";
import type { Package, PackagesPayload } from "./types";

// Packages on the way (spec D19). The home server pushes its whole current
// summary every five minutes; the latest is held in memory on globalThis (one
// per process; never on disk) and served to the tile on Mitchell's page.
// After a deploy the tile is empty until the next push.

/** No push for this long: the tile says the list may be out of date. */
export const PACKAGES_STALE_MS = 30 * 60_000;

interface Held {
  packages: Package[];
  receivedAt: number;
}

const store = globalThis as typeof globalThis & { __hearthPackages?: { latest: Held | null } };
store.__hearthPackages ??= { latest: null };

/** True in development when HEARTH_PACKAGES_MOCK=1: a canned list, no feed. */
function packagesMockOn(): boolean {
  return process.env.NODE_ENV !== "production" && process.env.HEARTH_PACKAGES_MOCK === "1";
}

/**
 * POST /api/packages: the home server hands over its whole current list, which
 * replaces the last. Logged as a count only.
 */
export async function receivePackages(input: unknown): Promise<ActionResult> {
  const parsed = parsePackages(input);
  if (!parsed) return fail("That isn't a packages summary.", 400);
  const before = store.__hearthPackages!.latest?.packages.length ?? null;
  store.__hearthPackages!.latest = { packages: parsed.packages, receivedAt: Date.now() };
  if (before !== parsed.packages.length) {
    console.log(`[packages] ${parsed.packages.length} held (was ${before ?? "none"})`);
  }
  return noContent();
}

function mockPackages(): Package[] {
  const dayAfter = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10);
  return [
    { id: "mock-out", carrier: "ups", status: "out_for_delivery", expected: null, expectedEnd: null, deliveredAt: null, store: null },
    { id: "mock-ship", carrier: "usps", status: "shipped", expected: dayAfter(2), expectedEnd: dayAfter(3), deliveredAt: null, store: null },
    { id: "mock-late", carrier: "fedex", status: "delayed", expected: dayAfter(4), expectedEnd: null, deliveredAt: null, store: null },
    { id: "mock-done", carrier: "amazon", status: "delivered", expected: null, expectedEnd: null, deliveredAt: new Date(Date.now() - 3 * 3_600_000).toISOString(), store: null },
  ];
}

/** GET /api/packages: the latest list, for the tile on Mitchell's page. */
export async function currentPackages(): Promise<ActionResult> {
  if (packagesMockOn()) {
    const payload: PackagesPayload = {
      configured: true,
      packages: mockPackages(),
      receivedAt: new Date().toISOString(),
      stale: false,
    };
    return ok(payload);
  }
  const held = store.__hearthPackages!.latest;
  const payload: PackagesPayload = {
    configured: packagesFeedConfigured(),
    packages: held?.packages ?? [],
    receivedAt: held ? new Date(held.receivedAt).toISOString() : null,
    stale: held ? Date.now() - held.receivedAt > PACKAGES_STALE_MS : false,
  };
  return ok(payload);
}
