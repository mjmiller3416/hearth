// The Amazon list (spec D20): what the family asked for, and the product each
// name means. Shared by the server and the screens. A list, not a cart: Hearth
// has no Amazon sign-in. A parent's iPhone can text it to Amazon's own Alexa
// Shopping, which fills the cart; otherwise a person adds each thing in Amazon.

export interface AmazonItem {
  id: string;
  name: string;
  quantity: number;
  /** The product this name was last matched to, or null until someone picks one. */
  link: string | null;
  /** Where it is on its way to the cart: a parent hasn't said yes, the next text takes it, or it was texted. */
  state: AmazonState;
  /** When it was texted to Alexa Shopping (ms since the epoch), or null. */
  sentAt: number | null;
}

export type AmazonState = "waiting" | "ready" | "sent";

export interface AmazonListPayload {
  items: AmazonItem[];
  /** True while a phone is picking the list up and texting it (it has asked in the last few days). */
  texting: boolean;
}

export const AMAZON_NAME_MAX = 80;
export const AMAZON_QUANTITY_MAX = 20;
/** Text pasted from Amazon's share button can hold a long title before the link. */
export const AMAZON_PASTE_MAX = 2000;

/**
 * The product link in pasted text, tidied, or null when there isn't one.
 *
 * Amazon's app shares either a full address or a short `a.co` one, often with
 * the product's title in front. Only Amazon's own hosts over https are taken:
 * what is stored here becomes a button the family taps.
 */
export function amazonLink(text: string): string | null {
  for (const found of text.match(/https:\/\/[^\s<>"']+/gi) ?? []) {
    let url: URL;
    try {
      url = new URL(found);
    } catch {
      continue;
    }
    if (url.username || url.password || url.port) continue;
    if (url.hostname === "a.co") {
      if (/^\/(d\/)?[A-Za-z0-9]+\/?$/.test(url.pathname)) return `https://a.co${url.pathname}`;
      continue;
    }
    if (!/^((www|m|smile)\.)?amazon\.com$/.test(url.hostname)) continue;
    // The product's number is all the address needs; the rest is tracking.
    const asin = url.pathname.match(/\/(?:dp|gp\/product|gp\/aw\/d)\/([A-Z0-9]{10})(?:\/|$)/i);
    if (asin) return `https://www.amazon.com/dp/${asin[1].toUpperCase()}`;
  }
  return null;
}

/** Amazon's search for a thing nobody has picked a product for yet. */
export function amazonSearch(name: string): string {
  return `https://www.amazon.com/s?k=${encodeURIComponent(name)}`;
}
