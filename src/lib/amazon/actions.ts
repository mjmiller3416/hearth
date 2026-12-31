import { randomUUID } from "crypto";
import { fail, noContent, ok, type ActionResult } from "@/lib/action";
import { readDataFile, writeDataFile } from "@/lib/settings/dataDir";
import {
  AMAZON_NAME_MAX,
  AMAZON_PASTE_MAX,
  AMAZON_QUANTITY_MAX,
  amazonLink,
  type AmazonItem,
  type AmazonListPayload,
} from "./types";

// The Amazon list (spec D20, Mitchell 2026-12-30: "I need Penelope to be able to
// add things to our Amazon cart"). SERVER-ONLY.
//
// Amazon turns automated browsers away and has no cart API for a household, so
// this never talks to Amazon. `amazon.json` in the data dir holds the list and
// the product links people chose, by name, so "dishwasher pods" is matched once.

const FILE = "amazon.json";
const MAX_ITEMS = 50;
/** Remembered products; past this the one saved longest ago is forgotten. */
const MAX_PRODUCTS = 300;

interface Stored {
  items: { id: string; name: string; quantity: number }[];
  /** Name key → product link, oldest first. Pairs, so no name can be a special object key. */
  products: [string, string][];
}

async function read(forWrite = false): Promise<Stored> {
  const stored = await readDataFile<Partial<Stored>>(FILE, forWrite);
  return {
    items: Array.isArray(stored?.items) ? stored.items : [],
    products: Array.isArray(stored?.products) ? stored.products : [],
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

function present(stored: Stored): AmazonItem[] {
  const links = new Map(stored.products);
  return stored.items.map((i) => ({ ...i, link: links.get(keyOf(i.name)) ?? null }));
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
  return ok({ items: present(await read()) } satisfies AmazonListPayload);
}

/** POST /api/amazon : `{ name, quantity? }`. A thing already listed stays one line. */
export async function addAmazonItem(body: unknown): Promise<ActionResult> {
  const { name: rawName, quantity } = (typeof body === "object" && body !== null ? body : {}) as Record<string, unknown>;
  const name = typeof rawName === "string" ? rawName.replace(/\s+/g, " ").trim() : "";
  const key = keyOf(name);
  if (!key) return fail("Say what to add.");
  if (name.length > AMAZON_NAME_MAX) return fail(`Keep the name under ${AMAZON_NAME_MAX} characters.`);
  if (quantity !== undefined && (!Number.isInteger(quantity) || (quantity as number) < 1 || (quantity as number) > AMAZON_QUANTITY_MAX)) {
    return fail(`quantity is a whole number from 1 to ${AMAZON_QUANTITY_MAX}.`);
  }
  return update((stored) => {
    const links = new Map(stored.products);
    const answer = (status: "added" | "already_listed", item: Stored["items"][number]) =>
      ok({ status, item: { ...item, link: links.get(key) ?? null } });
    const there = stored.items.find((i) => keyOf(i.name) === key);
    if (there) {
      const changes = quantity !== undefined && quantity !== there.quantity;
      if (changes) there.quantity = quantity as number;
      return { result: answer("already_listed", there), save: changes };
    }
    if (stored.items.length >= MAX_ITEMS) return { result: fail(`The Amazon list is full (${MAX_ITEMS} things).`, 409), save: false };
    const item = { id: randomUUID(), name, quantity: (quantity as number | undefined) ?? 1 };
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
    return { result: ok({ item: { ...item, link } }), save: true };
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
