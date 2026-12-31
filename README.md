# Hearth

The family hub: one place for the household's calendar, the kids' school day
and chores, the cleaning session, dinner and the shopping list. It runs on the
wall display in the living room and on everyone's phone, from the same address.

Hearth is a **client**, not a store. Google Calendar, Tada!, Tandem and Enchanted
Spoon own the real data and logic (decay ranking, reward state, meal plans,
shopping-list math); Hearth reads and writes their APIs and renders them,
computing nothing itself. It has no database. See
[`docs/app-spec.md`](docs/app-spec.md) for the spec and locked decisions.

## How the hub is organized

Five destinations, by what the family is doing rather than which app owns the
data (`NAV` in [`src/lib/config.ts`](src/lib/config.ts)):

| Destination | What it is | Source |
|---|---|---|
| **Today** (`/`) | Everything that matters today on one screen, with the everyday actions in place: check off a chore, finish the cleaning task, open tonight's recipe, add to the shopping list, add an event. | all of them |
| **Calendar** | Month and week; create, edit and delete non-recurring events. A phone gets a month of dots with the tapped day listed beneath. | Google Calendar |
| **School** | Lincoln's and Ollie's Monday–Friday week. A phone gets one day as a list with "now" marked. | Tandem |
| **Chores** | The kids' checklists, and Maryann's one-task-at-a-time cleaning session. | Tada! |
| **Kitchen** | The dinner plan with recipes, beside the shopping list. | Enchanted Spoon |

**The lens ("who's looking").** The people in the bottom bar (a button on a
phone) narrow every screen to one person: their events plus the family's, their
school day and their chores. Nobody selected is the whole family's day. It is
attribution, not a login (spec §6.3). A phone remembers its lens, so a kid's
phone opens on that kid's day.

