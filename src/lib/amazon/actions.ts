import { randomUUID } from "crypto";
import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { getHousehold } from "@/lib/household";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import {
  AMAZON_NAME_MAX,
  AMAZON_PASTE_MAX,
  AMAZON_QUANTITY_MAX,
  amazonLink,
  type AmazonItem,
  type AmazonListPayload,
  type AmazonState,
} from "./types";

// The Amazon list (spec D20, Mitchell 2026-12-30: "I need Penelope to be able to
// add things to our Amazon cart"). SERVER-ONLY.
//
// Amazon turns automated browsers away and has no cart API for a household, so
// this never talks to Amazon. `amazon.json` in the data dir holds the list and
// the product links people chose, by name, so "dishwasher pods" is matched once.
//
// The way into the cart is Amazon's own Alexa Shopping by text: an iPhone
// shortcut takes the next text from here (`takeAmazonText`) and sends it. Only
// what a parent asked for, or said yes to, goes in a text.

const FILE = "amazon.json";
const MAX_ITEMS = 50;
/** Remembered products; past this the one saved longest ago is forgotten. */
const MAX_PRODUCTS = 300;

/** Things in one text; the rest go with the next. */
const MAX_PER_TEXT = 10;
/** A thing that was texted leaves the list by itself after this. */
const SENT_KEPT_MS = 48 * 3600_000;
/** The phone counts as texting while it has asked this recently. */
const TEXTING_MS = 3 * 24 * 3600_000;

interface StoredItem {
  id: string;
  name: string;
  quantity: number;
  /** Missing on things added before the texting: they wait for a yes. */
  state?: AmazonState;
  sentAt?: number;
}

interface Stored {
  items: StoredItem[];
  /** Name key → product link, oldest first. Pairs, so no name can be a special object key. */
  products: [string, string][];
  /** When the phone last asked for a text (ms since the epoch). */
  askedAt: number;
}

async function read(forWrite = false): Promise<Stored> {
  const stored = await readDataFile<Partial<Stored>>(FILE, forWrite);
  return {
    items: (Array.isArray(stored?.items) ? stored.items : []).filter((i) => i.state !== "sent" || Date.now() - (i.sentAt ?? 0) < SENT_KEPT_MS),
    products: Array.isArray(stored?.products) ? stored.products : [],
    askedAt: typeof stored?.askedAt === "number" ? stored.askedAt : 0,
  };
}

