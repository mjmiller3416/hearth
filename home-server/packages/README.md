# Packages reader (Hearth's Packages tile, the home server's half)

Reads the shipping emails in one Gmail account (read-only) on the home server, works out
which packages are on their way, and pushes a tiny summary to Hearth every five minutes.
Hearth keeps the latest summary in memory and shows it on the Packages tile; it calls it
stale after 30 minutes without a push. Hearth never reads mail and never calls this
machine.

```
Gmail (read-only)  ->  packages run (systemd timer, every 5 min)  ->  POST <hearth>/api/packages
                       parse, group, filter; counts-only log          Bearer <push key>
```

Standard library Python 3 only (WSL's `python3`; no venv, no pip).

## The pieces

- `packages` (run it as `./packages ...`): the launcher for `packages.py`.
- `packages.py`: the commands, the settings, the cache, the push.
- `gmail.py`: Gmail's REST API with `urllib`, and the one-time sign-in (installed-app OAuth
  with PKCE, the same flow endurance-tools uses).
- `shipping.py`: the parser. Email -> notices (hashed numbers only) -> packages.
- `install.sh`: writes and enables the systemd user units. `install.sh remove` undoes them.
- `tests/`: `python3 -m unittest discover -s tests` (no pytest on this machine).

## Commands

| Command | What it does |
| --- | --- |
| `packages auth [--new-client]` | One-time Gmail sign-in, scope `gmail.readonly` only. Reuses the OAuth client of `~/.config/endurance-tools/gmail.json` when there is one (`--new-client` asks for another). Refuses to save unless the signed-in address is `account` from the config. |
| `packages token` | A new random push key, saved in the config; prints only its SHA-256 digest. |
| `packages run` | One pass: read, work out, push. What the timer runs. Exits 0 when not set up yet (one log line, nothing pushed). |
| `packages show` | Reads and prints the summary `run` would push. Pushes nothing. |
| `packages check` | What isn't set up: config, account, push key, Gmail sign-in, Hearth reachable. |

## Setup, in order

1. `./packages auth`. It asks which Gmail address to read (saved as `account`), prints a
   Google address to open in a browser signed in to that account, and takes the
   `http://127.0.0.1:<port>/?code=...` address pasted back. If Google shows
   `Error 403: org_internal` (the reused client belongs to a Workspace), make a Desktop
   OAuth client in a Google Cloud project with user type External and the Gmail API
   enabled, then `./packages auth --new-client`. The command prints these steps too.
2. `./packages token`, then set the printed digest on Railway as
   `HEARTH_PACKAGES_TOKEN_SHA256` (a comma list for rotation). Until Hearth has it, a push
   is answered 404 and the run logs that once.
3. Edit `~/.config/hearth-packages/config.json`: put the business address(es) in
   `exclude_addresses`; check `account`.
4. `./packages check`, then `./packages show` to see what would be pushed.
5. `./install.sh`. It points the units at the main checkout
   (`/mnt/d/Dev/hearth/home-server/packages`), so that checkout needs this folder.

## Settings (outside the repo)

`~/.config/hearth-packages/config.json`, mode 600, made by the first `auth` or `token`:

```json
{
  "account": "<the Gmail address to read>",
  "hearth_url": "https://hearth-production-e964.up.railway.app",
  "push_key": "<made by `packages token`>",
  "exclude_addresses": ["<the business address>"],
  "show_store": false,
  "days": 21
}
```

- `exclude_addresses`: mail to, from, cc'd to or delivered to one of these is never read.
  Each address becomes `-to:X -from:X -deliveredto:X -cc:X` in every Gmail search, and a
  fetched message whose To, Cc, Delivered-To, From, Reply-To or forwarding headers hold
  one is dropped anyway.
- `show_store`: when true, each package carries the store's display name (the sender's
  name minus "Orders", "Shipping" and the like; at most 40 characters). Never item names.
- `days`: how far back mail is read (1 to 60).
- `hearth_url`: https only; http is refused unless the host is localhost.

The sign-in is `~/.config/hearth-packages/gmail.json` (mode 600). The cache is
`~/.local/share/hearth-packages/state.json` (mode 600): per message id, only the notices
parsed from it (status, carrier, dates, hashed tracking/order numbers, store name), so each
body is fetched once. It is rebuilt when the parser version or `exclude_addresses` changes.

## What is pushed