**Each person's page has something of their own.** The kids get a tray of
fidget toys (ten of them, a few at a time; "New ones" deals the next, and the
corner button opens them full screen). Mitchell gets the Office at a glance:
who on the staff is working and how many things are waiting on him (see
[The Office on Mitchell's page](#the-office-on-mitchells-page)). Maryann gets
Tada!: her next task with its Done button, and her wins (days in a row, ta-das
today and this week, badges). Only numbers that go up are shown there.

**Family photos.** Home shows one family photo behind the clock, changing every
45 seconds. Add them from a phone or laptop in Settings → Setup → Photos (they are shrunk
before they are sent), or in bulk from folders on the home server with
`node scripts/import-photos.mjs` (see the top of that script). Tap the photo on
Home to open it large: the arrows and the strip along the bottom go through all
of them, and "Don't show" takes one down. Photos are kept on Hearth's own volume
and only paired screens can load them.

**Ember, the voice.** Tap the microphone in the bar and ask out loud: what's on
the calendar, what's for dinner, add milk to the list, set a timer, turn the
lights on. Or say "Penelope" to the living room's puck. See
[Ember](#ember-the-voice-assistant).

**Screen off hours.** Any screen can turn itself off on a schedule (Settings →
This screen: an off time and a back-on time). It goes black once
the screen has been left alone for a couple of minutes inside those hours, never
while someone is using it, and the black says "Touch anywhere to wake it" for a
few seconds. A touch wakes it for two minutes; so does a timer going off.

**Weather.** Choose the town once in Settings → Setup → Weather (type a town or ZIP
code and pick the match). Home then shows the conditions under the clock, and
the hours ahead in a tile once the school day is over. The forecast comes from
Open-Meteo, a free service with no account; only the town's location is sent.

**Every source stands alone.** Each card polls its own app (every minute, and
when the screen comes back into view) and shows one of the same four states
everywhere: loading, not connected, can't reach it right now, or its data with a
quiet "as of 8:14" once it has gone stale. One app being down never blanks the
rest. Settings → Setup → Connected apps checks all of them live.

**Shared screens and personal screens.** Hearth tells the wall from a phone or
laptop by its size and pointer (Settings → Setup → This screen is overrides the guess):

- A **shared** screen (large, touch-only) types with the in-app keyboard,
  switches to the evening theme at night
  (`NIGHT_START`/`NIGHT_END` in `config.ts`), and after three idle minutes goes
  back to Today with nobody selected (`IDLE_HOME_MS`). That idle return replaced
  the old timed view schedule: Today already shows what each time of day used to
  switch to.
- A **personal** screen uses its own keyboard and date/time pickers, follows its
  own light/dark setting, and stays where it was left.

The old addresses (`/clean`, `/schedule`, `/meals`, `/shopping`, `/lists`)
redirect to where those screens live now (`next.config.ts`).

**Status.** Calendar, School, Meals and Shopping (read + add) run against the
real apps. Chores and Cleaning call the Tada! contract in
`docs/tada-integration-requirements.md`. Tada!'s lists and supplies shelf
(spec §4.4, §4.6) are not built. The allowance card is off the screens (see
[Allowance](#allowance-and-greenlight)).

## Settings

Four groups (the gear in the bar). The screens keep the words short; how each
thing works is here.

- **People:** one row per person: their color, whether the wall knows their
  face, whether Penelope knows their voice (a check, or Teach), and a "…" sheet
  to teach more or forget. Family has a color only.
  - *Color* recolors that person on every screen at once (spec D12).
  - *Face* is taught at the wall, where the camera is: Teach, then stand in
    front of the wall looking at the screen for about ten seconds. The home
    server keeps a face print per person (numbers, not a picture); Forget
    deletes it. Shown once Penelope's helper is set up.
  - *Voice* takes about three minutes of reading sentences aloud, then saying
    "Penelope" a few times, on a screen with a microphone (the wall). The
    recordings stay on the home server, never in Hearth. Forget deletes
    everything kept for that person.
- **This screen** (kept in this browser only): Appearance; the off hours (see
  Screen off hours above; while dark the screen also stops holding the display
  awake, so the display's own sleep can take over); on the wall, switching to
  whoever the camera sees (touching the screen always wins; hidden and off for
  everyone since 2026-12-19, `FACE_SWITCH_ENABLED` in `src/lib/config.ts`); and
  "Play music on this screen" (see Music).
- **Sound & music:** the room's one volume (the puck's dial, "Penelope,
  louder" and the slider all move it), a day and a night level that are set
  once at each start time, the least a ringing timer is turned up to, and the
  usual speaker. Only speakers Spotify can see right now are listed: a phone or
  computer shows up while Spotify is open on it.
- **Setup:** Connected apps (each app Hearth talks to, checked live: Google
  Calendar, Tada!, Tandem, Enchanted Spoon, Penelope, Spotify with its sign-in
  and Disconnect, Govee), the weather town, photos, the Christmas decorations,
  what kind of screen this is, keeping the wall's Bluetooth speaker awake, and
  the camera check.
  - *Christmas decorations* (every screen): falling snow, a string of lights,
    Santa's sleigh crossing every minute and a half, snow on the tiles, festive
    colors and "N sleeps till Christmas" under the clock. It comes on by itself
    on December 1 and goes off after January 6; the switch turns it on or off
    for this season only. Other screens follow within about 20 seconds.
    On December 25, midnight to midnight, every screen is gift-wrapped until it
    is tapped (a fresh present at 5 AM), and there are fireworks, a toy train,
    Santa hats and more all day. To see it early, open `/?christmas-day`.
  - *Not set up* means that app's address or key isn't on the Hearth server;
    *Not answering* means it is but didn't reply just now (Hearth keeps showing
    what it last heard and tries again every minute).
  - *This screen is:* on the screen that has been told it is the wall, changing
    this asks first: Penelope speaking a puck's answers, the face switch and
    the room's volume belong to that screen only, and Auto clears what tells it
    so.
  - *Keep the speaker awake* (shared screens): the screen always plays a sound
    too quiet and too low to hear, so a Bluetooth speaker that switches itself
    off after a few quiet minutes stays on. Keep the speaker plugged in:
    staying awake uses its battery.
  - *Camera check:* stand in front of the wall for up to three minutes and it
    says whether the camera can make out a face. It keeps nothing and learns
    nobody's face; the numbers per check are in the bridge's journal
    (`faces.check_ended`).
  - *Add another screen:* open Hearth's address with `/setup?token=…` on the
    end, once (Mitchell has the token). It then stays signed in, with no login
    and no timeout. On a phone, add it to the home screen to open it like an
    app.

Old links still work: `?s=home` and `?s=apps` open Setup, `?s=screens` This
screen, `?s=penelope` People, and `?music=` (back from Spotify) Sound & music.

## Stack

Next.js 16 (App Router) · React 19 · TypeScript · Tailwind v4 · deployed on
Railway from a Dockerfile (`standalone` output). Matches the existing
enchanted-spoon frontend conventions.

## Local development

```bash
npm install
cp .env.example .env.local   # then set HEARTH_DEVICE_TOKEN
npm run dev                  # http://localhost:3000
```

Generate a device token:

```bash
openssl rand -hex 32
# or: node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"
```

Because the whole app is behind the device gate, authorize your browser once:

```
http://localhost:3000/setup?token=<HEARTH_DEVICE_TOKEN>
```

That sets a long-lived httpOnly cookie and redirects to `/calendar`. There is
no login and no timeout (spec §6.3).

## Security

Authorization lives in [`src/lib/auth.ts`](src/lib/auth.ts), **not** in
middleware. There is deliberately no `middleware.ts` / `proxy.ts`: App Router
middleware can be bypassed by crafted `.rsc` and segment-prefetch URLs that
resolve to the same route without matching the middleware rule
(CVE-2026-44575 / CVE-2026-45109), so nothing is allowed to depend on it as a
security boundary. Every protected surface verifies for itself:

- **Pages** are gated by the `app/(protected)/layout.tsx` server component,
  which calls `isAuthorizedDevice()` and redirects to `/setup` when it fails.
  Because the check runs during RSC render, it also covers the `.rsc` and
  segment-prefetch variants of every protected route.
- **Route handlers** must call `requireDevice()` as their **first statement**,
  before reading the request body, and return the `401` it hands back:

  ```ts
  export async function GET() {
    const denied = await requireDevice();
    if (denied) return denied;
    // ...authorized work
  }
  ```

- Token comparison is constant-time (`crypto.timingSafeEqual`, length-guarded).
- The device cookie is `httpOnly`, `secure` (in production), `sameSite=lax`,
  and not readable from client JavaScript.

As of Phase 1.5 the device token also gates a **write** path: `POST` (create),
`PUT` (edit), and `DELETE` on `/api/calendar/events`. Every handler calls
`requireDevice()` first, before parsing the body. A create **derives its target
calendars from member config** — the client names people to assign, never a
calendar, so it cannot write to an arbitrary calendar the household account
happens to have access to. Editing or deleting a phone-made event accepts a
`{calendarId, eventId}` only after **allowlisting it against the calendars Hearth
reads** and rejecting any synthetic wall id; recurring events are refused
server-side (corrections happen on a phone, spec D2).

Phase 2 adds a second write path — task completion. `POST /api/tasks/complete`
and `POST /api/tasks/undo` write to Tada! **as** a household member (Maryann in
the Clean session, a kid in Chores). The member is *attribution, not
authentication*: the device token carries the authority, and the acting member
only says whom to credit (spec §6.3). Both handlers call `requireDevice()` first,
then — before any write — **validate the acting member against an allowlist**
(the kids and Maryann, from `TADA_MEMBERS`); a request naming anyone else is
rejected `403`. Completions are stamped `source="hearth"`. This is a broader
grant than the old kid-only write and is acceptable only because the wall is a
trusted in-home device — it would **not** be acceptable on a public or portable
one (spec §5.3). The write list is closed at completion + undo for this phase;
anything more is a spec amendment (D11).

The only unauthenticated surfaces are `/setup` (the pairing route, in the
`app/(public)/` group), `/health` (a literal `200`), and the ChatGPT connector's
OAuth endpoints below. **Any new page or route handler must add its own check** —
do not reintroduce a middleware gate and assume it protects anything.
`npm run check:auth` (run before every build) enforces this for route handlers:
each must open with `const denied = await requireDevice(); if (denied) return denied;`
unless it is on the short, explicit list in `scripts/check-route-guards.mjs`.

**The ChatGPT connector is the one deliberate exception to `requireDevice()`.**
`/api/mcp` authenticates ChatGPT with an OAuth 2.1 access token instead
(`requireMcpAccess()`, likewise its first statement). The OAuth endpoints
(`/api/oauth/register|authorize|token|revoke`) and the discovery documents
(`/.well-known/oauth-protected-resource[/api/mcp]`,
`/.well-known/oauth-authorization-server`) are public because they *are* the
sign-in or carry no household data. Consent asks for a connect password
(`HEARTH_MCP_PASSWORD`, constant-time, rate limited) unless the browser already
holds the wall's device cookie. An MCP access token never opens a wall route,
and the device cookie never opens `/api/mcp`. MCP tools run the same action
functions as the wall's routes (`src/lib/<area>/actions.ts`), so they get exactly
the same validation and allowlists. Details: CLAUDE.md → "ChatGPT connector".

## Configuration

Hearth has no database — environment variables are the entire configuration
surface. See [`.env.example`](.env.example). Nothing is a `NEXT_PUBLIC_*`
value; every secret is read server-side only, in route handlers and server
components, and never reaches the browser bundle.

| Variable | Phase | Purpose |
|---|---|---|
| `HEARTH_DEVICE_TOKEN` | 0 | Long-lived device token for the `/setup` gate. |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GOOGLE_REFRESH_TOKEN` | 1 · 1.5 | Google Calendar access. Phase 1.5 needs the `calendar.events` (read-write) scope; grant the household account "Make changes to events" on writable calendars. |
| `GOOGLE_REMINDER_REFRESH_TOKEN` / `GOOGLE_REMINDER_MEMBER` | MCP | Optional. One person's own Google token (Maryann's) for the connector's reminder tools; Google keeps reminders per user, so the household token can't set her alarms. Capture with `railway run -- node scripts/google-reminder-consent.mjs link`, then `finish <file>` (see the script; it sets the variable on Railway). `GOOGLE_REMINDER_MEMBER` is her member key (default: the first member). |
| `MEMBERS` | 1.5 | JSON array of `{ key, name, color, calendarId }` — the canonical, ordered people; each owns a Google calendar (their assigned-event write target). |
| `FAMILY_CALENDAR_ID` | 1.5 | Shared family calendar id. Whole-family events are written here as one event; phone-made events here also show on the wall. (Replaces the old `CALENDAR_MAP`.) |
| `HOUSEHOLD_TIMEZONE` | 1.5 | IANA name (e.g. `America/New_York`) — required for event creation. |
| `HEARTH_CALENDAR_MOCK` | 1 · 1.5 | Local dev only — serves synthetic calendar events (incl. the create/edit/delete reconcile). Ignored in production. |
| `HEARTH_DATA_DIR` | 2 | Absolute path of a persistent volume (Railway: `/data`) for Hearth's own two files: the family colors (spec D12) and the allowance balances and parent PIN (spec D13). Unset → a local folder that is replaced on every deploy; Settings says so. |
| `HEARTH_PARENT_PIN` | — | Optional. While set (4–8 digits), this is the parent PIN, overriding the one saved in Settings. For a forgotten PIN: set it, use it in Settings → Allowance → Change PIN to save a new one, then remove it. |
| `TADA_API_URL` / `TADA_DEVICE_TOKEN` | 2 · 4 | Tada! base URL + device token. Reads (Clean session, rooms, completions, chores; supplies roster in Phase 4) + scoped writes: completions in Phase 2, supply flag-low in Phase 4. |
| `TADA_MEMBERS` | 2 | JSON array of `{ memberKey, tadaUserId, role }` — the people the wall may complete tasks as (the acting-member allowlist). `memberKey` links to `MEMBERS` for name + color; `role` is `adult` or `kid`. |
| `HEARTH_ADULT_ID` | 2 | Maryann's Tada! user id — whose session the Clean view is, and whose completions done-today shows. |
| `HEARTH_TASKS_MOCK` | 2 | Local dev only — serves deterministic synthetic Tada! data so Clean & Chores work without the real API. Ignored in production. |
| `ENCHANTED_SPOON_API_URL` / `ENCHANTED_SPOON_DEVICE_TOKEN` | 4 | Enchanted Spoon (**live** — token sent as `X-API-Key`, must equal Enchanted Spoon's `INTEGRATION_API_KEY`). Meals: read + mark cooked. Shopping: read + add an item. |
| `HEARTH_MEALS_MOCK` | 4 | Local dev only — serves synthetic meals and a synthetic shopping list (adds work in dev-server memory). Ignored in production. |
| `HEARTH_PUBLIC_URL` | MCP | Public origin (`https://…`), required in production for the ChatGPT connector's OAuth issuer and resource URLs. |
| `HEARTH_MCP_SECRET` | MCP | HMAC key for the connector's client ids, codes and tokens (32+ chars). Rotating it disconnects every ChatGPT connection. |
| `HEARTH_MCP_PASSWORD` | MCP | The connect password asked on the connector's consent page (the wall's own browser skips it). |
| `HEARTH_MCP_ENABLED` | MCP | Kill switch for the connector: `0`/`false`/`off` → every connector route 404s. Default on. |
| `HEARTH_OFFICE_TOKEN_SHA256` | Office | SHA-256 (hex) of the key Mission Control sends with the Office summary. Unset: the feed's route answers 404 and Mitchell's tile says it isn't connected. Comma-separate two to rotate. |
| `HEARTH_OFFICE_URL` | Office | Optional `https://` address of the Office (a tailnet address). Mitchell's own devices then get an "Open the Office" link on the tile; the wall never does. |
| `HEARTH_OFFICE_MEMBER` | Office | Optional member key whose page gets the tile. Default `mitchell`. |
| `HEARTH_OFFICE_MOCK` | Office | Local dev only: a canned summary, no feed. Ignored in production. |
| `HEARTH_PACKAGES_TOKEN_SHA256` | Packages | SHA-256 (hex) of the key the home server's packages reader sends. Unset: the route answers 404 and Mitchell's page has no Packages tile. Comma-separate two to rotate. |
| `HEARTH_PACKAGES_MOCK` | Packages | Local dev only: a canned list, no feed. Ignored in production. |
| `HEARTH_EMBER_BRIDGE_SHA256` | Ember | SHA-256 (hex) of the key Ember's helper on the home server uses. Unset: Ember is off, the bridge's routes answer 404 and no screen shows a microphone (timers still work). Comma-separate two to rotate. |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Music | The household's own Spotify developer app (see Music). Unset: music is off, Ember has no music tools and Settings says it isn't set up. |
| `HEARTH_MUSIC_EXPLICIT` | Music | `1` lets a song Spotify marks explicit be picked by name. Unset: those are skipped. |
| `GOVEE_API_KEY` | Lights | The household's Govee developer key, for the Lights page. The Ember bridge holds the same key; a new key from Govee switches the old one off, so it goes to both. Unset: the Lights page says the lights aren't connected. |
| `HEARTH_LIGHTS_MOCK` | Lights | Local dev only: nine pretend lights (one on a plug) that keep changes in memory. Ignored in production. |

## Calendar (Phase 1)

The Calendar view reads the family Google calendars and renders a month grid
(week view is a secondary toggle). Google Calendar is the system of record; as of
Phase 1.5 Hearth is a **read + write** client — it can **create, edit, and
delete** events (including ones made on a phone), with one carve-out: **recurring
events are read-only on the wall** and refuse edits with "Edit repeating events on
your phone" (spec D2, amended).

The model is **per-member calendars**: each person owns a Google calendar, and
**assignment decides where an event lives** — there is no "which calendar"
picker. A whole-family event is one event on the shared family calendar; an event
assigned to a subset of people fans out one copy per assignee's own calendar
plus one on the family calendar, so the family calendar has every Hearth event
(all linked by a `hearthGroupId`), and the wall de-dupes those copies back into
one banded chip (spec D3).

Event color comes from the assigned members, falling back to the owning
calendar's member for untagged events. One member fills the chip solid; two or
three render as hard-edged color bands; four or more collapse to a single
"everyone" treatment; an untagged family-calendar event reads "everyone" too.
Member colors are customizable in Settings (spec D12). Hearth's own metadata
(`hearthGroupId`, `hearthMembers`, a countdown flag, `hearthOwner`) rides along in
the event's `extendedProperties.private`, invisible in Google's own UI. The chip
row across the top filters the grid to one member. Tapping an empty day (or the
floating **+**) opens the Add / Edit Event panel: assign who it concerns (which
decides the calendars), set repeat / reminder / countdown, and it's written
straight to Google. Tapping an existing non-recurring event reopens the same panel
to edit or delete it.

Configuration is two variables: `MEMBERS` (the ordered people, each with their own
`calendarId`) and `FAMILY_CALENDAR_ID` (the shared calendar). There is no longer a
`CALENDAR_MAP`. See [`.env.example`](.env.example).

On a wide screen the month fills the frame; a phone gets the month as a compact
grid of dots with the tapped day's events listed beneath and a floating add
button. The event form uses the phone's own date and time pickers; on the wall
it steps dates and times with large buttons and types with the in-app keyboard.

**One-time manual setup** (per [`docs/plans/prompts.md`](docs/plans/prompts.md)
Phase 1, done by an operator — it needs real Google credentials):

1. Create a dedicated household Google account.
2. From each family member's account, share their calendar — and the shared
   family calendar — into the household account with **write** access ("Make
   changes to events"), since the wall now creates, edits, and deletes.
3. In Google Cloud Console: create a project, enable the Calendar API, create
   OAuth credentials, and run the consent flow **once** as the household account
   with the `calendar.events` (read-write) scope to capture a refresh token.
4. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`,
   `MEMBERS`, and `FAMILY_CALENDAR_ID` (see [`.env.example`](.env.example)) as
   Railway service variables.

Until those are set the view degrades calmly to an empty grid — no error, no
crash (spec §6.2).

**How it reads:** `GET /api/calendar?start=&end=` fetches events across every
member calendar plus the family calendar via Google's `events.list`. Recurring
events are expanded
server-side (`singleEvents=true`); polls are incremental using a `syncToken`
held in process memory (a `410 Gone` discards the token and re-syncs). The
client polls every 60 seconds through the shared stale-data hook and returns to
the current month, unfiltered, after five idle minutes. The refresh token is
read only in the route handler and never reaches the browser.

**Local UI without Google:** set `HEARTH_CALENDAR_MOCK=1` in `.env.local` to
serve deterministic synthetic events, so the grid, filters, day panel, and week
view can be exercised offline. It is ignored in production builds even if set,
so it can never reach the wall.

## Clean & Chores (Phase 2)

One destination (**Chores**) with two modes built from one Tada! integration,
with deliberately different philosophies (spec §4.2–4.3, D4/D5). Today shows
both in compact form: the kids' lists, and the one next cleaning task.

- **Cleaning** is Maryann's guided cleaning session. A room picker scopes it; below,
  Tada! surfaces the single highest-decay task **one at a time** — large and
  alone, with a big complete target. Completing it cross-fades in the next task.
  There is **no queue, no backlog, no remaining count, no "up next"** — that
  restraint is the whole point (D4): the focus session is the *anti-list*, and
  showing the quantity of undone work would rebuild the paralysis Tada! exists to
  prevent. Beside it, **done-today** celebrates completions as they land, with
  **no total, denominator, or progress bar**. When nothing is due, it rests on a
  calm "all caught up," never a reproach.
- **Kids** is the kids' checklist — one column per kid in their member color,
  each chore a row with a large tap target. The asymmetry with Clean is
  intentional: kids have a tracking problem, not a paralysis one, so their
  surface *is* a list they can check off. No streaks, badges, or stars — Tada!
  owns reward state and this screen neither renders nor summarizes it.

Both surfaces **write**. Completing a task posts to Tada! attributed to the
acting member (Maryann for Clean, the column's kid for Chores) with
`source="hearth"`; a mis-tap can be undone from the just-completed row within the
day (Q5). Hearth never computes decay or ranks anything — Tada! picks the task,
Hearth renders the result and writes the completion. Nothing in either view
exposes a decay score, dirtiness ratio, priority number, streak, or badge.

**Local UI without Tada!:** set `HEARTH_TASKS_MOCK=1` in `.env.local` to serve
deterministic synthetic tasks, rooms, and chores — the session advances, done-
today fills, and undo reverses, all in dev-server memory. Ignored in production.

**Upstream setup:** the real integration needs device-scoped Tada! endpoints
(and a completion `source` of `hearth`) that the current Tada! backend does not
yet expose — a static device token, an acting-member override, a single
next-task-by-room read, and a per-kid chores read. Those are specified precisely
in [`docs/tada-integration-requirements.md`](docs/tada-integration-requirements.md).
Without them, the chores cards show a calm "Tada! isn't connected" (spec §6.2),
and local development runs on `HEARTH_TASKS_MOCK=1`.

## Amazon list

"Penelope, add dishwasher pods to the Amazon cart" puts them on the Amazon list
in Kitchen, under the shopping list. Hearth isn't signed in to Amazon and can't
reach its cart, so on a phone each thing has a button that opens it in Amazon,
where a person adds it. The first time, "Find on Amazon" searches for it; paste
the product's link (Share, then Copy) under "Set product" and that name
opens the same product from then on. "Done" takes a thing off the list.

**Into the cart by itself.** An iPhone shortcut can text the list to Amazon's
Alexa Shopping, which adds the things to the cart of the Amazon account that
phone is connected to. It buys nothing. In Shortcuts: *Get Contents of URL*
(`https://<hearth>/api/amazon/outbox`, method POST, header `Authorization` =
`Bearer <key>`), *Get Dictionary Value* `text`, *If* it has any value, *Send
Message* to Alexa Shopping. Run it by tapping, or from an automation. What a
parent asks Penelope for goes with the next text; anyone else's waits for "OK,
add it" in Kitchen. The key's digest is `HEARTH_AMAZON_TOKEN_SHA256`.

Routes: `GET`/`POST /api/amazon`, `POST`/`PUT`/`DELETE /api/amazon/items/[id]`,
`POST /api/amazon/outbox` (the shortcut's own key). Stored
in `amazon.json` in the data directory.

## Shopping (Phase 4)

The household's Enchanted Spoon shopping list, grouped by Enchanted Spoon's
categories (A→Z, "Other" last), showing what's still needed. The field across the
top adds an item: on the wall it opens the in-app keyboard, which stays up after
each add so several items go in one after another (Done closes it); on a PC it's
a real input and Enter adds. The new row is highlighted and a line confirms what
happened.

Hearth sends only the name. Enchanted Spoon decides the rest: it files the item
under the category the household's recipes use for that ingredient ("milk" →
Dairy, "Other" when unknown), skips it when it's already needed ("Milk is already
on the list."), and moves a checked-off match back to "need" ("Coffee is back on
the list."). Items land as manual items, quantity 1, exactly like a quick add in
the app. Checking off, editing, removing and the Tada! supplies shelf are not
built yet.

Routes: `GET /api/shopping` and `POST /api/shopping/items` (both `requireDevice()`
first), forwarding to Enchanted Spoon's `/api/hearth/shopping` and
`/api/hearth/shopping/items`. Contract: `docs/enchanted-spoon-integration.md`.

## Allowance and Greenlight

> **2026-12-08: no screen shows allowance any more.** The card on a kid's page
> and the panel in Settings were removed (fidgets took the card's place). The
> server side described below is still there (the routes, the file, the
> connector's two tools) and nothing on a screen reads it. Taking that out too
> is a separate decision that has not been made.

The kids' money lives on Greenlight. The goal was for each kid to see what they
have without opening the Greenlight app. **Greenlight offers no supported way
for a household to read balances** (checked 2026-11-20):

- No consumer API, developer portal, personal token, webhook or scheduled
  export. Its APIs are for enterprise partners (banks, credit unions, employers).
- It is not a listed institution on Plaid; Greenlight uses Plaid only inbound, to
  link the funding bank. Monarch's connection list has no Greenlight entry.
- Balance views are the app, on-demand statements, and Greenlight's own Family
  Hub display, whose web experience "is only accessible from a physical Hub
  device".
- Its device terms forbid scraping and automated extraction, so Hearth uses no
  private endpoints and never asks for a Greenlight login.
- The US open-banking rule (CFPB §1033) that could one day require a data
  interface is stayed and being rewritten.

So Hearth shows a **parent-entered amount** instead, and never passes it off as
synced:

- **Parents** enter what the Greenlight app shows, in Settings → Allowance,
  behind a parent PIN (set there on first use; 5 wrong tries lock it for 15
  minutes). The ChatGPT connector can do the same (`set_allowance_balance`).
- **A kid** sees their own amount on Today under their own lens, always labeled
  "A parent entered this <date> · Not synced with Greenlight". A sibling's lens,
  an adult's lens and the shared family view get no amounts at all: the server
  returns a balance only to the kid it belongs to (`GET /api/allowance?viewer=`),
  and everything else needs the PIN. On a shared screen the amount stays covered
  until tapped.
- The lens is not a login, so a sibling who taps their brother's face on the wall
  can see his amount. The PIN is what actually protects changing it.

Storage is one small file (`allowance.json`: an amount, a date and an optional
note per kid, plus the hashed PIN) in `HEARTH_DATA_DIR`. No transactions, no
history, no arithmetic (spec D13). Each balance carries a `source` field
(`"manual"` is the only value), so a synced source, if one ever exists, would be
a separate, separately-labeled thing.

## Screens

The screen is a scene (a sky that follows the time of day on Home, and each
area's own color elsewhere) with colored tiles on it, and one bar at the bottom
for who's looking, the five destinations, any running timer, the countdown and
Ember's microphone (spec §7). The
layout has two forms: **wide** (900px and up: everything fits the frame and
panels scroll inside it) and **phone** (one scrolling column, a floating tab
bar). On a wide screen the root font size follows the viewport (a 1920×1080
wall gets a 20px rem, a 1280×720 panel 13.3px), so the wall keeps the same
proportions at any resolution; sizes throughout are `rem`. The type scale, the
scenes, the tile colors and the text tokens are in `src/app/globals.css`, with
a second set of values for the evening
theme. Tune them there, not in components. Member colors are defined there as
defaults (`--color-<slug>`), driven by `MEMBERS` and customizable in Settings
(spec D3/D12).

## The Office on Mitchell's page

Mitchell's business runs through Mission Control's Office on the home server,
which is reachable only on the private tailnet. Hearth never calls it. Mission
Control posts a small summary to Hearth about once a minute, and Hearth keeps
only the latest one, in memory (spec D14).

- **What is in it:** first names, job titles, who is working, away or
  unavailable, and two counts (questions and approvals waiting). No task names,
  no drafts, no client names, no messages. This is a family screen.
- **Turn it on:** on the home server run
  `scripts/backend.sh hearth-glance-token` in `mission-control`. It makes the
  key (kept there, never printed) and prints its SHA-256; set that as
  `HEARTH_OFFICE_TOKEN_SHA256` on Railway. No restart on either side.
- **Turn it off:** delete `~/.local/share/mission-control/hearth-glance-token`
  on the home server, or remove the variable on Railway.
- If no summary has arrived for five minutes the tile says "as of" its time
  instead of looking current.

## Packages on Mitchell's page

The home server reads shipping emails in Mitchell's personal Gmail and posts a
small list to Hearth every five minutes; Hearth keeps only the latest, in
memory (spec D19). The reader is `home-server/packages/` (its README has the
setup and the parsing).

- **What is in it:** for each package the carrier, the status (ordered, on the
  way, out for delivery, running late, delivered) and the expected day. No item
  names, tracking numbers or addresses: the wall is the family's and a package
  may be a gift. The store's name only if the reader's config says
  `show_store` (off).
- **Which mail:** only the account in the reader's config. Mail to or from the
  addresses in its `exclude_addresses` (the business address) is never read.
- **Turn it on:** `home-server/packages/packages auth` (sign in once),
  `packages token` (prints the digest for `HEARTH_PACKAGES_TOKEN_SHA256` on
  Railway), then `./install.sh` there. The tile appears on Mitchell's page once
  the variable is set.
- **Turn it off:** remove the variable on Railway (the tile goes away), or
  `systemctl --user disable --now hearth-packages.timer` on the home server.
- A delivered package stays a day. With no post for 30 minutes the tile says
  the list may be out of date.

## Ember (the voice assistant)

Ember is Hearth's voice: a microphone button in the bar on every screen. It has
two halves. **The hub** is in Hearth (this repo): it takes a recording from a
screen, hands it to the bridge, and streams the answer back to the screen as it
is spoken. **The bridge** runs on the home server, where the speech recognition,
the assistant and the voice are; it keeps a connection open to Hearth, so the
home server is never opened to the internet. The contract between them is
[`docs/ember.md`](docs/ember.md).

- **What it can do:** everything the wall can (calendar, chores and cleaning,
  dinner and recipes, the shopping list, the school day, the weather), timers
  and alarms, the lights, and looking things up on the web. It cannot see the
  allowance, anyone's email, or anything outside that list.
- **Timers and alarms** are kept by Hearth, so every screen shows the same ones:
  a chip in the bar while one runs, and a full-screen "Time's up" with a chime
  when it rings (tap Stop on any screen). They survive a restart.
- **Listening for its name** is the puck's job (the home server listens to
  it). No screen listens for her name: a screen listens after a tap on the
  microphone.
- **Turn it on:** install the bridge on the home server
  ([`ember-bridge/README.md`](ember-bridge/README.md)); its `token` command
  prints a digest. Set `HEARTH_EMBER_BRIDGE_SHA256` on Railway to that. Until
  then no screen shows a microphone. With the variable set and the bridge not
  running, the microphone is greyed and says Ember is out.
- **The lights** need a Govee API key in the bridge's config (`govee_api_key`).
  Without one Ember says the lights aren't set up. The wall's Lights page uses
  the same key from `GOVEE_API_KEY` (see Lights).
- **Turn it off:** remove the variable. The bridge's routes then answer 404 and
  the microphone leaves every screen; timers keep working.
- A phone or laptop can also type to Ember in the panel; the wall cannot (it has
  no keyboard for it).

`npm run test:ember` runs the hub end to end with a stand-in bridge.

## Lights (Govee)

The Lights tab in the wall's dock (after Kitchen) opens the Lights page
(`/lights`; phones have no tab for it, the address works on any paired device). One tile per room:
a room is the lights' names without their numbers, so "Master Bedroom 1" to
"Master Bedroom 3" are one tile. Name lights in the Govee Home app to make
rooms. Each tile switches and dims its whole room and sets a white or a color;
a room with several lights lists them, and tapping one opens it on its own.
All on / All off are at the top. A light Govee can't reach shows as offline.

Lights on a Govee smart plug count too, when the plug's name says they are
lights ("Christmas Lights", "Desk Lamp"); any other plug is left alone. They
only switch on and off, so in their room's tile they are a row with a switch.
A light whose name doesn't say its room gets its room from `LIGHT_ROOMS` in
`src/lib/govee/types.ts` (the Christmas lights are in the living room); the
bridge's `govee.py` has the same table, so change both.

- **Turn it on:** set `GOVEE_API_KEY` on Railway (the same key as the bridge's
  `govee_api_key`).
- Hearth talks to Govee's developer API itself (`src/lib/govee/`); it doesn't go
  through the home server, so the page works with the bridge down. It keeps the
  device list 10 minutes (1 minute while a Lights page is open) and each
  light's state 20 seconds, and the page polls every 30 seconds only while it
  is on screen: Govee's limits are per account and Ember spends from the same
  account.
- **A new light:** add it in the Govee Home app and give it its room's name
  ("Kitchen 2"; a smart plug needs "light" or "lamp" in its name). It shows on
  an open Lights page in about a minute, and everywhere within ten, with
  nothing to do in Hearth. Removing or renaming one works the same way.
- The ChatGPT connector has no light tools (Ember has its own, in the bridge).

## Music (Spotify)

"Ember, play some jazz", "play Bohemian Rhapsody by Queen", "pause", "turn it
up", "what song is this?", "move the music to the kitchen". Hearth looks the
music up on Spotify and asks Spotify to play it on a **speaker**: any Spotify
Connect device the account can see at that moment (a smart speaker, a TV, a
phone or computer with Spotify open, or a Hearth screen with "Play music on
this screen" on). While something is playing, a button in the bar opens the
cover, pause, skip, volume and the speakers, for when the room is too loud to
be heard.

**Know this first.** Spotify's Developer Policy (section III.3) says not to
build an assistant that lets a person control Spotify with their voice, and it
makes no exception for private or household use. Mitchell was shown the rule
and chose to build this for the family anyway (2026-12-08). The realistic
consequence is Spotify switching the developer app off: music then stops
working and nothing else in Hearth is affected. To keep it small, the music
tools are Ember's only (the ChatGPT connector has none), Hearth asks Spotify
only for playback permissions, and songs marked explicit are skipped.

Set it up once:

1. At developer.spotify.com, Dashboard, create an app. Give it this Redirect
   URI, exactly: `https://hearth-production-e964.up.railway.app/api/music/callback`.
   Tick "Web API" and "Web Playback SDK". The account that owns the app needs
   Spotify Premium. If the family's Spotify account is a different one, add it
   under the app's User Management (up to five people).
2. Put the app's Client ID and Client secret on Railway as `SPOTIFY_CLIENT_ID`
   and `SPOTIFY_CLIENT_SECRET`.
3. On a phone or computer, open Hearth, Settings, Setup, **Connect Spotify**
   (in Connected apps),
   and sign in with the family's account. (The wall has no keyboard for
   Spotify's sign-in page.)
4. In Settings → Sound & music, pick the **usual speaker**: where music goes when nobody
   names one. Without one, Hearth uses the speaker music is already on, or
   asks which. To make it the wall tablet itself, see the next part.

**The wall tablet as the speaker.** On the tablet (after step 3 was done on any
device): Settings → This screen, turn on **Play music on this screen**. The tablet
then registers with Spotify as "Hearth Wall", and on a wall screen that switch
also makes it the usual speaker. From then on "Ember, play some jazz" plays out
of the tablet. What can get in the way:

- **The browser can't play protected music.** The tile says so in words.
  Spotify lists Chrome on Android as supported, so a tablet running Hearth in
  Chrome (or installed from Chrome to the home screen) should work as it is. A
  kiosk browser usually has it switched off: in Fully Kiosk Browser it is
  Advanced Web Settings, "Enable DRM protected content (experimental)"; turn it
  on and reload. If it still can't, install the Spotify app on the tablet, open
  it once, and choose the tablet as the usual speaker in step 4 instead.
- **The browser wants a touch first.** After every page load a browser holds
  sound back until the page has been touched once. Hearth then shows "Touch the
  screen so the music can play" at the top, and any touch starts the music.
  Fully Kiosk's "Autoplay Audio" setting only covers plain audio tags, so don't
  count on it for this.
- **Ember talking over a song.** While Ember listens or answers, a song playing
  on that screen drops to a fifth of its volume and comes back after.
- None of this has been run on the real tablet yet: only in desktop Chrome with
  Spotify's player faked.

Things to know:

- **Spotify ends the sign-in after about six months**, whatever happens in
  between. Settings shows the date; connect again before it. If Spotify
  withdraws it earlier, Settings says it needs connecting and Ember says so.
- **Any Hearth screen can be a speaker** the same way ("Play music on this
  screen", per device, off by default): a phone or laptop shows up as "Hearth
  Phone" or "Hearth Screen" and offers "Make this the usual speaker" rather
  than taking it. A screen is only a speaker while Hearth is open on it.
- **Explicit songs** asked for by name are skipped unless
  `HEARTH_MUSIC_EXPLICIT=1`. Albums, artists and playlists play as Spotify has
  them: the account's own "Allow explicit content" switch is the full control.
- The Home Assistant Voice puck cannot be a Spotify speaker (Spotify doesn't
  know it). Ask it for music and the music plays on the usual speaker.
- **Turn it off:** remove the two variables, or Disconnect in Settings → Setup.

`npm run test:ember` covers music end to end against `scripts/fake-spotify.mjs`
(the sign-in, renewed and withdrawn tokens, speakers, play, controls, refusals).

## Deploy (Railway)

One service in the existing Railway project, pointed at this repo,
single-branch auto-deploy. It builds from the `Dockerfile` and health-checks
`/health`; both are set in the Railway service's settings (there is no
`railway.json` any more: Railway stops reading config files on 2026-12-01). Set
the environment variables above as service variables. No database. A volume mounted at `HEARTH_DATA_DIR` (`/data`) holds
Hearth's own two files (colors and allowance). Railway mounts volumes owned by
root, so the container's entrypoint (`scripts/docker-entrypoint.sh`) hands that
directory to the app user and then drops to it; the server never runs as root.

## Kiosk / hardware (Phase 5)

Hardware comes last and only if the two-week trial earns it. **Never wipe or
flash the Skylight** — no public firmware images exist and a failed flash is an
unrecoverable brick. The launcher is *disabled*, not removed. Reversal
commands, tested at least once, will live here when Phase 5 runs:

```bash
adb shell pm enable com.skylight
adb shell pm enable skylight.watchdog
adb shell cmd package set-home-activity com.skylight/.MainActivity
```