/** What makes two ways of saying a thing the same: case, punctuation, "some", a plural s. */
function keyOf(name: string): string {
  const words = name
    .toLowerCase()
    .replace(/['’]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .replace(/^(the|a|an|some|more) (?=.)/, "");
  return words.replace(/([^s])s$/, "$1");
}

function present(stored: Stored, item: StoredItem): AmazonItem {
  const link = stored.products.find(([key]) => key === keyOf(item.name))?.[1] ?? null;
  return { id: item.id, name: item.name, quantity: item.quantity, link, state: item.state ?? "waiting", sentAt: item.sentAt ?? null };
}

function isTexting(stored: Stored): boolean {
  return Date.now() - stored.askedAt < TEXTING_MS;
}

/**
 * Whether what this person asks for goes straight into the next text. Penelope
 * says who spoke only when she knew the voice (`speaker`): a parent's does, a
 * kid's or an unknown one waits for a parent's yes. The ChatGPT connector has
 * no speaker at all and is a signed-in parent. Attribution, not a lock, and
 * nothing is bought either way.
 */
export function mayTextAmazon(context: { speaker: string | null } | undefined): boolean {
  if (!context) return true;
  return getHousehold().members.some((m) => m.key === context.speaker && m.role === "adult");
}

// One read-modify-write at a time. On globalThis: the build can give two entry
// points their own copy of this module, and two queues would be none.
const g = globalThis as typeof globalThis & { __hearthAmazonWrites?: Promise<unknown> };

/** Run one change. `change` returns the answer, and `save` false leaves the file alone. */
function update(change: (stored: Stored) => { result: ActionResult; save: boolean }): Promise<ActionResult> {
  const job = (g.__hearthAmazonWrites ?? Promise.resolve()).then(async () => {
    const stored = await read(true);
    const { result, save } = change(stored);
    if (save) await writeDataFile(FILE, stored);
    return result;
  });
  g.__hearthAmazonWrites = job.catch(() => {});
  return job;
}

/** GET /api/amazon */
export async function amazonList(): Promise<ActionResult> {
  const stored = await read();
  return ok({ items: stored.items.map((i) => present(stored, i)), texting: isTexting(stored) } satisfies AmazonListPayload);
}

/**
 * POST /api/amazon : `{ name, quantity? }`. A thing already listed stays one
 * line, and one that was already texted is wanted again. `approved`: a parent
 * asked (`mayTextAmazon`).
 */
export async function addAmazonItem(body: unknown, approved = false): Promise<ActionResult> {
  const { name: rawName, quantity } = (typeof body === "object" && body !== null ? body : {}) as Record<string, unknown>;
  const name = typeof rawName === "string" ? rawName.replace(/\s+/g, " ").trim() : "";
  const key = keyOf(name);
  if (!key) return fail("Say what to add.");
  if (name.length > AMAZON_NAME_MAX) return fail(`Keep the name under ${AMAZON_NAME_MAX} characters.`);
  if (quantity !== undefined && (!Number.isInteger(quantity) || (quantity as number) < 1 || (quantity as number) > AMAZON_QUANTITY_MAX)) {
    return fail(`quantity is a whole number from 1 to ${AMAZON_QUANTITY_MAX}.`);
  }
  return update((stored) => {
    const answer = (status: "added" | "already_listed", item: StoredItem) =>
      ok({
        status,
        cart: !isTexting(stored) ? "add_by_hand" : item.state === "ready" ? "texted_soon" : "needs_parent_ok",
        item: present(stored, item),
      });
    const there = stored.items.find((i) => keyOf(i.name) === key);
    if (there?.state === "sent") {
      stored.items = stored.items.filter((i) => i !== there);
    } else if (there) {
      const more = quantity !== undefined && quantity !== there.quantity;
      const yes = approved && there.state !== "ready";
      if (more) there.quantity = quantity as number;
      if (yes) there.state = "ready";
      return { result: answer("already_listed", there), save: more || yes };
    }
    if (stored.items.length >= MAX_ITEMS) return { result: fail(`The Amazon list is full (${MAX_ITEMS} things).`, 409), save: false };
    const item: StoredItem = { id: randomUUID(), name, quantity: (quantity as number | undefined) ?? 1, state: approved ? "ready" : "waiting" };
    stored.items.push(item);
    return { result: answer("added", item), save: true };
  });
}

/** PUT /api/amazon/items/<id> : `{ link }`, the product this name means from now on. */
export async function chooseAmazonProduct(id: string, body: unknown): Promise<ActionResult> {
  const text = (body as { link?: unknown } | null)?.link;
  const link = typeof text === "string" && text.length <= AMAZON_PASTE_MAX ? amazonLink(text) : null;
  if (!link) return fail("That isn't a link to an Amazon product. In Amazon, open the product, tap Share, then Copy.");
  return update((stored) => {
    const item = stored.items.find((i) => i.id === id);
    if (!item) return { result: fail("That's no longer on the list.", 404), save: false };
    const key = keyOf(item.name);
    stored.products = [...stored.products.filter(([k]) => k !== key), [key, link] as [string, string]].slice(-MAX_PRODUCTS);
    return { result: ok({ item: present(stored, item) }), save: true };
  });
}

/** POST /api/amazon/items/<id> : a parent's yes, or "send it again". It goes with the next text. */
export async function approveAmazonItem(id: string): Promise<ActionResult> {
  return update((stored) => {
    const item = stored.items.find((i) => i.id === id);
    if (!item) return { result: fail("That's no longer on the list.", 404), save: false };
    item.state = "ready";
    delete item.sentAt;
    return { result: ok({ item: present(stored, item) }), save: true };
  });
}

/** A name as it goes into the text: words only, so it can't end the sentence and start another. */
function inText(item: StoredItem): string {
  const name = item.name.replace(/[^\p{L}\p{N}'’&%+/-]+/gu, " ").trim();
  return item.quantity > 1 ? `${name} (quantity ${item.quantity})` : name;
}

/**
 * POST /api/amazon/outbox : the next text for Alexa Shopping. Its things are
 * marked sent as they are handed over: a text that then fails is sent again by
 * hand ("Send again"), which beats one that is sent twice. The wording is the
 * one tried on Mitchell's phone (2026-12-30), "Don't buy anything" included.
 */
export async function takeAmazonText(): Promise<ActionResult> {
  return update((stored) => {
    const now = Date.now();
    stored.askedAt = now;
    const items = stored.items.filter((i) => i.state === "ready").slice(0, MAX_PER_TEXT);
    for (const item of items) {
      item.state = "sent";
      item.sentAt = now;
    }
    const names = items.map(inText);
    const list = names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names[0];
    return { result: ok({ count: items.length, text: list ? `Add ${list} to my cart. Don't buy anything.` : "" }), save: true };
  });
}

/** DELETE /api/amazon/items/<id>. Already gone counts as done. The product stays remembered. */
export async function removeAmazonItem(id: string): Promise<ActionResult> {
  return update((stored) => {
    const before = stored.items.length;
    stored.items = stored.items.filter((i) => i.id !== id);
    return { result: noContent(), save: stored.items.length !== before };
  });
}

/** Penelope's and ChatGPT's way to take something off: by its name. */
export async function removeAmazonItemByName(name: unknown): Promise<ActionResult> {
  const key = typeof name === "string" ? keyOf(name) : "";
  if (!key) return fail("Say what to take off.");
  return update((stored) => {
    const item = stored.items.find((i) => keyOf(i.name) === key);
    if (!item) {
      const names = stored.items.map((i) => i.name).join(", ");
      return { result: fail(`That isn't on the Amazon list. On it: ${names || "nothing"}.`, 404), save: false };
    }
    stored.items = stored.items.filter((i) => i !== item);
    return { result: ok({ removed: item.name }), save: true };
  });
}
