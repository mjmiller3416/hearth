"use client";

import { useState } from "react";
import { Check, ExternalLink, Package, Search } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Pager } from "@/components/ui/Pager";
import { AsOf, Tile } from "@/components/ui/Tile";
import type { AmazonShelf } from "@/hooks/useHub";
import { useTouchWall } from "@/hooks/useTouchWall";
import { useTimeZone } from "@/components/common/TimeZone";
import { dateFormat } from "@/lib/intl";
import { AMAZON_PASTE_MAX, amazonSearch, type AmazonItem } from "@/lib/amazon/types";

// The Amazon list on the Kitchen page (spec D20), under the shopping list and
// only while there is something on it. Penelope puts things here. While Mitchell's
// iPhone is texting the list to Alexa Shopping (`texting`), each one says how far
// it has got, and a phone can say yes to what a kid asked for. By hand, a person
// opens each one in Amazon; a product's link is pasted once and kept.
//
// The wall shows the list without the Amazon links: it is a kiosk nobody is
// signed in to Amazon on, and a link would take it away from Hearth.

const LINK_CLASS =
  "inline-flex min-h-11 items-center justify-center gap-2 rounded-full px-5 text-small font-semibold leading-none transition-transform active:scale-[0.97]";

/** The field a product's link is pasted into. */
function PasteLink({ item, shelf, onDone }: { item: AmazonItem; shelf: AmazonShelf; onDone: () => void }) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    if (!text.trim() || saving) return;
    setSaving(true);
    const wrong = await shelf.choose(item.id, text);
    setSaving(false);
    if (wrong) setError(wrong);
    else onDone();
  };

  return (
    <form
      className="pt-2"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <div className="flex items-center gap-2 rounded-full bg-fill p-1.5 pl-5">
        <input
          type="text"
          inputMode="url"
          autoCapitalize="none"
          autoCorrect="off"
          value={text}
          maxLength={AMAZON_PASTE_MAX}
          onChange={(e) => setText(e.target.value)}
          placeholder="Paste the Amazon link"
          aria-label={`Amazon link for ${item.name}`}
          className="min-h-11 min-w-0 flex-1 bg-transparent text-body text-fg outline-none placeholder:text-fg-faint"
        />
        <Button type="submit" variant="primary" disabled={!text.trim() || saving}>
          Save
        </Button>
      </div>
      <p className={`px-4 pt-2 text-small ${error ? "text-bad" : "text-fg-soft"}`} role="status">
        {error ?? "In Amazon, open the product, tap Share, then Copy."}
      </p>
    </form>
  );
}

/** How far a thing has got on its way to the cart. */
function Progress({ item }: { item: AmazonItem }) {
  const timeZone = useTimeZone();
  if (item.state === "ready") return <>Goes to the Amazon cart with the next text</>;
  if (item.state === "waiting" || item.sentAt === null) return <>Waiting for a parent&rsquo;s OK</>;
  const at = dateFormat({ weekday: "short", hour: "numeric", minute: "2-digit", timeZone }).format(item.sentAt);
  return <>Texted to Amazon {at}</>;
}

function AmazonRow({ item, shelf, wall }: { item: AmazonItem; shelf: AmazonShelf; wall: boolean }) {
  const [pasting, setPasting] = useState(false);
  return (
    <li className="py-3">
      <div className="flex items-center justify-between gap-3">
        <p className="min-w-0 text-body font-medium text-fg">
          {item.name}
          {item.quantity > 1 && <span className="text-fg-soft"> × {item.quantity}</span>}
          {shelf.texting && (
            <span className="block text-small font-normal text-fg-soft">
              <Progress item={item} />
            </span>
          )}
        </p>
        <Button size="md" onClick={() => void shelf.remove(item.id)} aria-label={`Take ${item.name} off the list`}>
          <Check className="size-4" strokeWidth={3} aria-hidden />
          Done
        </Button>
      </div>
      {!wall && (
        <div className="flex flex-wrap items-center gap-2 pt-2">
          {shelf.texting && item.state !== "ready" && (
            <Button
              variant={item.state === "waiting" ? "primary" : "secondary"}
              onClick={() => void shelf.approve(item.id)}
              aria-label={item.state === "waiting" ? `OK, add ${item.name} to the cart` : `Text ${item.name} again`}
            >
              {item.state === "waiting" ? "OK, add it" : "Send again"}
            </Button>
          )}
          <a
            href={item.link ?? amazonSearch(item.name)}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={item.link ? `Open ${item.name} in Amazon` : `Find ${item.name} on Amazon`}
            className={`${LINK_CLASS} ${shelf.texting ? "bg-fill text-fg" : "bg-accent text-on-accent"}`}
          >
            {item.link ? <ExternalLink className="size-4" strokeWidth={2.5} aria-hidden /> : <Search className="size-4" strokeWidth={2.5} aria-hidden />}
            {item.link ? "Open in Amazon" : "Find on Amazon"}
          </a>
          {/* A text names the thing, not its product, so there is nothing to set then. */}
          {!shelf.texting && (
            <Button variant="ghost" aria-label={`${item.link ? "Change" : "Set"} product for ${item.name}`} aria-expanded={pasting} onClick={() => setPasting((p) => !p)}>
              {item.link ? "Change" : "Set product"}
            </Button>
          )}
        </div>
      )}
      {!wall && !shelf.texting && pasting && <PasteLink item={item} shelf={shelf} onDone={() => setPasting(false)} />}
    </li>
  );
}

/** The tile. The Kitchen page leaves it out while the list is empty. */
export function AmazonTile({ shelf }: { shelf: AmazonShelf }) {
  const wall = useTouchWall();
  return (
    <Tile
      tone="paper"
      title="Amazon list"
      icon={Package}
      className="wide:min-h-0 wide:flex-1"
      bodyClassName="flex flex-col gap-2"
      stamp={<AsOf isStale={shelf.state.isStale} lastUpdated={shelf.state.lastUpdated} />}
    >
      {shelf.error && (
        <p className="text-small text-bad" role="status">
          {shelf.error}
        </p>
      )}
      <Pager label="Amazon list pages">
        {wall && !shelf.texting && <p className="pb-1 text-small text-fg-soft">Open Kitchen on a phone to buy these.</p>}
        <ul className="divide-y divide-line">
          {shelf.items.map((item) => (
            <AmazonRow key={item.id} item={item} shelf={shelf} wall={wall} />
          ))}
        </ul>
      </Pager>
    </Tile>
  );
}