```json
{"schema": 1, "generated_at": "2026-12-14T17:00:00Z", "packages": [
  {"id": "3f1c...", "carrier": "ups", "status": "shipped", "expected": "2026-12-15",
   "expected_end": null, "delivered_at": null, "store": null}
]}
```

At most 20, newest activity first. Pushed every run, changed or not.

- `id`: first 16 hex of SHA-256 of the tracking number, else of the order number (with the
  store's domain in front, so two stores' "#1001" differ), else of the Gmail thread id.
- `carrier`: `ups`, `usps`, `fedex`, `amazon`, `dhl`, `ontrac`, `lasership` or `other`.
- `status`: `ordered`, `shipped`, `out_for_delivery`, `delivered` or `delayed`.
- `expected` / `expected_end`: `YYYY-MM-DD` in America/New_York, or null. A range fills
  both. "Tomorrow" and weekday names count from the email's own date; a month and day with
  no year take the year nearest the email (a late-December "Jan 2" is next year).
- `delivered_at`: when the delivered email came (UTC), or null.

## What the parser recognises

- **Carriers** (mail from their own domains): UPS (scheduled for delivery, out for
  delivery, delivered, delivery attempted), USPS (Expected Delivery, Out for Delivery, Item
  Delivered, Informed Delivery's daily digest), FedEx (scheduled, on its way, delivered,
  delivery exception), DHL, OnTrac, LaserShip.
- **Amazon**: `Ordered:`, `Shipped:`, `Out for delivery:`, `Delivered:`, `Arriving ...:`,
  running late. Only the words before the colon count: item names never decide anything.
- **Stores**: Target, Walmart, Etsy, Best Buy and Shopify/Narvar/AfterShip-style notices
  ("Your order is on its way", "A shipment from order #1234 is on the way", "Your order has
  been delivered", "Shipping update for order #1234" with the body saying what).
- **Tracking numbers**: UPS `1Z...`, USPS `92..`-`95..` (20-26 digits, spaced or not, with
  or without the 420+ZIP prefix) and `XX123456789US`, Amazon `TBA...`, FedEx 12/15/20
  digits next to "FedEx"/"tracking" or in a FedEx link, DHL, OnTrac, LaserShip. A carrier's
  email and a store's email with the same number are one package. Emails without a number
  group by order number, then by Gmail thread.
- **The digest**: packages it lists by number join their packages; a count of packages
  expected today adds only as many unnamed USPS packages as aren't already on the list.
- The latest email decides the status, except that nothing turns a delivered package back.

## What it leaves out on purpose

When unsure, it leaves an email out: a wrong package on the family wall is worse than a
missing one.

- Gmail's Promotions, Social and Forums tabs, spam, trash, sent mail and drafts.
- Mail to or from `exclude_addresses` (above).
- Personal mailboxes (gmail.com, yahoo.com...): a person writing "it shipped" is not a
  notice. Food, grocery and ride deliveries, PayPal and the like.
- A sender whose name claims a carrier while mailing from elsewhere, and mail that fails
  Gmail's DMARC/DKIM/SPF checks.
- Returns, refunds, cancellations, pickups, reviews and surveys, sales, receipts for
  downloads, password and sign-in mail.
- A store email that names neither an order number nor a tracking number, and an order
  confirmation that says nothing about shipping.
- "Update" emails whose body doesn't plainly say shipped, out for delivery, delivered or
  delayed.
- A package delivered more than 24 hours ago; one that stayed "ordered" for more than 10
  days; one whose expected (last) day passed more than 2 days ago without a delivered
  email; anything with no email in `days`.
- An order shipped in several packages, for a no-number email about that order (which
  package it means can't be known).

## Privacy

- The Gmail sign-in is read-only (`gmail.readonly`); nothing is marked read or changed.
- The mail goes nowhere but from Google to this program; only the summary above goes to
  Hearth, over https.
- Logs carry counts only ("read 7 new emails (40 in the window), 3 packages, pushed").
  Errors are the exception type and HTTP status, never a response body. No subject,
  sender, item, tracking number or address is logged or printed; `show` prints the pushed
  fields and nothing else.
- No address is in this repo: the account and the excluded addresses are in the config.

## Checking on it

- `./packages check`: what is missing.
- `./packages show`: what would be pushed now.
- `journalctl --user -u hearth-packages`: one line per run.
- `systemctl --user list-timers hearth-packages.timer`: when it runs next.
