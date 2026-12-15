// Packages on the way (spec D19). Shared with client views.
//
// The home server reads shipping emails in Mitchell's personal Gmail
// (home-server/packages/) and pushes only these fields: no item names, no
// tracking numbers, no addresses, and the store's name only when the home
// server is told to send it. Hearth is on a public host and the family
// screens are shared, so a gift must never show up on the wall.

export type PackageCarrier = "ups" | "usps" | "fedex" | "amazon" | "dhl" | "ontrac" | "lasership" | "other";
export type PackageStatus = "ordered" | "shipped" | "out_for_delivery" | "delivered" | "delayed";

export interface Package {
  /** An opaque hash made on the home server (never the tracking number). */
  id: string;
  carrier: PackageCarrier;
  status: PackageStatus;
  /** Household date, YYYY-MM-DD. */
  expected: string | null;
  /** The end of a range ("Dec 16-18"), YYYY-MM-DD. */
  expectedEnd: string | null;
  deliveredAt: string | null;
  /** The store, only when the home server sends it (off by default). */
  store: string | null;
}

export interface PackagesPayload {
  /** A push key is set on Hearth, i.e. the home server is meant to send. */
  configured: boolean;
  packages: Package[];
  receivedAt: string | null;
  /** No push for PACKAGES_STALE_MS. */
  stale: boolean;
}

export const PACKAGE_LIMITS = { count: 20, store: 40 } as const;
export const PACKAGE_CARRIERS: PackageCarrier[] = ["ups", "usps", "fedex", "amazon", "dhl", "ontrac", "lasership", "other"];
export const PACKAGE_STATUSES: PackageStatus[] = ["ordered", "shipped", "out_for_delivery", "delivered", "delayed"];
