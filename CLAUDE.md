@AGENTS.md

# Hearth

The family hub: the wall display in the living room and everyone's phone, from
one address. A client, not a store: it reads and writes Google Calendar, Tada!,
Tandem and Enchanted Spoon through its own route handlers. The only things it
stores itself are the family colors, the town the weather is for, the
parent-entered allowance amounts, the Amazon list and the family photos Home shows (see Storage). Weather comes
from Open-Meteo (free, no key). README.md is the operator guide;
`docs/app-spec.md` holds the decisions (D1–D20) and phase status;
`docs/enchanted-spoon-integration.md` and `docs/tada-integration-requirements.md`
are the upstream contracts.

## Commands (Windows Node; WSL has none)

Run from PowerShell, or from WSL as
`powershell.exe -NoProfile -Command "Set-Location 'D:\Dev\hearth'; <cmd>"`.

- `npm install --no-audit --no-fund`: install. Not `npm ci`: the Windows-made
  lockfile lacks the Linux/wasm optional deps, so `ci` fails its sync check (the
  Dockerfile uses `install` for the same reason). Revert the `package-lock.json`
  churn it leaves unless you meant to change dependencies.
- `npm run build`: production build. Runs `check:auth` and `check:mcp` first
  (prebuild), then Next's type check. This is the main gate.
- `npm run check:auth`: fails if a `(protected)` page doesn't call
  `requireAuthorizedPage()` first, or a route handler doesn't open with
  `requireDevice()` (`requireMcpAccess()` for `/api/mcp`; public routes are the
  explicit list in `scripts/check-route-guards.mjs`), or a route file has no
  handler the check recognises (written another way, it used to pass unread).
  An entry there may name a guard per method (`/api/office/notifications`:
  POST takes the Office token, GET the device cookie).
- `npm run check:mcp`: fails if a route method under `src/app/api` has no MCP
  tool (`routes` in `src/lib/mcp/tools.ts`) and isn't in `UNCOVERED_ROUTES`.
- `npm run test:home-base`: the Home Base feed end to end (:3918, mocks plus a fake
  Homeroom/Every Cent in the test process, ~1 minute). Don't run it alongside
  `test:mcp`: two `next dev`s can't share `.next`.
- `npm run test:mcp`: the connector suite. Starts `next dev` on :3917 with every
  mock on and runs the connector end to end (OAuth discovery, DCR, consent,
  tokens, refresh, revoke, MCP tool calls) plus the wall routes, including the
  allowance PIN rules. Uses a throwaway `HEARTH_DATA_DIR`. ~1 minute.
- `npm run test:ember`: Ember's hub end to end (:3919, this script plays the
  bridge; ~1.5 minutes), and music against `scripts/fake-spotify.mjs` (:3991,
  started by the script). Same rule: not alongside the other two suites.
- `npm run test:lights`: the lights' read speed, and a light added, removed
  or renamed in the Govee app, against a slow fake Govee served by the script
  (:3920, fake on :3993; ~1.5 minutes, most of it waiting out the state cache
  and the list's minute). Same rule: not alongside the other suites.
- In a worktree, `npm install --no-audit --no-fund` there: Turbopack refuses
  a `node_modules` that links to the main checkout's (symlink or junction,
  "points out of the filesystem root").
- `npm run test:wall-sw`: the wall's page-load guard (`public/wall-sw.js`) in a
  stand-in worker scope; no server, a second or two.
- `npm run lint`: clean (0 errors) as of 2026-11-20; keep it that
  way. The rules that bite: no `setState` straight in an effect body (use
  `useMounted()`/`usePref()` from `src/lib/prefs.ts`, which read through
  `useSyncExternalStore`, or do the update in a callback such as `useUpstream`'s
  `onData`), no refs written during render (assign in `useLayoutEffect`), and no
  `Date.now()` in render (use `useClock()`/`useNow()` from `src/hooks/useNow.ts`).
- `npx tsc --noEmit` alone reports `RouteContext` missing; that type is generated
  by `next build`/`next dev`, so use the build.
- Local dev: `npx next dev -p <port>` with `HEARTH_DEVICE_TOKEN` set, then open
  `/setup?token=<token>` once. Process env overrides `.env.local`. Mock flags:
  `HEARTH_CALENDAR_MOCK`, `HEARTH_TASKS_MOCK`, `HEARTH_MEALS_MOCK` (meals and
  shopping), `HEARTH_SCHEDULE_MOCK`, `HEARTH_WEATHER_MOCK`, `HEARTH_OFFICE_MOCK`,
  all ignored in production. The mocks keep
  no server-side store: a mock-created event can't be edited ("no longer
  exists"); edit one of the mock feed's own events instead.
- A production build run locally (`npx next start`) ignores the mocks, so with
  no upstream credentials every card shows its "isn't connected" state: the
  quick way to see those.
- Browser checks: headless Chrome via the `headless-browser-test` skill at
  1280×719 (the real wall: its 1920×1080 panel runs at 1.5 pixels per CSS pixel),
  1920×1080 and 390×844. A grid column holding `truncate` text needs
  `minmax(0,…)`: a plain `1fr` grows to the whole line (the schedules sheet,
  2026-12-31), so try it with long real data. To see the wall's behavior (in-app keyboard, idle
  return, covered allowance) in a desktop browser, set
  `localStorage["hearth.device"]="wall"`; `hearth.theme` is `light`/`dark`,
  `hearth.lens` a member key, `hearth.screenOff` `"HH:MM-HH:MM"`,
  `hearth.speakerAwake` `off` to stop the keep-awake sound. For Ember, launch Chrome with
  `--use-fake-ui-for-media-stream --use-fake-device-for-media-stream
  --use-file-for-fake-audio-capture=<wav>` and run a stand-in bridge against the
  dev server (set `HEARTH_EMBER_BRIDGE_SHA256` to its token's digest).
- A Windows `next dev` is not reachable from WSL's `curl localhost`; check it
  with Windows tools (`powershell.exe`, Windows Node).

## Layout

- Destinations are `NAV` in `src/lib/config.ts` (Today `/`, Calendar, School,
  Chores, Kitchen; exactly five, because the same list is the phone's tab bar)
  plus Settings. The old addresses redirect in `next.config.ts`. The frame is
  `src/components/app/AppShell.tsx`: the scene, the page, and one bottom bar
  (people/lens, the dock, the countdown, the microphone, a kid's fidgets,
  Settings, the lights) on a wide screen; a top line and a floating tab bar on
  a phone. There is no rail and no header. The bar is full: while a timer's
  chip shows, the countdown drops its name and smallest units (`compact`) and
  a phone's top line drops the date. Anything new in the bar has to take its
  room from something (the fidgets button's came from the lights pill becoming
  a circle, 2026-12-14). The people strip keeps one width whoever is chosen
  (every name stacked invisibly in the chosen chip), so the dock never moves.
  Avatars show two letters where first names start alike ("Ma", "Mi"),
  worked out once in `Household.tsx` (`initialsFor`), not by callers.
  `Backdrop.tsx` picks the scene (time of day on Home, the person's color on
  Home under a lens (`.scene-person`), the area's color elsewhere). Home ("Today" in `NAV`) is `src/components/home/HomeView.tsx`.
- `src/app/(protected)/<view>/page.tsx`: one per destination; each awaits
  `requireAuthorizedPage()` first and renders a client view from
  `src/components/<area>/`. A server page can't hand a lucide icon (or any
  function) to a client component: put the icon-bearing markup in a client
  component (see `SettingsView`).
- Settings is four groups (`SECTIONS` in `SettingsView.tsx`, 2026-12-14
  after Mitchell's review of the wall's Settings; five on 2026-12-13, eleven
  cards in one book before): People (one row per person: Color, Face, Voice,
  a check or Teach, Forget behind the row's "…" sheet; `PeopleSettings.tsx`),
  This screen (per-device day-to-day: appearance, off hours, the face switch,
  "Play music on this screen"; must fit one wall page), Sound & music (room
  volume, usual speaker) and Setup (Connected apps as the one status list
  incl. Penelope, Spotify, Govee; weather, photos, "This screen is", speaker
  awake, camera check). A list on the left on wide, a row of buttons on a
  phone. A link opens a group with `?s=<key>` (`people`, `screen`, `sound`,
  `setup`; the old `home`/`apps`/`screens`/`penelope` are `ALIASES`), and
  `?music=` (back from Spotify) opens Sound & music; picking a group on the
  page is React state and never touches the address. Don't write it back with
  `history.replaceState`: that plus the `router.refresh()` a color save does
  left the router out of step, and every later tap on Settings did nothing
  until a reload (2026-12-14, Mitchell via Penelope). A new settings card goes
  in the group it belongs to, not a new group. Copy rule: at most one helper
  line per control, saying what it does; longer text only in the state it
  explains; how things work goes in the README's Settings section. On the
  chosen wall (`useChosenWall`), changing "This screen is" asks first.
- `src/app/api/**/route.ts`: every handler calls `requireDevice()` as its first
  statement (except the connector's, below). There is deliberately no middleware
  (README → Security). Handlers are thin: the rules live in
  `src/lib/<area>/actions.ts` (calendar, tada, spoon, tandem, allowance),
  returning an `ActionResult` (`src/lib/action.ts`) that both the route and the
  MCP tool use. Put new logic in an action, not the route.
- State that must be one per process goes on `globalThis`, never in a
  module-level `let`: the build gives `src/instrumentation.ts` (the light
  schedules' loop) its own copy of every module it imports, so a module-level
  write queue or cache there is a second one (found 2026-12-13 in
  `govee/schedules.ts` and `settings/dataDir.ts`).
- `src/lib/<upstream>/`: `client.ts` (server-only HTTP + snake→camel
  normalization), `config.ts` (env checks), `mock.ts` (dev data), `types.ts`
  (shared with client views). Upstream tokens never reach the browser. Every
  upstream fetch carries `AbortSignal.timeout` (12 s; Google reads 10 s and
  writes 20 s; weather two tries of 4 s): a hung upstream otherwise holds the
  route open until the browser gives up.
- Calendar reads: a calendar that fails to read is served from its last good
  copy and reported (`getEventsWithStatus`); `getEvents` throws only when every
  calendar failed AND there is nothing in memory or the freshest copy is over
  five minutes old (`HELD_COPY_MAX_MS`, 2026-12-13: with Google down for hours
  the wall went on answering 200 from the last sync and nothing said so). A
  copy's age is the store's `readAt`; `lastSyncAt` is only the sync throttle
  (a write sets it to 0). Date-only bounds and all-day events are
  HOUSEHOLD-zone midnights (`boundary` in the calendar route, `overlaps` in
  `google/calendar.ts`); Railway's clock is UTC, which once moved an all-day
  event to the day before. `zonedWallToUtc` is two-pass: one pass put times
  on a clock-change Sunday an hour out (a 6:30 alarm at 7:30); a wall time in
  the skipped hour maps to the later one.
- An untagged event on a grown-up's own calendar whose title names a kid
  (first name, whole word) is painted, faced and lens-filtered as that kid's
  (`calendar/about.ts` → `aboutKeys`, 2026-12-14). Presentation only: edits
  start from the owner; Home Base and the connector still report the owner.
  The month grid draws `monthRows(anchor)` rows (4 to 6); `monthMatrix(anchor)`
  without `rows` is still six.
- Tandem has no canceled flag: `schoolTitle()` (`tandem/week.ts`) reads
  canceled and LiveLesson from the name and strips them; School and
  `SchoolDay` strike canceled classes through, and a kid's Right now skips them.
- Code that is handed real `{calendarId, eventId}` must look at
  `getSourceFields().hearthGroupId` and act on the GROUP when there is one:
  the connector's `list_events` gives out every copy's real ids, and editing
  or deleting one copy by them left the others behind (2026-12-13).
  `eventRepeats` is three-valued: only `false` lets `delete_event` delete
  without `whole_series`; `null` (couldn't check) answers 502 and deletes
  nothing. Deleting a group no calendar holds is a 404 (the wall's `remove`
  treats that as done). In the mock, event ids `mock-series` (repeats) and
  `mock-unreachable` (throws) are reserved for the tests.
- Log an upstream error with `forLog(err)` (`src/lib/action.ts`): a timeout is
  a DOMException, and printing one whole wrote ~35 lines per slow upstream.
- One hook per source in `src/hooks/useHub.ts` (chores, cleaning, meals,
  shopping, school) and `useCalendarEvents.ts`: polling plus the optimistic
  writes. Today's cards and the full pages use the SAME hooks, so add behavior
  there, not in a view. They poll with `useUpstream` (keeps last good data,
  stale after two failures, refetches when the page becomes visible; `onData`
  is where optimistic state is retired). Its data is tagged with the
  `cacheKey` it was fetched under and is only returned under that key
  (2026-12-13: the next month was drawn from this month's events, and a
  cleaning room's Done completed another room's task). A hook whose key
  changes passes `keepPrevious` and gets `isPrevious` while the new key
  loads: the calendar and the cleaning session expose it as `switching` (the
  view fades, Done is off), School fades by the payload's own week. A first
  load that fails is tried again after 5 s (`FIRST_RETRY_MS`).
- `src/components/ui/`: the shared pieces. `Tile` (tones: glass, ocean, sun,
  grape, leaf, paper) with `SourceGate` (the loading / not connected / can't
  reach states every source shares), `Sheet` (the one overlay, always paper:
  bottom sheet on a phone, centered on a wide screen; it portals itself to
  `<body>` since 2026-12-13, so a caller inside a tile or a Pager needn't;
  `SheetBody`'s `className` is the outer box, `contentClassName` the
  children's box, which follows the Pager's block-layout rule),
  `Button`/`Segmented`/`Toggle` (`Toggle` is one fixed blue, `#3f5bff`,
  everywhere, never `accent`, which is white on a tile), `Avatar`, `Page`, `Keypad`.
- The Chores page (redesigned 2026-12-13, Mitchell via Penelope: "boring and plain"):
  each kid is a card in their member color (`KidChoreBoard`: picture tiles to tap,
  a ring that fills, a cheer with confetti when all are done); Home keeps the
  slim `KidChoreList`. Cleaning is an ocean tile with room pills. Pictures are
  guessed from names (`tasks/choreIcons.ts`; Tada! sends no icon), rendered
  through `NameIcon` (`createElement`, or the static-components lint fails).
  "Vibrant and fun" pass the same day (Mitchell's follow-up): `tasks/fun.tsx`
  holds the candy colors (`toneMap` hands them out in turn over a sorted list,
  so a list gets an even rainbow and a chore keeps its color; a plain hash gave
  one kid four orange tiles), the `Burst` and `CheerPop` on a fresh check
  (`showUndo`), and `FunBubbles` behind a card; the CSS is the `burst-bit`,
  `cheer-pop`, `fun-bubble`, `fun-wiggle`, `candy-press` block in
  `globals.css`. Decoration only.
  Spec D4/§4.3 still bind it: no stars or streaks, no count on the session.
- **The Amazon list** (spec D20, 2026-12-30, Mitchell asked for "our Amazon cart"):
  Hearth's own (`amazon.json`, `src/lib/amazon/`, `useAmazonList`, `AmazonTile`
  under Kitchen's shopping list, only while it holds something). Names →
  product links are remembered by `keyOf(name)`. Nothing talks to Amazon: a
  plain headless browser gets its bot check, and `/gp/aws/cart/add.html` (the
  add-to-cart link) opened in the Amazon iPhone app showed an error page, so
  there is no "add all" button. The wall shows no Amazon links (a kiosk).
  **Into the cart by text** (same day): Mitchell's iPhone shortcut POSTs
  `/api/amazon/outbox` (`requireAmazonToken`) and texts the answer to Alexa
  Shopping (RCS, `alexa_shopping_vddv3rpz_agent@rbm.goog`, saved as a contact's
  email). Taking a text marks its things sent. `mayTextAmazon`: a parent's
  voice or the connector goes straight in; anyone else waits for "OK, add it".
  `texting` (and what Penelope promises) is true only while the phone has asked
  in the last 3 days.
- Kitchen's dinner plan takes "Cooked" and **Arrange** (2026-12-14, Maryann via
  Mitchell): each meal is dragged to its place (`ArrangeGrid`, pointer
  events, arrow keys too; the earlier/later buttons it had first confused
  him), `useMealPlan().moveTo` shows it at once and sends the visible order to
  `PUT /api/meals/order` 0.8 s after the last move (one sender at a time;
  Done and the idle reset send at once). Enchanted Spoon keeps unlisted
  (cooked) entries in their slots; an entry gone since the read is a 409 and
  the plan is shown again. Its planner never sets `scheduled_date`, so real
  meals all read "Up next" and the order is what Home calls tonight; the
  mock's dates travel with their meal. Spoon's side shipped first (its route
  must be live before Hearth's).
  `ArrangeGrid` keeps the tiles in one DOM order and places them with CSS
  `order`: letting React reorder the elements moved the dragged one in the DOM,
  which drops its pointer capture and ended the drag after one swap. A ring or
  shadow outside a tile is clipped by the Pager's `overflow: hidden` on wide;
  draw outlines inside (the arranging border is an inset `border-4` span).
- Recipe sheet on wide: one recipe at a time (a switch for sides),
  ingredients fixed on the left, only directions paged (`WideRecipes` in
  `MealCardPanel.tsx`). Units and category slugs are formatted in Hearth
  (`unitLabel`, `categoryLabel`). Only the first undated meal is tagged "Up
  next"; the button says "Mark cooked". Shopping check-off isn't built
  (Enchanted Spoon has no route for it); the list says to check off there.
- The lens ("who's looking") and the household are `useHousehold()`
  (`src/components/app/Household.tsx`); `src/lib/household.ts` maps each member
  to their Tada! id and Tandem lane. The lens is attribution, not auth.
- Per-device preferences (lens, theme, screen type) live in localStorage via
  `src/lib/prefs.ts`. `useDeviceClass()` returns `wall` (large, touch-only),
  `phone` or `personal`; only a wall uses the in-app `OnScreenKeyboard`
  (`useTouchWall()`), returns to Today when idle and dims at night
  (`src/components/app/ScreenKeepers.tsx`). That class is partly a guess (any
  large touch-only browser gets `wall`), right for layout and the keyboard.
  What only the household's one wall may do (speak a puck's answers, switch to
  whoever the camera sees, keep the Bluetooth speaker awake, take the tablet's
  volume levels) asks `useChosenWall()` / `isChosenWall()` instead: true only
  where `hearth.device` is STORED as `wall` (2026-12-13; a guessed wall
  answered for the puck out of its own speakers). The real wall has it stored
  (checked on the tablet that day); a reset tablet needs it set again.

## Personal pages (Home under a lens)

Rebuilt 2026-12-14 from Mitchell's review of the wall (spec §4.0): a lens used
to filter the family page and the face switch changed nothing visible.

- Under a lens the left column is `RightNow` (`src/components/home/`): the
  person's color (solid `background-color` + literal washes; `.paper` tokens
  on a light color, `.on-color` on a dark one), greeting, clock, ONE next
  thing on a white card, dinner as a slim row (kids: name only). The scene
  takes their color too. HomeView picks the rows per person; nothing new
  lives in a view (same hooks as the full pages).
- **Kids**: Right now = class now/next or "School's done" + tomorrow's first
  (`kidSchoolNext`), plus their next event. Main area: their `KidChoreBoard`
  and `SchoolDay` (whole day). No calendar tile on wide. **Fidgets** are
  `FidgetsButton` in the wide bar (kid lens only) opening `FidgetsFullScreen`;
  `FidgetTile` stays for phones. `src/lib/fidgets/` is the canvas engine
  ported from Drift (`D:\Dev\drift`), no React in it; the loop runs only
  while on screen. Sound is per device (`hearth.fidgetSound`), off by default.
- **Mitchell** (`member.office`, `HEARTH_OFFICE_MEMBER`, default `mitchell`):
  Right now = newest `attention`/`urgent` notification, else next event.
  Calendar + `NotificationsTile`, `WeatherTile days={2}` + `MusicTile` +
  `PackagesTile` (only once the packages feed is configured, D19). The
  Office tile is off his page (`OfficeTile.tsx` is unused, kept until the
  glance's fate is decided).
- **Maryann** (`member.cleans`): Right now = `TadaNext` (her task, Done, wins
  from Tada `GET /api/hearth/me` via `/api/tasks/wins`; D4: one task, only
  numbers that go up; a failed wins read shows no wins). Then calendar,
  `KidsToday` (one row per kid, ring, "6 of 11"; also the family view's
  Chores tile) and the shopping list. A minimum until she says what she wants.

## The Christmas theme (2026-12-19)

- Mitchell: "super fun and festive ... so that I can disable it after
  Christmas". Household-wide, not per device: `christmas: {on, season}` in
  `settings.json` (`setChristmas`/`getSeasonState` in `settings/store.ts`),
  rules in `src/lib/season/christmas.ts`: on by the dates Dec 1 to Jan 6
  unless Settings → Setup → Christmas chose for THIS season (the year its
  December is in), so an "off" after Christmas doesn't carry to next year.
  `GET/PUT /api/settings/season` (UNCOVERED_ROUTES); a PUT stamps `season` in
  the timers poll's `changed`.
- The protected layout reads it and `SeasonProvider` (`components/app/Season.tsx`)
  wraps AppShell in `<div class="contents" data-season="christmas">`; every
  look is CSS keyed on that attribute (the Christmas block at the end of
  `globals.css`: scenes, `.tile-sun`/`.tile-leaf`, a snow cap `::after` on
  colored tiles, the bar). Not on `<html>`, so portaled sheets stay plain.
  `ChristmasDecor` (fixed, `z-45`: over the page, under sheets and Penelope)
  is the snow, the garland and the sleigh, all transform/opacity only. The
  sleigh is drawn SVG on purpose: the reindeer emoji faces different ways per
  platform and flew backwards in Windows Chrome. `ChristmasCountdown` sits
  under the clock on Home and in a person's Right now.

- **Christmas Day** (2026-12-24, Mitchell: "even more spectacular and over the
  top ... switches at midnight"): on December 25 the wrapper also carries
  `data-xmas-day` and `components/app/ChristmasDay.tsx` adds the rest. Each
  screen turns by its own household clock (`useSeasonClock`, re-aimed at every
  minute; `useNow`'s interval can lag up to a minute after a sleep), so
  midnight needs no network, but the page must already be on a build that has
  it. The present (`z-48`) covers the screen until tapped; which one a screen
  opened is the pref `christmasPresent` (`presentId`: one from midnight, a
  fresh one from 5 AM, so a midnight peek doesn't use up the kids'). The wall
  is black at midnight (off hours to 6 AM) and is deliberately not woken. The
  jingle plays only from the unwrapping tap, never 10 PM to 5 AM. Preview:
  `/?christmas-day` (that page load only).
- Its cost on the real tablet (2026-12-24, 52 fps without): 46 fps all day, 31
  for the finale before the decorations were hidden behind it. Measured
  unseen: the layers injected over DevTools at `opacity: 0.01`. `useStruggling`
  drops the extras (`data-xmas-day="light"`) on a screen under 28 fps.

## The Office glance and notifications (spec D14)

- Mission Control PUSHES both: `POST /api/office/glance` about once a minute
  (`office/glance.py` there, decision 106) and `POST /api/office/notifications`
  (its whole current list, on every change and as a heartbeat), both guarded by
  `requireOfficeToken` (digests in `HEARTH_OFFICE_TOKEN_SHA256`, unset = 404).
  Hearth never calls Mission Control: it is tailnet-only.
- `src/lib/office/`: `parseGlance` and `parseNotifications`
  (`notifications.ts`) keep only the fields they know (`schema` must be 1;
  notifications `{id, title, body?, level, at}`, 20 at most, title 80, body
  160, one line) and the latest of each lives on `globalThis`, never on disk.
  Stale after five minutes without a push. Notification text is never logged
  (counts only).
- The glance has no free text: a new field is a spec amendment (D14), on both
  sides. Notifications are the only text from Mission Control, of the kinds
  its own config list allows; nothing else from it (inbox, sessions, drafts,
  messages, other workspaces) may reach Hearth. `GET /api/office/notifications`
  is device-only, in `UNCOVERED_ROUTES`, never a connector or Penelope tool,
  never in the Home Base feed; `NotificationsTile` carries `data-no-usage`.
- With the Office tile gone nothing shows the glance; retiring it is Mitchell's
  call (handoff Part 6).
- **Messages to say** (2026-12-18, D14 amendment): `POST /api/office/say`
  `{text}` with the same Office token (Mission Control's "say it on the wall"
  card). `sayOnWall` (`ember/actions.ts`) → `announceTurn` (`ember/hub.ts`): a
  relayed turn carrying `announce`, which the wall follows and the bridge says
  word for word (`Turn._announce`), never through Claude. One line, 300 chars,
  six a minute, 409 with no wall open; the text is never logged by Hearth.
- Key: `scripts/backend.sh hearth-glance-token` in mission-control prints the
  digest (the key stays in its data folder). `HEARTH_OFFICE_URL` (https) adds an
  "Open" link on personal devices only. `HEARTH_OFFICE_MOCK=1` serves a sample
  glance and notifications in development.

## Packages (spec D19, 2026-12-14)

- The home server reads shipping emails in Mitchell's personal Gmail and
  POSTs `/api/packages` every 5 min (`home-server/packages/`, stdlib Python,
  systemd user timer `hearth-packages`; its README has setup and parsing).
  Guard `requirePackagesToken` (`HEARTH_PACKAGES_TOKEN_SHA256`, unset = 404
  and no tile); GET is the device cookie. Both are `UNCOVERED_ROUTES`.
- `src/lib/packages/`: `parsePackages` keeps carrier, status, expected day(s),
  delivered time and an optional store (off on the reader by default); held
  on `globalThis`, stale after 30 min. No item names, tracking numbers or
  senders, ever: gifts, and Hearth is on a public host.
- `PackagesTile` sits in Mitchell's second row (weather, music, packages)
  only while `configured`; `data-no-usage` like Notifications.
- The business address is never scanned: it is in the reader's
  `exclude_addresses` config (not the repo), added to every Gmail query as
  `-to/-from/-cc/-deliveredto` and checked again per message.
- `home-server/` is everything in this repo that runs on the home server but
  isn't Penelope's bridge.

## Packages reader (home server, `home-server/packages/`)

- The home-server half of the Packages tile: stdlib Python in WSL (no venv), a systemd
  user timer (`hearth-packages.timer`, every 5 min, written by its `install.sh`) runs
  `packages run`: read shipping emails from Gmail (read-only sign-in, `packages auth`),
  push `{schema:1, generated_at, packages[]}` to `POST /api/packages` with a bearer key
  (`packages token` prints the digest for `HEARTH_PACKAGES_TOKEN_SHA256`). Its README has
  setup, the pushed fields and what the parser keeps and drops.
- Privacy is the design: no address in the repo (the account and `exclude_addresses`, the
  business mail Mitchell wants left out, live in `~/.config/hearth-packages/config.json`);
  logs are counts only; the cache holds hashed tracking/order numbers, never mail. Never
  push item names (gifts); `store` only with `show_store`.
- Precision over recall: when unsure an email is a shipping notice, `shipping.py` leaves it
  out. A store email needs an order or tracking number; personal mailboxes, food delivery
  and carrier look-alikes are dropped. Add a sender shape with a test in `tests/` first.
- Tests: `cd home-server/packages && python3 -m unittest discover -s tests` (~1 s). Every
  file under `home-server/` is LF (its `.gitattributes`); the folder is in `.dockerignore`.

## The screen's off hours

- `src/lib/screenSchedule.ts` (the `hearth.screenOff` pref, per device) and
  `ScreenSleep` in `ScreenKeepers.tsx`: a black cover (`z-[100]`),
  `<html data-screen="off">` pauses every animation, and `KioskGuards` lets go
  of the wake lock so the display's own sleep can take over. Fully Kiosk's
  `fully.turnScreenOff()` is deliberately NOT called (it was until
  2026-12-08): a panel that is off can't feel the touch that wakes it. Waking
  still calls `fully.turnScreenOn()`, but that is a no-op today: Fully's
  JavaScript interface (`websiteIntegration`) is off, so `window.fully` is
  undefined on the wall. So on the wall "off" is a black page on a lit panel
  unless Fully's own sleep settings do more.
- A touch wakes it for two minutes. Things that happen without a touch call
  `wakeScreen()` (a timer ringing, Ember answering to its name); one that
  comes before the black is up counts as use, like a touch. The black also
  waits for idle holds (`idleHoldLeft()`, each hold's own cap after the last
  use), so it doesn't come up over an answer or a recipe.
- It never goes dark under a hand. On 2026-12-08 Mitchell switched the schedule
  on at 10:30 PM, the default hours (10 PM to 6 AM) began at once and he could
  not wake the wall. Since then the black waits until the screen has gone
  untouched for two to three minutes (`usedAt` in `ScreenSleep`), wakes on a
  click or on a finger lifting (a long press never becomes a click), and says
  "Touch anywhere to wake it" for ten seconds each time it appears or the
  display comes back on (`.screen-hint`, the one animation that runs while
  off).
- A wall that is stuck dark can be woken from here: set a short timer with
  `POST /api/ember/timers` (device cookie, under `railway run`). A ringing
  timer calls `wakeScreen()` on every open screen.
- `useIdleHold(active, maxMs)` (`useIdleReset.ts`) is how something being read
  rather than touched (a recipe, the photo viewer, Ember talking) puts off every
  idle reset, the return to Today included.

## Ember (the voice assistant)

- Two halves, contract in `docs/ember.md`. The HUB is here: `src/lib/ember/`
  (`hub.ts` turns in memory on `globalThis`, `timers.ts`, `tools.ts`,
  `actions.ts`) and `src/app/api/ember/*`. The BRIDGE runs on headless-server
  and long-polls `GET /api/ember/bridge/next`; nothing calls the home server.
  Bridge routes use `requireEmberBridge` (`HEARTH_EMBER_BRIDGE_SHA256`, unset =
  404 and `status.configured` false, so no screen shows a microphone).
- A turn: screen `POST /api/ember/turns` (a 16 kHz WAV or `{text}`) → bridge
  takes it → bridge posts events (`heard`, `thinking`, `say`, `audio`, `done`,
  `error`, `ignored`) → screen reads them as SSE from
  `/api/ember/turns/{id}/stream`. The stream needs
  `cache-control: no-cache, no-transform`, or a proxy buffers it.
- **Who is speaking** (2026-12-09): Settings → People (Voice → Teach) records each
  person (sentences, then her name); the bridge keeps the clips and a voice
  fingerprint per person (`ember_bridge/voices.py`, sherpa-onnx + WeSpeaker,
  model fetched by `python -m ember_bridge voice-model`) and names the speaker
  of every spoken turn (`speaker` event; it outranks the lens and a puck's
  owner). Hearth keeps only counts, in memory (`/api/ember/bridge/voices`).
  The name clips are for the next puck wake-word training. Kids get a
  different Penelope from `prompt.py` (playful, simple words). Attribution,
  never auth. The voice routes are `UNCOVERED_ROUTES`: never a connector tool.
  Voice alone needs 0.50 and a 0.15 lead (`VoiceBook`, and the same defaults in
  `config.py`, which are the ones the running bridge uses: keep both in step); short questions ("who
  am I?") and the kids rarely get there, so `decide_speaker` (`turn.py`, wall
  turns and pucks alike) also asks the wall's camera (`FaceCheck.at_wall()`:
  who a watch look named in the last 10 s): the voice's best guess is named
  when the camera sees them too (≥ 0.30, 0.05 ahead), and the one person at
  the wall when the voice can't score or puts them within 0.10 of its best
  (2026-12-14, Mitchell: "who is this" failed). The camera alone never
  replaces a lens the screen sent. The note says how they were known.
- Ember's tools are the connector's `TOOLS` minus allowance and the reminder
  tools (`emberTools()`), run through `POST /api/ember/bridge/tools`, so the
  same allowlists hold. A tool that writes tells the screen which areas changed
  (`changed` event → `hearth:changed` on `window` → `useUpstream` refetches).
- Her voice is **Nora** (Mitchell, 2026-12-09): `voice` in the bridge's
  config.json, not the repo.
- Her name is **Penelope** (Ember until 2026-12-09, Maryann's choice); the
  code keeps the ember names. The name is `WAKE_WORD` in
  `src/lib/ember/types.ts` and again in `ember-bridge/ember_bridge/wake.py`
  (with the speech model's mishearings of it); change both together.
  Spotting it is the bridge's job (it transcribes what a listening screen sends
  and answers `ignored` unless it starts with the name); a turn made that way
  shows nothing on screen until `heard` arrives.
- Client: `src/lib/ember/client.ts` is a store OUTSIDE React (a turn owns a
  microphone, a stream and a speaker); `audio.ts` has the recorder (loudness
  endpointing, no model) and the PCM player; `src/components/ember/` draws it.
  `Microphone.open()` is single-flight: two callers once opened two streams
  into one recorder and the audio came out interleaved. A browser that refuses
  the microphone (`MicError.blocked`; a kiosk WebView does unless its app
  allows it) sets `micBlocked` in the store, only once the page has been
  touched, and Settings → Setup → Connected apps (Penelope row) then says a setting is in the way, not a missing tap.
  The microphone is let go when her panel closes (`releaseMic`, 2026-12-13:
  it stayed on after every answer until the page reloaded); code that needs it
  open holds a turn or `sampling`. A turn that said nothing (the music did it,
  a PASS, `ignored`) closes the panel at once. Nothing waits on sound without
  a limit: `SpeechPlayer.whenIdle()`, `unlock()` and `speakLocally()` are all
  bounded (a context that isn't running never ends what is queued, and the
  turn, the ducked music and the waiting puck hung on it).
- `Permissions-Policy` in `next.config.ts` allows `microphone=(self)`.
  No screen listens for her name itself (the per-screen "Listen for
  Penelope" switch was removed 2026-12-13, Mitchell: the puck does it); a
  screen listens after a tap. `armWake` in `client.ts` is the unused remnant.
- Timers (`timers.json` in the data dir) are Hearth's own and work without the
  bridge: `/api/ember/timers`, the connector's `set_timer`/`list_timers`/
  `cancel_timer`, `TimersProvider` in `AppShell` (one poll for the chip and the
  alarm), server time used for the countdown. Stop quiets the screen at once
  (`dismissed` in `Timers.tsx`) and the DELETE is retried for about two
  minutes (404 = already gone); it used to ring on under the finger while
  Hearth restarted. After a ring the timers are read again at 1, 2.5 and 5 s
  (`SETTLE_AT_MS`) to pick up the room's level coming back down.
- Ember must never get the account's claude.ai connectors, an API key, the
  allowance or the photos. Its tool set is closed: Hearth's tools, the lights,
  the TV (power, buttons, apps), web search, and `send_request` (2026-12-12), which only
  writes a request down for the request box below.
- **The TV** (2026-12-13, Mitchell: "a way for Penelope to control the tv"):
  `ember-bridge/ember_bridge/tv.py`, the living room VIZIO (VQM65C-1004,
  192.168.1.209) through its local SmartCast API: power, remote buttons, the
  family's apps, a Netflix title (deep link on a fresh start) and a YouTube
  video (cast to its Chromecast, signed out); the ember-bridge README says what
  each app can and can't do. Its input too (`tv_input`, 2026-12-21): names are
  read from the TV each time, so an input renamed on the TV needs no code. Quick
  commands for power, pause/play, volume, mute, "open <app>" and "switch the TV
  to Xbox / HDMI 2". The remote's arrows don't reach Netflix. Paired
  once with `python -m ember_bridge tv-pair <ip>` + `tv-pin <PIN>` (token in
  `tv.json` beside the bridge config, `tv_file`, with its MACs). Off, it
  leaves the network after ~17 s (Eco mode), so "on" is a Wake-on-LAN packet
  sent straight from WSL (it works through WSL's NAT). Never press power-on
  while it is still going to sleep (sound came back without a picture): wait
  for it to drop off, then wake it. Hearth itself has no TV route or page.
- The bridge is `ember-bridge/` (Python, runs in WSL on headless-server; its
  README has install, config and service). Not part of the Next app or the
  Docker image (`.dockerignore`), and every file in it is LF (its own
  `.gitattributes`). Venv `~/.local/share/hearth-ember/venv` (made with `uv`;
  WSL's python has no venv module), config `~/.config/hearth-ember/config.json`
  (the bridge token, model, voice, `govee_api_key`), unit `hearth-ember.service`
  (systemd user). Tests:
  `cd ember-bridge && ~/.local/share/hearth-ember/venv/bin/python -m pytest`
  (fakes, ~45 s); `EMBER_E2E=1 ... -m e2e` runs the real CLI, speech model and
  voice worker. `python -m ember_bridge token` makes a new token and prints only
  its digest for `HEARTH_EMBER_BRIDGE_SHA256`; `check` says what isn't ready.
- **Voice PE pucks (satellites).** One is live since 2026-12-11: `nabu`, the
  living room, 192.168.1.3, firmware `penelope-puck`. `docs/ember-satellite.md`
  is the plan, the sources and the arrival-day checklist. The bridge connects
  OUT to each puck (ESPHome native API, port 6053, `aioesphomeapi`) and is its
  voice assistant, with no Home Assistant: `ember_bridge/satellite.py` (the
  link and one run), `satellite_audio.py` (end of speech by loudness, the FLAC
  stream the puck fetches from `127.0.0.1:8455`, reached from the LAN through a
  Windows port proxy), `satellite_setup.py` (`python -m ember_bridge adopt
  <name>` gives a puck its key). Off unless the config lists `satellites`:
  nothing is imported (a test checks, in a fresh interpreter). Rules from the
  firmware: stock builds decode only FLAC and MP3; every run must end with
  `RUN_END`; a reply that stalls for 2 seconds is cut off, so the stream is
  padded with silence. A puck's turn never reaches the hub: its tool calls
  carry `turn_id: null`, it reads `GET /api/ember/bridge/household`, and its
  writes reach the screens through `changed` in the timers poll
  (`src/lib/ember/changes.ts`). Timers don't ring on a puck yet.
- **The puck hears, the wall speaks** (`speak_on: "wall"` on a satellite,
  2026-12-11, Mitchell: "all sound from the WONDERBOOM"). The bridge tells open
  walls on the puck's wake (`/api/ember/bridge/relay`, `{event}`), which listen
  and duck music, then hands the question over as an ordinary wall turn. Only
  the recording's id goes to Hearth (`RecordingShelf` in `turn.py`, in memory,
  5 min): what the puck heard never leaves the home server as sound (2026-12-14,
  Mitchell: the camera and microphone are always on and Hearth is on a public
  host), and the relay route refuses a WAV (415). A screen's own tapped turn
  still uploads its recording. The
  wall follows it through its relay stream (`GET /api/ember/relay`,
  `watchRelay` in `client.ts`, wall-class devices only) without showing her
  panel (`relayed` in the state; 2026-12-14, Mitchell: the puck's ring beside
  the wall is enough), and reports
  `POST /api/ember/turns/[id]/played`. The puck holds "thinking" until then and
  listens again after a 0.3 s silent reply if the answer asked something. With
  no wall open the puck answers by itself. See `docs/ember-satellite.md` 9.1. Hearth restarting (a deploy, a few 502s) no longer sends the
  answer to the puck: the wake and the hand-over are tried again for
  `RELAY_HUB_RETRY_SECONDS` (15), "no screen" included while the wall's page
  reconnects. The hand-over is repeated only when it can't have arrived
  (`HubUnavailable.reached` false); after one that may have, the puck answers
  by itself (and the wall too, if Hearth did take it: the relay route has no
  way to know a repeat). A run has two limits: `MAX_RUN_SECONDS` (240) until a
  screen has the question, `RELAY_MAX_SECONDS` (900) after, because a long
  answer is the wall's time, not the run's. In the hub (`hub.ts`, 2026-12-13): a relayed turn keeps its
  audio for every reader (two walls each get the whole answer; an ordinary
  turn's audio is still blanked once sent), and how long the wall has to
  report `played` is measured from when the speech sent so far would END
  (`saidBy`), not from `done`: a long answer was called "ended, unplayed"
  while the wall was still saying it.
- **The home server hears for the puck** (`"hearing": "server"` on a
  satellite, 2026-12-12; Mitchell: "I want the interaction to feel like
  Alexa". The puck's own wake word missed a third of the time in ordinary
  noise and the run cut people off). The puck streams its microphone to the
  bridge all the time (firmware action `ember_listen`; its own wake words are
  off) and `ember_bridge/ear.py` listens: `NameEar` is Whisper base.en's
  encoder over the last 2 s, four looks a second while there is sound, plus a
  small network trained here (`wake-word/penelope-ear.npz`; recipe and
  numbers in that README), and the name counts when two looks in a row agree.
  The bridge then makes the run itself (`StreamRun` in `satellite.py`): the
  recording starts 1.6 s BEFORE the name was heard, so "Penelope what time is
  it" in one breath arrives whole (`after_name` takes the name off); the end
  of speech is patient (pipecat's smart-turn model is asked at 0.5 s and 1 s
  of quiet whether the sentence sounded finished, hard end at 1.6 s, and sound
  much quieter than the talker counts as the room); the ring is moved with
  `ember_phase`; after every answer the wall plays she listens
  `follow_up_seconds` (6) more without her name. Words heard then go out as
  `heard: "open"`: Claude answers only `PASS` when they weren't for her, and
  then nothing is shown or said (`turn.py`). That listening is fenced in
  (first evening live it recorded a TV for 30 s, answered it and listened
  again): sound much quieter than the last talker is the room, 8 s at most
  and a run-on is dropped untranscribed, no listening after a `PASS`, two
  unnamed follow-ups in a row at most. `tests/test_e2e_real.py` checks the
  real model passes on chatter and answers a real follow-up. Cut-offs
  (2026-12-14, Mitchell via Penelope: "you just instantly cut me off"): a
  reply counts as asking when it ends in "?" or its last sentence asks them to
  talk ("Tell me what happened.", `asks_question`); her "What's broken? Tell
  me what happened." used to get the 8 s overheard listening and the answer
  was dropped as a run-on. An answer to her question may run 20 s
  (`ANSWER_MAX_SECONDS`; 15 s cut two off, 30 s kept the room recorded for
  25 s after a false wake she answered with a question, 2026-12-18). When smart-turn calls a pause the
  end, the words so far are transcribed first (GPU only, `_words_so_far`) and
  a sentence that plainly stops mid-way (`sounds_unfinished`: a trailing
  comma, dots, "and", "the"...) holds the end to 2.5 s of quiet; a finished
  one trims the recording to what was transcribed, so the turn reuses it.
  `ember_bridge/
  __init__.py` sets `OPENBLAS_NUM_THREADS=1`: without it numpy's threads spin
  and the detector keeps three cores busy. Her name while she talks
  interrupts her; the button stops her, or listens when idle. No wall open:
  the firmware's own run answers on the puck. Firmware without the `ember_*`
  actions, or a detector that won't load, leaves the puck on its own wake
  word. The microphone audio goes to the home server over the LAN only and
  about 6 s is held in memory; what is said without her name is never stored
  (since 2026-12-13 the recordings her name started are kept 30 days on the
  home server when `usage_dir` is set, see below); the mute switch still cuts
  it at the puck. `docs/ember-satellite.md` 9.2.
- **The request box** (2026-12-12, Mitchell): a problem or an idea told to
  Penelope is worked on and shipped by itself, and both parents get a plain
  email. Her tool `send_request` (`ember_bridge/requests.py`, offered only
  when `requests_dir` is set) writes one JSON file into
  `~/.local/share/penelope-requests/inbox`. A systemd path unit starts
  `ember-bridge/request-box/box run`: each request becomes a Claude Code
  session in Mission Control. `request-box/PROMPT.md` is that job's authority
  (Hearth and Penelope only; a kid's wish for something new, and anything
  about lost data, access, money, new reach for Penelope, the firmware or how
  she hears, waits for Mitchell). It ships by this file's git workflow and
  sends ONE email with `box email`, which refuses technical words. Addresses
  and the sender are in `~/.config/penelope-requests/config.json`, never in
  the repo. `request-box/README.md` has the rest. `box pause` moves waiting
  requests to `held/` beside the inbox (a paused request left in the inbox
  made the watching unit start the job over and over; any run that finds the
  box not paused puts them back); `box check` signs in
  to the mail account without sending. The email's subject goes in a file
  (`--subject-file`): it is made of the family's words, which don't belong
  inside a shell's quotes. A job whose run was cut off (restart) is finished
  by the next run: waited for if its session is still at work, else the
  stand-in email and the alert. `tests/test_e2e_real.py` checks that
  the real model writes a request down with the tool.
- **What the family's first evening changed** (2026-12-13, from their own
  tests: "pass" said aloud five times, "what time is it" answered with
  nonsense, "pause" starting a playlist, songs starting quiet under a sentence
  about the song). All in `ember-bridge/`:
  - **A record of real use** (`usage.py`, on when `usage_dir` is set): every
    turn and every puck run is one JSON line in `<usage_dir>/<day>/log.jsonl`
    (what was heard, the words, who by voice with every member's score, the
    reply, the tools, the timings), with the recording beside it as a WAV.
    Runs that came to nothing keep their own recording. Owner-only files, on
    the home server only, deleted after `usage_days` (30). `python -m
    ember_bridge usage [--day D] [--last N]` prints it; `usage replay`
    transcribes the kept recordings again and prints what changed, which is
    how a change to the hearing is tried on what the family really said.
  - **Commands done at once** (`quick.py`, used by `turn.py` before Claude):
    pause/resume/next/previous, louder/quieter/"volume five", the time, the
    day, "never mind", a named room's or light's on/off (the light word is
    passed on with the room: "living room light" is one light's exact name,
    "living room lights" the whole room; "tree" is a light word, for the
    Christmas lights), "change your voice".
    Whole-utterance patterns only; anything more ("play some Oasis", "the
    lights" with no room) is Claude's. When the detector heard the name but
    the transcript doesn't show it, up to three stray words in front are
    dropped, for the silent kinds only (`match_tail`: music and volume,
    `SILENT_KINDS`; a dropped "not"/"don't" means no quick command at all).
    Overheard words get music, volume and lights only, never the TV
    (`DEVICE_KINDS`: a show's "turn off the TV" must not press its buttons).
    A failed one falls through to Claude, and so does a lights command that
    switched only some. A percent is taken as said ("volume 10 percent" was
    full volume). "Stop", "quiet", "enough", "never mind" while a timer rings
    quiet the timer and leave the music (`_quiet_ringing`: `list_timers`, then
    `cancel_timer` by id for those that ended under `RING_FOR_SECONDS` ago;
    keep that in step with `RING_FOR_MS`).
  - **Music without a word**: a turn whose only tool calls were `play_music` /
    `control_music` and all worked ends with `done spoken:false` at Claude's
    first word (`_music_did_it`); `queue: true` and failures are still said.
    The turn's id goes into `Parts.acted`, the puck's run ends "done on
    screen" with no listening after it, and the wall brings the music back at
    once (`EMBER_QUIET_END_EVENT` → `duckScreenSpeaker(false, true)`).
  - **Everything else simple gets a short "Okay, done."** (2026-12-31, Mitchell, after
    some days of silence): lights, TV, lists, chores; a timer or alarm says its time
    (`SYSTEM_PROMPT`, `QUICK_DONE`). Music and volume stay wordless. Silence where there
    should be words usually means the voice worker is off (`voice.warm_refused status=502`
    in the journal; `turn.reply ... spoken=False`): LoRA training pauses it.
  - **"Pass" is never said**: the start of EVERY reply is held back until it
    can't be the pass word. Overheard words: silence, as before. Words said to
    her: "Sorry, I didn't catch that." The turn note tells Claude it may not
    pass on those. A reply whose first word is capital `PASS` with a reason
    after it ("PASS (that sounded like the TV)") is a pass too.
  - **Not done twice** (2026-12-13 review): a Hearth tool call that went out
    and got no answer (`HubUnavailable.reached`, false only for a refused
    connection or a 429/502/503) is told to Claude as "may or may not have
    happened, don't try again", not "NOT done"; the CLI is not restarted for a
    second try once the turn has called a tool; a puck's hand-over is retried
    only when it can't have arrived. `Parts.acted` also holds turns that came
    to nothing or ended in an error, so the puck doesn't listen on after them.
  - **Speech to text on the graphics card** (`stt_device: "cuda"`):
    large-v3-turbo in front of small.en, which stays loaded as the fallback
    (card busy or gone: a warning, the CPU answers, retry in 5 min). 0.12 s a
    clip against 1.1 to 1.8 s. The NVIDIA libraries are pip packages in the
    venv, loaded by `load_gpu_libraries`. The model is given "Penelope," and
    the family's names as a hint (names only: whole commands as a hint made
    it write commands that weren't said). The same recording is transcribed
    once (`Transcriber` remembers its last eight), so a puck's run works the
    words out while the recording travels to the hub and back as a turn.
  - **A command in one breath** ("Penelope, pause"): it is over before the
    name is judged heard, so the run's listening heard nothing and gave up
    after 8 s. `StreamRun` now transcribes what it has at 0.7 s and 2 s of
    quiet (`_look_early`): a complete plain command, or a sentence the
    end-of-turn model calls finished, ends the run there. Bare "play" waits
    for the later look.
  - **A command over loud music**: the talker's level came from the name,
    which was mostly the song; after the wall's duck the voice was under a
    quarter of it and counted as the room. When the room before the name was
    loud (`NameWatch.before`), the level is learned 0.8 s into the run.
  - **One volume** (`wall.py`, on when `wall_file` names the wall tablet's
    settings file): louder/quieter/"volume N" set the TABLET's media volume
    through Fully Kiosk's Remote Admin (15 steps; Fully rounds down, so half a
    step over is sent), and the puck's dial does the same: the bridge follows
    the puck's own volume number, applies each change to the tablet and sets
    the number back to the tablet's level, so the ring shows the real level.
    Which report is the echo of a number the bridge set is matched by value
    for `DIAL_ECHO_SECONDS` (3; `_puck_expected` is a list): any report used
    to clear the one expected number, and the echo then moved the wall.
    The password is in the address: `wall.py` never logs an address or an
    exception's text. Without `wall_file` (or the tablet unreachable) volume
    is Spotify's own, as before; so it is while the music was last sent to a
    speaker other than "Hearth Wall" (`ToolRegistry.music_speaker`). The wall's
    Spotify player has its own level too, which nothing by voice reaches any
    more (it sat at 20 of 100 after the first evening): the bridge's `wake`
    relay carries `one_volume: true`, and the wall then comes back from every
    ducking to `START_VOLUME` (`restScreenSpeaker` in `screenSpeaker.ts`).
  - **The "heard you" sound comes from the wall** (`relay` `wake` with
    `sound: true` → `SpeechPlayer.heardYou`, two short notes): the puck's own
    speaker is not used while a screen speaks for it. Short and soft on
    purpose: the puck's microphone hears it at the start of the command.
  - **A TV sets the name detector off** (five times in 25 minutes that
    night, scores 3.06 to 4.28 against a cutoff of 3.0; real wakes that
    evening ran 3.34 to 5.13, median 4.1, so no cutoff separates them). Two
    guards, neither a cure: a detection under `SURE_NAME_SCORE` (3.6) is
    checked against its words first (`_check_name`: the last 2 s transcribed
    on the graphics card, the run begins only if her name is in them; kept in
    the record as "not her name" with its audio), and a recording the name
    started whose words don't hold her name goes to Claude as `heard:
    "unsure"`, where she may `PASS` and then nothing is shown or said. A
    third, for the detections the first lets through (a TV scored 4.23 with
    "What else? She loves you"): the run begins at once, the same words check
    runs alongside, and the wall's "heard you" sound is left out unless her name
    is in the words within `NAME_SOUND_WAIT_SECONDS` (a slow check used to let
    it through; Mitchell 2026-12-18: the sound on false wakes is distracting),
    so the ring lights but the room's speaker stays quiet. A weak name's check
    that comes back with NO words (loud music) begins the run quietly instead
    of refusing it (it refused "add marshmallows to my shopping list"). Don't
    widen the words check: with music or talk 5 to 10 dB under the voice the
    family's real "Penelope" is written as her name only about half the time
    (66 in 68 in a quiet room).
  - **False wakes, the cure** (2026-12-15, Mitchell: "still getting a few too
    many false triggers"). The record's first two days held 191 false wakes
    against 63 real names (about a hundred a day), scoring as high as the
    real ones. Three changes: (1) only the microphone channel with noise
    suppression decides (`ear_both_channels`, off): replayed on it the old
    network fired for every real name and half the false wakes, so the raw
    channel alone was setting off a third or more; (2) `penelope-ear.npz` was
    trained again with the record's own clips (false wakes as "no", the
    family's real wakes as "yes"): trained with one day and replayed on the
    other, 11 of 108 and 11 of 83 false wakes are left and one real name in
    63 is lost; (3) a puck that answers by itself (no wall open) now tells
    Claude when her name is not in the words, as a wall's turn always did;
    before, it answered every false wake aloud (15 times on the 14th, during
    deploys). The recipe is `wake-word/train-ear/room_*.py` +
    `train_room.py` (README, "Retrained on the real room"; about 20 minutes).
    Run it again as the record grows; hold a day back to measure, and check
    `fa_ear.py` / `eval_ear.py` too. The made-by-program tests never showed
    the real room's false wakes: trust the record's replay over them.
  - **Missed names: lost looks and stalls** (2026-12-18, Mitchell: "several
    instances where it was not triggering despite talking directly to it").
    Not the detector: from 2026-12-17 the puck's audio arrived unevenly and
    `NameWatch` SKIPPED every look that came while the last was running, so a
    burst got one look where a name needs two in a row (windows with the room
    never quiet had 1,200 to 2,100 looks of ~2,400). Looks now queue in order
    (`MAX_QUEUED_LOOKS`, 2 s). The puck also stalls outright (10 s with its
    sound never sent, seen 2026-12-18 13:05): that is its Wi-Fi, and code can't
    hear what never arrived. `satellite.listening` now carries `hops`,
    `dropped`, `gap_ms`, `lag_ms`, `stalls`, `stalled_s`, and each stall over
    a second logs `satellite.mic_stalled`. Read those before retraining for
    misses. The firmware has no Wi-Fi signal sensor (`wifi_signal` would need
    a reflash).
  - **The voice stays loaded** (2026-12-27, Mitchell via Penelope: "if we don't
    use you for a while... we have to wait for you to wake up"). The voice
    worker unloads after 30 idle minutes and a reload takes 3 to 10 s, which
    the first short command after a quiet spell waited for. `keep_voice_ready`
    (on in the live config) asks it every 10 minutes to stay
    (`VoiceClient.keep_ready`), but not while the graphics card is short of
    memory, so big GPU jobs come first. The other wait he feels is the puck's
    Wi-Fi (`mic_stalled`): it is as common in use as after a quiet spell, and
    code here can't fix it.
  - **The voice can be changed by asking** (`voice_choices`, names on the
    voice worker separated by commas): "Penelope, change your voice" steps to
    the next and says which one it is; the choice is kept in the bridge's
    state folder. The four `Penelope*` clips (2026-12-13) come from public
    research sets (Expresso and EARS, non-commercial use; VCTK, CC BY) via
    `kyutai/tts-voices` on Hugging Face.
- **Hearing a puck over music** (2026-12-11): the puck's echo cancelling only
  knows its own speaker, not the WONDERBOOM. End of speech is loudness AND
  Silero's voice detector (`SileroSpeech` in `satellite_audio.py`, the model
  faster-whisper ships, one per run, state carried between 32 ms pieces);
  loudness alone took music for someone still talking and recorded 30 s.
  Measured on LibriSpeech over FMA music: with music 10 dB under the voice or
  level with it, loudness never ended, the gated one ended within about a
  second of the real end in 23 of 24. Singing scores as speech: the wall's
  10% duck is what handles vocals. Tests' fake pucks send tones, so the
  detector is only on when `satellite_links` isn't handed in.
- **Voice training hushes the pucks** (2026-12-11): each sample from Settings →
  Voices calls `SatelliteManager.hush()`; every puck's wake words are set to
  none (`listen_for(())`, kept in the puck's flash) until 90 s after the last
  sample, then back. A reconnect, or the bridge stopping, sets the wake word
  again. Before this every "Penelope" in the training woke the puck and the
  wall. What is put back is `Satellite._own_wake_words` (the configured word
  if the firmware has it, else what it had, else the firmware's first), and a
  hush is skipped when nothing could be put back: a puck must never be left
  with no wake word.
- **The wall switches to whoever is in front of it: OFF since 2026-12-19**
  (Mitchell: "disable the auto swap to personal page, keep the code for now").
  `FACE_SWITCH_ENABLED` in `src/lib/config.ts`: while false, `FaceSwitch` still
  asks the camera to watch (Penelope's `decide_speaker` uses the watch looks)
  but never acts on `presence`, the Settings row is hidden, and the bridge looks only while
  someone talks to her (not `steady`; a look can crash the kiosk app, see "The wall tablet").
  Set it true to bring all of the below back. (2026-12-13, Mitchell: "camera would
  detect motion, determine who's there, swap to their page"; he and Maryann are fine with
  the kids' faces being learned). The bridge runs the tablet's camera in three modes Hearth
  picks (`src/lib/ember/faces.ts`; teach > check > watch > idle), following a long-poll
  `GET /api/ember/bridge/faces?have=<key>` that answers when the mode changes. Stills come
  from Fully's `motionDetection` (`getCamshot`, always 352×288 whatever `motionCameraApi`
  says), switched on only while a mode is active, off at the end and at every bridge start.
  Measured in memory on the CPU (`ember_bridge/faces.py`: OpenCV YuNet finds faces, SFace
  makes a 128-number print; `opencv-python-headless` in the venv, both models via `python -m
  ember_bridge face-model`); no still is ever written.
  - **Watch**: `FaceSwitch` (`ScreenKeepers.tsx`, walls only, `hearth.faceSwitch` "off" to
    stop) posts `{action:"watch"}` every 20 s while the screen is visible and not in its off
    hours; Hearth watches for 45 s per ask, and only once someone is taught. Three looks a
    second (a look is ~25 ms of fetch and ~5 ms of detection); the same person in 2 of 3
    looks, or two faces (the family view), or the named person not seen for 8 s (nobody, or
    only a face it doesn't know: until 2026-12-13 a stranger kept the last person's page up;
    once a second and 45 s until 2026-12-14, Mitchell: "the page swap needs to happen
    quicker")
    is posted to `/api/ember/bridge/faces/presence` and sent to wall screens as a relay
    `presence` message. Hearth answers `told` (screens listening); at 0 the bridge says it
    again every 3 s, and a wall whose relay stream opens meanwhile is handed it once
    (`takeUntoldFacePresence`; never a word a screen already heard, or a reconnect would
    send someone back to Today). The wall sets the lens and goes to Today (a kid's chore board is
    on their own page; the 12-1 landing on Chores was removed 2026-12-14), unless it was touched in
    the last 10 s, something holds the idle reset (`idleHeld()`) or a sheet is open
    (`sheetOpen()`, any `aria-modal`: leaning in to a sheet hides the face, and the "walked
    off" word sent Mitchell Home three times mid-schedule, 2026-12-14); it clears only a lens the
    camera chose, and holds the idle return while that person stays (30 min cap). When they
    walk off (nobody, not a second face) it goes back to Today as well, if nobody was using it.
    `faces.presence` journal lines carry every member's score.
  - **Teach**: Settings → People, Face → Teach (`PeopleSettings.tsx`; state in
    `FaceSettings.tsx`; Forget is in the row's "…" sheet), per person, 45 s at most: 15 clear
    looks (face ≥ 14% of the picture) become prints in `faces_dir`
    (`~/.local/share/hearth-ember/faces/<key>.json`, 0600, newest 60 kept). Hearth gets
    counts only (`/api/ember/bridge/faces/book`, re-posted every 2 min); "Forget" queues
    the key in Hearth until the bridge's book no longer has it. Matching (`FaceBook.match`):
    mean of a person's three closest prints, needs ≥ 0.45 and 0.07 ahead of the next
    person. `python -m ember_bridge faces` prints how far apart everyone is: tune
    `MATCH_THRESHOLD`/`MATCH_MARGIN` from it once the family has taught it.
  - **Check**: Settings → Setup → Camera check (`CameraCheck.tsx`): one button, a plain
    verdict on screen; the per-still numbers (face width, score, light, sharpness, verdict)
    still reach Hearth but show only in the journal; learns nothing. One `faces.check_ended` journal line per check (`ended` = stopped / time_up /
    not_started from Hearth, or bridge_limit / bridge_stopping / camera_wont_start /
    refused_N / mode_changed / error; `unreachable` = readings lost to a restart).
  - Hearth never gets a picture or a print; `faces.ts` keeps only known fields and writes
    the running check/teaching, the counts and pending forgets to `camera-check.json`, so a
    deploy doesn't end them (the file is never written before a read of it has worked: one
    failed read at first use once wiped pending forgets). `[faces]` lines in Railway's deploy log. A bridge from before
    the modes sends no `have`: it is treated as waiting while idle. Face data is never a
    connector tool (`UNCOVERED_ROUTES`). First looks 2026-12-13: a face at the wall ~80-100
    px wide (a quarter of the picture), score 0.9.
  - What the 2026-12-13 review fixed in the bridge's half (`faces.py`): the camera's state is
    on / off / unknown, a failed tablet call leaves it unknown and "off" is sent again every
    30 s while idle (a failed "off" was never retried); `Bridge._shutdown` calls
    `faces.camera_off()` before the tablet's connection closes, keep that order; a mode the
    bridge ended itself is sent as `have` (sending "idle" made Hearth answer at once, 400
    requests a second) and stays ended until Hearth's mode moves on, or 60 s after a camera
    or look failure (one hiccup used to end watching until a restart); watching stops after
    60 s without an answer from Hearth; forgetting someone ends a teaching of them on both
    sides and teach answers 409 while the forget is pending. `bridge.helper_died` in the
    journal means a background task (camera, volume, pucks) ended with an error. httpx's
    request logging is off in `log.py`: the tablet's address carries its password.
- **"Penelope" for the puck** is `ember-bridge/wake-word/` (`penelope.tflite`
  + `penelope.json`, id `penelope`; the README has the recipe, the numbers and
  the weaknesses). Trained 2026-12-09 on synthetic voices only (window 5,
  cutoff 0.97). The first model, `hey_ember.*` (2026-12-08), stays there for
  history. A puck only gets it from custom firmware: `ember-bridge/firmware/`
  (`penelope-voice.yaml`, the stock 26.9.0 YAML plus the model;
  `build.sh [--upload <ip>]` with ESPHome in `~/.local/share/esphome-venv`,
  secrets in `~/.config/hearth-ember/puck-secrets.yaml`). Flashed over Wi-Fi
  2026-12-11, plus `wake_word: "penelope"` in the bridge config. The YAML
  overrides the manifest's cutoff to 0.93 (it missed over music at 0.97); the
  firmware's sensitivity setting never reaches this model. Stock
  firmware keeps "Okay Nabu". The recipe is word-agnostic: `WAKE_ID` (default `penelope`)
  picks `train/phrases-<id>.json`, the model folders and the exported names.
  Working folder `~/hearth-wake-training` (~40 GB, re-creatable with
  `wake-word/train/run_all.sh`; the Hey Ember run's clips, features and
  checkpoints are in its `archive/hey_ember/`).
- The brain is the headless `claude` CLI on the household subscription, started
  with the exact flags in `ember-bridge/ember_bridge/brain.py` (`--tools
  WebSearch,WebFetch`, `--strict-mcp-config`, `--setting-sources ""`,
  `--restricted`, `dontAsk`, deny rules keeping the page reader off this
  machine, the home network and the tailnet). The bridge checks the CLI's own
  tool list every turn and kills a process that has anything else. Change those
  flags only with that test (`tests/test_e2e_real.py`) passing.

## The room's volume (Settings → Sound & music → Volume, 2026-12-13)

- **The tablet's media volume is the room's one level, and the puck's dial is
  its main control** (Mitchell, 2026-12-13 evening: "the main source of
  volume control should be the puck, with additional settings on the settings
  page"). The dial, "Penelope, louder", the Settings slider (POST `{master}`)
  and the day/night schedule all set it; the puck's ring shows it.
- **No fixed levels for music or voice.** They existed for a few hours: they
  held the tablet up for good (`floor`), the dial moved only a pretend master
  and music ignored it, and readings jumped (0 to 86). Don't bring them back.
  The one exception is "Timers never quieter than" (`settings.alarm`):
  while a timer rings, Hearth sends `alarm` to the bridge, which holds the
  tablet at least that loud (`WallVolume.set_boost`) and puts the room's
  level back after (written to its state folder mid-ring, so a restart
  doesn't leave the room loud; a "back down" the tablet didn't take is tried
  again, never forgotten). A slider's request is good for two minutes
  (`REQUEST_FOR_MS`): one the bridge couldn't do must not land hours later
  over what the dial was turned to since. The screen ringing turns its other sounds
  down to the master itself (`setTimerRinging` → `gainFor`), without waiting
  for its next poll. A file with the old `fixed.chime` becomes `alarm`.
- Code: `src/lib/volume/` (`types.ts` the model and `gainFor`), `/api/volume`
  (GET/PUT settings, POST `{master}`), `/api/ember/bridge/volume` (bridge
  long-polls GET with `known`, `period`, `alarm`; it is woken on the dot when
  a timer starts or stops ringing via `ringingAt`/`onTimersChanged` in
  `ember/timers.ts`; POST `{master, hardware, done?}`), all
  `UNCOVERED_ROUTES`. Stored in `volume.json`. Bridge side
  `ember_bridge/volume.py` + `wall.py`. Ring length `RING_FOR_MS` (3 min) is
  shared by the screens and the server.
- The schedule sets the level once per period: Hearth sends a key
  (`date period level`), the bridge writes the last one it applied to its
  state folder, so a restart doesn't undo a turn of the dial. A change to the
  current period's level applies at once.
- The bridge's hub calls are checked by `tests/test_hub_calls.py`: a merge on
  2026-12-13 dropped `volume_wanted`/`post_volume` from `hub.py`, every test
  with a fake hub still passed, and the volume task died silently at start.
  `tests/test_log_calls.py` does the same for log calls: a field named like
  one of `EmberLogger`'s own parameters (`event=`) raised a TypeError that
  only happened on the failure path (a puck send failing took the run down).

## The screens' record of use (2026-12-13)

- The family's ask ("full usage needs tracked... to improve the app"). Voice
  is the bridge's record (`usage.py`); the screens' half is
  `src/components/app/UsageTracker.tsx` (in `AppShell`): page views with the
  time on the page before, taps with the control's label (aria-label, title
  or first line of text), page errors, posted in batches to `POST /api/usage`
  (sendBeacon when hidden). Stored by `src/lib/usage/store.ts` as JSON lines
  in `<data dir>/usage/<household date>.jsonl`, kept 60 days; light schedule
  runs are written there too (`recordServerEvent`).
- Never what was typed: anything inside `data-no-usage` (the on-screen
  keyboard, the PIN `Keypad`) and text fields are skipped. Put
  `data-no-usage` on any new control whose label would carry private input.
- Bounds (2026-12-13 review): the same page error is recorded once per five
  minutes; a batch answered 5xx/429 is sent again (five tries), other 4xx are
  dropped; the server takes its own clock when an event's `at` is over a day
  off (`CLOCK_SLACK_MS`) and stops writing a day's file at 20 MB.
- Reading it: `python -m ember_bridge usage screens [--day D]` fetches a day
  through `GET /api/ember/bridge/usage` (bridge token) into
  `<usage_dir>/<day>/screens.jsonl` and prints pages, minutes, the most-used
  controls and errors.

## Lights (Govee, spec D17)

- A **Lights** tab in the WIDE dock, after Kitchen (`WIDE_ONLY` in `AppShell.tsx`,
  not in `NAV`, so the phone tab bar keeps five). It was first a round lightbulb
  beside Settings; Mitchell looked for it in the dock and missed it (2026-12-08).
  The countdown's name truncates sooner for the room. Phones have no entry.
- The wide bar's countdown sits in a container query (`@container`,
  `@min-[16rem]:flex` in `WideBar`): below ~1250px the root font stops
  shrinking (13px floor), and at 1024×768 its numbers slid under Settings; now
  it steps aside when what's left of the bar is under 16rem.
- `src/lib/govee/`: `client.ts` (Govee's developer API, the same calls as the
  bridge's `govee.py`), `actions.ts` (cache: device list 10 min, states 20 s on
  `globalThis`; after a change it stores what it set instead of reading back;
  a brightness/white/color for an off light sends power on first),
  **reads are slow, so** (2026-12-14, Mitchell via Penelope: the page took
  13 s to show): Govee takes 2 to 3.5 s per light's state and 4 to 6 s for the
  device list, so every light is read at once (`READS_AT_ONCE`; changes stay
  four at a time), an old device list is used while a new one is fetched
  behind it, the screens' full reads share one in flight (`sharedSnapshot`;
  never `lightsChangedElsewhere`, which must read after its change), and
  `useLights` shows the `?cached=1` read until its first full read lands
  (`npm run test:lights`),
  `mock.ts` (`HEARTH_LIGHTS_MOCK=1`, keeps changes in memory; written in
  Govee's own device shape and run through the real filter, `devicesFrom`),
  `types.ts` (`roomOf`: `LIGHT_ROOMS` first, else the name minus its trailing
  number and a trailing "light"). One route,
  `/api/lights` (GET list, POST one change for `[ids] | "all"`), in
  `UNCOVERED_ROUTES`: the connector gets no house controls. Hook `useLights` in
  `useHub.ts` polls every 30 s only while the page is visible.
- **A new light shows by itself** (Mitchell, 2026-12-15). Nothing names the
  lights: the page, the rooms and "all" come from Govee's list, so a light
  needs only its name set in the Govee app ("Kitchen 2" joins Kitchen; a plug
  needs "light" or "lamp" in its name). The list is fetched again behind a
  read once it is a minute old while a Lights page is reading
  (`DEVICES_PAGE_TTL_MS`), ten minutes otherwise, and a list that differs
  (added, removed, renamed, reordered: `listChanged`) stamps `lights` in the
  timers poll's `changed`, so every screen reads again within 20 s. So: about
  a minute on an open Lights page, ten on the switch. Before this nothing told
  the screens and it took up to ten and a half minutes. Penelope's bridge
  keeps its own list for ten minutes (`DEVICES_TTL_SECONDS` in `govee.py`).
- **Modes, schedules, the corner switch** (family's asks, 2026-12-13). Work
  (100%, 5000 K), Relax (35%, 2700 K, plugs on), Bedtime (30%, 2700 K, plugs
  left as they are; Mitchell via Penelope 2026-12-14) and Dance party (each bulb's
  own Govee scene "Dance Party", looked up per model with `/device/scenes`)
  are `runLightAction` in `actions.ts`, behind `POST /api/lights/mode`
  (`{action, rooms?}`; `toggle` = any on → all off, else all on). Lights last
  seen offline are skipped. In the schedule editor on/off read "Lights on"/"Lights
  off" (`SCHEDULE_LABELS`), not the page's "All on/off": a schedule can be for a
  few rooms. Schedules are `light-schedules.json` in the data
  dir, run by the server itself (`src/lib/govee/schedules.ts`, started from
  `src/instrumentation.ts`, checked every 20 s, household time, up to 5 min
  late, written down before running so a restart doesn't repeat one). The
  bottom-right switch on every wide page (`LightsSwitch`, a round button the
  size of Settings since 2026-12-14: amber bulb while any light is on) reads
  `GET /api/lights?cached=1`: what Hearth last knew, re-read in the background
  at most every 10 min, because Govee allows ~10,000 calls a day per account
  and a full read is one call per light. The page fits every room without
  scrolling (`columnsFor`; rows capped at 18rem and centred). Every room card
  is compact (2026-12-14 handoff): name, switch, brightness ("Off" when off),
  "Colors" for the room's sheet, and plug lights as named switches; a lit room
  glows in its color (literal `rgba()` gradient plus a rim), an off room is
  darker glass. The room sheet holds whites and colors, then one row per light
  with its own switch; a row opens that light (back arrow to the room). The
  top row is three kinds: power (one "All on | All off", each half sends what
  it says), the modes (bigger, the active one white with a check), Schedules
  (a quiet link).
- **What a mode does is the family's to change** (Mitchell via Penelope,
  2026-12-30). "Change modes" on the Lights page, or "Change what Relax does" in
  a schedule, opens `LightModes.tsx`: per light on/off/stays as it is,
  brightness, white or color (dance party: on/off only). Stored per changed mode
  in `light-modes.json` (`govee/modes.ts`, `/api/lights/modes`); the levels in
  the bullet above are `USUAL_MODES` in `types.ts`. `settingFor` picks a light's
  setting (its own by id, else `plugs` or `everywhere`, so a new light follows
  the mode); the bridge's `mode_setting` is its copy. Saving moves no light.
- **The modes by voice** (2026-12-28, Mitchell via Penelope: "not in work mode").
  Penelope sets Work, Relax and Bedtime herself (`lights_mode`), as the family
  set them: the bridge asks `GET /api/ember/bridge/lights` each time, else uses
  the last answer, else `MODES` in its `govee.py`, a copy of `USUAL_MODES` (a
  bridge test fails when they differ). Until then the prompt had Claude make up levels for "work
  mode", different each time (4000 K at 85-100%, or 6500 K). "Set the <room>
  light to work mode" is a quick command; "the lights" with no room is Claude's.
  Dance party is still only on the wall.
- **What the 2026-12-13 review changed in the lights** (each was a real fault):
  the corner switch sends `on`/`off`, what its label says, never `toggle`
  (the label is from the cache, a toggle is decided from a fresh read, so a
  stale "All off" turned the house on); a light whose read fails is noted in
  the cache's `failed` (without it one unreadable light made every poll of the
  switch a full read of the house, about three times Govee's daily allowance);
  a read that began before a change never overwrites what the change set
  (`changes` counter, `believe`); `control()` spaces one light's changes
  550 ms apart (Govee's two a second: a mode's third call came back 429); a
  schedule saved or changed after its minute has passed waits for tomorrow
  (the 5-minute catch-up is for a restart, not a save).
- **Penelope's light changes reach Hearth**: the bridge works the lights
  through Govee itself, so after one it posts `/api/ember/bridge/changed`
  (`{areas: ["lights"]}`, `changedByBridge` → `lightsChangedElsewhere`):
  Hearth reads every light again 1.5 s later and stamps `lights` in the timers
  poll's `changed`. Without it the switch and the page showed the old state
  for up to ten minutes.
- Key: `GOVEE_API_KEY` on Railway AND `govee_api_key` in the bridge's config,
  the same key. A new key from Govee switches the old one off: update both.
- **Lights on a plug** (Mitchell 2026-12-13: "Add the Christmas lights in the
  living room to the light controls"). A Govee smart plug
  (`devices.types.socket`, only `powerSwitch`) is a light when its name says so
  (`namesALight`: light/lights/lamp/lamps); any other plug is left out, so "all
  off" never cuts whatever else is plugged in. A light whose name doesn't say
  its room gets one from `LIGHT_ROOMS` (`"christmas lights": "Living room"`),
  which exists twice and must stay in step: `src/lib/govee/types.ts` and
  `ember-bridge/ember_bridge/govee.py`. On the page such a light is a switch in
  its room's list (`onlySwitches`), with no sheet; the room's brightness and
  colors go only to the lights that have them. By voice (`pick_lights`): a
  light's exact name picks it alone, anything else picks every light whose name
  OR room has the words, so "the living room light" leaves the tree lit and
  "the living room lights" switches both. "Tree" is dropped like "lights", so
  "the Christmas tree" finds them.
- Govee facts (checked against the household account 2026-12-08, the plug
  2026-12-13; 14 devices on 2026-12-15: 12 lights and two H5083 plugs,
  "Christmas Lights" and "Boys Light"). A plug's state is `online` and
  `powerSwitch` only
  (H16B0, H600B, H6008); Kelvin ranges differ by model (1000-10000, 2700-6500,
  2000-9000), so whites are clamped per light; a light in white mode reports
  `colorRgb` 0. Limits: device list 30/min per account, state 30/min per light,
  control 2/s per light.

## Music (Spotify, spec D16)

- **Against Spotify's Developer Policy III.3** (no assistant that controls
  Spotify by voice; no private-use exception). Mitchell's informed decision,
  2026-12-08. Don't widen it (no library or playlist scopes, no music tools in
  the connector) and don't remove it without him.
- `src/lib/spotify/`: `config.ts` (env, scopes), `store.ts` (`spotify.json`:
  refresh token, account name, usual speaker; held in memory, one write at a
  time), `client.ts` (token renewal single-flight, 12 s limit, one retry on 401
  and on a short 429), `oauth.ts` (authorization code flow; state in a
  10-minute cookie; both routes need the device cookie), `actions.ts` (the
  rules), `screenSpeaker.ts` (client-only store around Spotify's Web Playback
  SDK), `types.ts`. Routes under `/api/music/*`; components in
  `src/components/music/` and `settings/MusicSettings.tsx`.
- The four tools (`play_music`, `control_music`, `get_now_playing`,
  `list_speakers`) are `EMBER_ONLY_TOOLS` in `src/lib/mcp/tools.ts`: Ember gets
  them (only while `SPOTIFY_CLIENT_ID`/`SECRET` are set), the connector never
  does (`test:mcp` checks). They live in that file so `check:mcp` counts their
  routes.
- Spotify facts that bit or will (checked 2026-12-08; its docs moved to
  `/personal/documentation/` that day): search `limit` is 10 at most; `/me` no
  longer returns `product`, so Premium can't be checked at sign-in (a 403 on a
  command is how it shows); refresh tokens die 180 days after sign-in and
  refreshing doesn't extend them (`SIGN_IN_LASTS_MS`, shown in Settings); a
  refresh may return a new refresh token that replaces the old; a speaker's id
  can change, so the usual speaker also matches by name (and a screen making
  itself the usual speaker sends its name, since the id it knows is not the
  one Spotify lists); a read straight after
  a command can show the old song (`SETTLE_MS` in `actions.ts`, `SETTLE_AT_MS`
  in `Music.tsx`). Branch on status and `reason`, never on `message`. A pause
  when already paused, or a resume when already playing, is a 403
  "Restriction violated": `alreadyThatWay` reads the player and calls it done
  (it used to come back as the "not Premium" sentence).
- `GET /api/music/token` hands the account's hour-long ACCESS token (playback
  scopes only) to any paired device that asks; the screens ask only with "Play
  music on this screen" on. It is the only upstream token that reaches a
  browser (the SDK can't start without it). Never the refresh token.
- The wall tablet is meant to BE the speaker (Mitchell, 2026-12-08): "Play
  music on this screen" registers the page as "Hearth Wall" through the Web
  Playback SDK, and on a wall-class device turning it on also makes it the
  usual speaker (`makeUsual` in `MusicSettings.tsx`; other devices get a
  button). The screen's Spotify id changes every page load, which is why the
  usual speaker matches by name. `screenSpeaker.ts` asks the browser for a key
  system first (`hasProtectedPlayback`) so a browser without DRM says exactly
  that; `autoplay_failed` shows "Touch the screen so the music can play" on
  every page (`ScreenSpeakerMount`), and the touch calls `activateElement()`
  then `resume()`.
- The in-page player can drop off Spotify's list without the page knowing:
  the wall's did overnight on 2026-12-10 (its last `/api/music/token` request
  is the tell) and Penelope said she couldn't find a speaker for two days. So
  `screenSpeaker.ts` keeps it: every minute it checks `/api/music/speakers`
  for its own id and starts a fresh player if it's missing or stuck short of
  ready. The check matches Spotify's list by id OR name: since 2026-12-11
  Spotify lists the screen under a steady id that is never the `device_id` the
  SDK's `ready` reports, and an id-only check restarted the playing player
  every minute (music "pausing after a few seconds"). The SDK also fires
  `authentication_error` "Invalid token scopes." twice before `ready` (it wants
  profile scopes Hearth doesn't ask for) and plays anyway: only a warning.
  And `pickSpeaker` in `actions.ts`, when the usual speaker is a Hearth
  screen (`isScreenSpeaker`) and missing, stamps `speakers` (screens hear it on
  their timers poll and check at once) and waits up to 25 s for it. A missing
  usual speaker never falls back to "the only one there is" (another room).
- Never run on the real tablet. Checked only in desktop Chrome: with the real
  SDK and a fake token (headless has no key system; the SDK then throws two
  page errors of its own, "No supported keysystem" and one in its
  `_getListeners`), and with the SDK faked by a Playwright route. Spotify
  documents Chrome on Android as supported and says nothing about WebView.
  The wall IS a WebView: Fully Kiosk Browser (`de.ozerov.fully`, Android 16;
  seen in the `[screen]` log line, 2026-12-08), so it is the unproven case.
  Fully's DRM setting (`protectedContent`) is on since 2026-12-09 and the
  wall's page then got Widevine (`requestMediaKeySystemAccess`). Songs play
  there since 2026-12-09, including one sent to a freshly loaded, untouched
  page (no "touch the screen" prompt). The WebView started sound without a
  touch even with Fully's `autoplayAudio` off (`autoplayVideos` was on);
  both are on now.
  A WONDERBOOM 4 Bluetooth speaker is paired to the tablet (2026-12-09), so
  the tablet's sound comes out of it while it's on.
- A requested SONG is played with up to 20 more by its first artist after it
  (`songsAfter` in `actions.ts`, two `artist:"…"` searches, shuffled).
  Playing `uris: [one]` alone made "skip" restart the song and the music stop
  at its end (Mitchell, 2026-12-09). Spotify's recommendations API is closed
  to new apps, so this is the "radio".
- Which result is the requested song (`pickSong`, 2026-12-15): the one whose
  name (`songKey`: no "(Remastered)", "- Radio Edit", punctuation) is the one
  asked for, else Spotify's first. If it is explicit (and explicit is off) only
  a clean version of THAT song may stand in, looked for again with
  `track:"…" artist:"…"`; otherwise it is refused. Taking the first clean
  result played "Holiday" for "American Idiot" (a search matches album names
  too). Albums, artists and playlists aren't filtered for explicit at all.
- **Explicit songs by who asked** (Mitchell, 2026-12-15: "myself and wife, it
  would play the explicit version"): the bridge sends `speaker` (a member
  key) with a tool call only when the VOICE named them (`voice_speaker` in
  `tools.py`: `by_voice`, alone or with the camera agreeing); never a lens, a
  puck's owner or the camera alone. Hearth's `explicitAllowed(speaker)` then
  allows explicit for an adult in ITS household list; a kid, nobody or a
  tapped screen gets clean or nothing. Claude can't set it (not an argument).
  Attribution, not a lock: a parent's recording played back would pass.
- Ducking (`duckScreenSpeaker`): the screen speaker drops to 10% (20% until
  2026-12-11; the puck has to hear over it) in 150 ms while Penelope is busy
  and fades back 2.5 s after she goes idle, so one exchange is one dip. It was an instant jump at every phase change, which read as the
  volume "going up and down" (2026-12-09). Keep the dip: the wall's mic has no
  echo cancellation. A turn that ended without a word (music started or
  changed) skips the 2.5 s (`EMBER_QUIET_END_EVENT`, 2026-12-13).
- `scripts/fake-spotify.mjs` stands in for Spotify (sign-in, tokens, player,
  search; records every request). `SPOTIFY_ACCOUNTS_URL` / `SPOTIFY_API_URL`
  point Hearth at it and are ignored in production. Run it alone for the
  screens: `node scripts/fake-spotify.mjs 3991` (a song is already playing).

## Design system (src/app/globals.css)

Rebuilt 2026-11-20 at Mitchell's request ("lively, colorful, like an Echo
Show; drop the old design system"). The paper-and-ink tokens (`ink`, `surface`,
`ground`, `hairline`, `ember`, `text-stamp/label/title/display/heading/date`)
are gone; don't reintroduce them. Spec §7 has the direction.

- Three layers: the **scene** (`.scene` + `.scene-dawn/day/dusk` on Home,
  `.scene-ocean/sun/grape/leaf/slate` per area), **tiles** (`.tile` +
  `.tile-glass/ocean/sun/grape/leaf`, or `.paper`), and people's colors on top.
- Text tokens are CONTEXTUAL: `fg`, `fg-soft`, `fg-faint`, `fill`, `fill-2`,
  `raised`, `line`, `line-strong`, `accent`/`on-accent`, `good`, `bad` are
  defined for text on color, and `.paper` redefines the same names for dark
  text on a sheet. Write components with `text-fg` / `bg-fill` and they read
  correctly on a tile and in a sheet. `.on-color` switches back for a colored
  block inside paper. Fixed tokens: `paper`, `spark` (the "now" marker),
  `night` (dark text on a light fill), `scrim`.
- Type scale: `text-tiny`, `small`, `body`, `lead`, `big`, `huge`, `giant`,
  `clock`. Fonts: Outfit (`font-display`) and DM Sans (body).
- Two layouts, one breakpoint: `wide:` is 900px and up. Phone-first classes,
  `wide:` for the wall/desktop. On a wide screen the page fills the frame and
  NOTHING SCROLLS (the family's ask, 2026-12-13): a panel or sheet whose
  content doesn't fit wraps it in `Pager` (`src/components/ui/Pager.tsx`),
  which fixes the height and lays the content out in CSS columns, turned with
  a sideways swipe or the dots like a book's pages. The swipe is caught on the
  Pager's whole area, never the content box (it slides off screen from page 2,
  so swipes on the background missed, 2026-12-13). Rows (`li`,
  `.page-keep`) and headings stay whole; `keepWhole` keeps every direct child
  whole (Settings' cards) unless it is taller than a page: Pager marks that one
  `data-tall` and it splits, with `overflow: visible` (a clipping box can't be
  split, so a tall tile used to run off the bottom, cut off). The content box must be block layout (multicol
  ignores `display:flex`): use `space-y-*`, not `gap-*`. `SheetBody` pages
  by itself. Don't add `overflow-y-auto` on wide. A phone page-scrolls.
  A Pager turns back to its first page on the idle reset, never turns on a
  drag that starts on a field, a slider or inside `data-no-swipe` (the volume
  slider turned Settings' page), ignores pointer events from things portaled
  out of it, and turns to the page of a field that takes keyboard focus. Its
  page count is rounded UP less half a column (`Math.round` lost the last
  page of a two-column Pager at some widths).
- The wall has no frosted glass: `<html data-device="wall">` (set before
  paint) turns off `backdrop-filter`. Measured on the tablet 2026-12-13: the
  blur held every page to ~21 fps, 60 without it.
- On a wide screen the ROOT FONT SIZE scales with the viewport
  (`min(100vw/96, 100vh/54)`, so 20px at 1920×1080 and 13.3px at 1280×720).
  Size everything in rem (Tailwind spacing already is) and the wall keeps its
  proportions at any resolution. Never use px for layout.
- Evening: `:root[data-theme="dark"]` turns every scene into the night sky,
  deepens the tiles and makes paper slate. `<html data-theme>` is set before
  paint by the inline script in `src/app/layout.tsx` and kept right by
  `ThemeKeeper`; the two must agree.
- Text ON a member color is a fixed `ON_LIGHT` (`src/components/ui/Avatar.tsx`)
  or `#ffffff` from `useTextOn()`, because member colors don't change with the
  theme. Avatars and color bars carry a white rim so they read on a tile of a
  similar hue. `tint()` mixes a member color with transparent.
- Every scene and tile gradient is written with literal colors over a solid
  `background-color`: the wall's WebView once dropped a gradient built from
  custom properties and the fill vanished. Meal pictures do use variables in a
  gradient, so they always set `backgroundColor` under `backgroundImage`. Event
  chips still paint bands with `clip-path` over solid fills.
- A `.tile` is its own stacking context (`isolation`), and a glass tile's
  `backdrop-filter` makes it the containing block for `position: fixed`
  children. Anything that must cover the screen from inside a tile (the wall
  keyboard in `ShoppingPanel`) is portaled to `<body>`.
- The font variables are on `<html>`, not `<body>`: `--font-display` and
  `--font-body` are defined at `:root` and must resolve there.
- Format dates through `dateFormat()` (`src/lib/intl.ts`, cached per locale
  and options), not `new Intl.DateTimeFormat` or `toLocale*String(…, opts)` in
  anything that runs per event or per day: building a formatter costs ~0.23 ms
  on the wall's CPU, and the calendar's per-event ones added up to ~900 ms of
  blocked main thread each time Home or Calendar rendered (2026-12-13).
- Measuring the real wall: its WebView's DevTools over adb (see "The wall
  tablet"), then CDP `Runtime.evaluate` with a requestAnimationFrame counter
  for frame rate and a `longtask` PerformanceObserver.

## Storage (what Hearth keeps itself)

- `src/lib/settings/dataDir.ts` resolves the directory: `HEARTH_DATA_DIR` (a
  Railway volume at `/data`), else `./.hearth-data` (replaced on every deploy).
  A fallback is looked at again every minute (2026-12-13: one failed look at
  the volume at start kept the whole process on the temp folder until the
  next deploy).
  `settings.json` is the family colors (spec D12) and the weather town;
  `allowance.json` is the
  parent-entered balances and the hashed parent PIN (spec D13); `timers.json`
  is the running timers and alarms; `amazon.json` is the Amazon list and its
  remembered products (spec D20); `spotify.json` is the Spotify sign-in
  (spec D16); `photos/` is below.
- `readDataFile(name, forWrite)`: a read for display treats an unreadable file
  as empty; a read that is about to be written back passes `forWrite` and
  throws instead, so a disk blip can't replace a file with an empty one.
- The container starts as root only so `scripts/docker-entrypoint.sh` can chown
  the volume, then drops to the `nextjs` user with su-exec. Keep it that way
  rather than setting `RAILWAY_RUN_UID=0`.

## Family photos

- `src/lib/photos/`: one resized JPEG per photo in `<data dir>/photos/` plus
  `photos.json` (the list, and the ids of photos someone removed). At most
  1000 photos, 4 MB each; in practice about 250 KB each.
- A paired device lists, views, adds (`POST /api/photos`, the browser shrinks
  the picture to 1600px first; Settings → Setup → Photos; both upload routes read the
  body through `photoBytes`, which stops at the size limit instead of taking
  the whole upload into memory first) and removes (`DELETE`, the
  "Don't show" control on Home). A removed id is remembered so the importer
  doesn't put it back; a person adding it again does.
- The bulk importer is `scripts/import-photos.mjs` (Windows Node, uses the
  `sharp` already in node_modules). It has its own bearer token, digest in
  `HEARTH_PHOTOS_TOKEN_SHA256` (unset = the import routes 404), guarded by
  `requirePhotosToken`. A photo's id is a hash of the resized bytes, so
  re-running adds nothing new.
- The Photos app on the home server (D:\Dev\photos, 2026-12-14) owns the wall
  now: its "On the wall" album is what the frame shows. It has its own token
  (a second digest in `HEARTH_PHOTOS_TOKEN_SHA256`) and uses the same import
  routes: `GET /api/photos/import` (ids, `taken` dates, `removed`), `PUT` to
  add, `GET /api/photos/import/<id>` to read one back (matching today's wall to
  its library once) and `DELETE /api/photos/import/<id>` when a photo leaves
  the album. That DELETE doesn't remember the id (`forgetPhoto`), so the album
  can add it again; "Don't show" on the wall is still remembered, and the
  Photos app takes those photos out of its album. Photos it didn't put here
  are left alone.
- Tapping the photo opens `PhotoViewer` (large, arrows, a strip of all of them,
  and "Don't show", which asks once more before removing).
  Its children (the clock) are `pointer-events: none`, so a tap there reaches the
  photo: a control put among them needs `pointer-events: auto` (2026-12-25, "Unwrap
  it again!" opened the photo instead).
- Home: `PhotoFrame` replaces the sky behind the clock when there is at least
  one photo, and dinner becomes a short banner under it. Photos that don't
  match the frame's shape are shown whole at the bottom over a blurred copy.
- Photos are never sent to ChatGPT (no MCP tool) or any outside service.

## Weather

- `src/lib/weather/`: Open-Meteo forecast (`client.ts`), kept in process memory
  ten minutes per place and served stale for up to two hours if the service
  stops answering. Fahrenheit; times in the household timezone.
- The town is chosen in Settings → Setup → Weather (`GET /api/weather/places?q=`, then
  `PUT /api/weather/place`) and stored in `settings.json` beside the colors, so
  `setColorOverride` and `setWeatherPlace` share one write queue and each keeps
  the other's data. `HEARTH_WEATHER_LAT/LON/NAME` are a fallback only.
- Only the town's coordinates (rounded to two decimals) and the typed search
  text leave Hearth. Don't send anything else to it.
- On Home: `WeatherLine` under the clock always; `WeatherTile` takes the school
  tile's slot when school isn't showing (family view only).

## Allowance (parent-entered; Greenlight has no API)

**No screen shows it since 2026-12-08** (Mitchell: "that didn't work out"): the
card and the Settings panel are deleted. The routes, `allowance.json`, the PIN
and the two connector tools remain and the rules below still bind them. Removing
them is a decision Mitchell has not made (spec D13).

- Greenlight offers a household no supported way to read balances (README →
  Allowance and Greenlight has the findings and sources checked 2026-11-20). Do
  not add private endpoints, scraping or a Greenlight login.
- `src/lib/allowance/`: `GET /api/allowance?viewer=<key>` returns a balance only
  to the kid it belongs to; everything else (`/unlock`, `PUT`) needs the parent
  PIN, checked server-side on every request and rate-limited (5 wrong per 15
  minutes, in process memory; a try is counted BEFORE the PIN is checked and
  taken back if right, or guesses sent at the same moment all got through).
  The MCP tools (`get_allowance`,
  `set_allowance_balance`) skip the PIN: the connector is already parent-only.
- Every balance has `source: "manual"`. If a synced source ever exists, add a
  value there and a different label; never present a typed amount as synced.

## The wall tablet (Fully Kiosk)

- Meswao "B3", Android 16, 1920×1080 landscape, LAN 192.168.1.122. Fully Kiosk
  Browser 1.61.4 (Plus) is its DEVICE OWNER and home app, with Android lock
  task on: the tablet refuses to open any other app (Settings included) while
  the kiosk is locked. `disableKioskExitGesture` is on, so no gesture opens
  the PIN dialog, and safe-mode boot is blocked (`mdmDisableSafeModeBoot`).
- The way in is Fully's REST API: `http://192.168.1.122:2323/<cmd>?type=json&password=…`
  (password in `~/.config/hearth-wall/config.json` on headless-server, mode
  600; never in the repo). Useful commands: `getDeviceInfo`, `listSettings`
  (all 405 setting keys and values), `setBooleanSetting?key=&value=`,
  `loadStartUrl` (reload Hearth, so the wall picks up a new build; only once `/health` is 200
  and the new build answers: during a deploy's restart it loads Railway's "Application failed to
  respond" page and stays on it),
  `unlockKiosk`/`lockKiosk`, `toForeground`, `getScreenshot`,
  `textToSpeech?text=`. To use an Android screen (Bluetooth, Wi-Fi):
  `unlockKiosk`, open it with adb, then `toForeground` and `lockKiosk`.
- adb: USB debugging is on and trusts headless-server's key. Plugged into the
  server, Windows adb sees it; `adb tcpip 5555` then lets WSL's adb `connect
  192.168.1.122:5555` (lost when the tablet restarts). `adb exec-out screencap -p`
  and `uiautomator dump` + `input tap` drive Android screens.
- **Every `getCamshot` can crash Fully** (2026-12-25, Mitchell via Penelope: the wall
  crashed during a song). 1.61.4 copies the camera's bitmap while the camera may be freeing
  it; the app aborts and the page reloads, stopping the music. All 222 crashes of 12-22 to
  12-25 were on its web server's thread, very roughly one per 2,000 stills (estimated). So the bridge fetches a
  still only while someone is talking to Penelope (`GLANCE_SECONDS` in `faces.py`), not three
  a second all day; don't add a steady use of it. `FACE_SWITCH_ENABLED` true makes the
  watch `steady` again, and the crashes come back with it unless Fully has fixed this. To
  count them: `adb shell dumpsys dropbox | grep data_app_native_crash`.
- Set on 2026-12-09: `microphoneAccess`, `protectedContent` (DRM),
  `webviewDebugging` on. Fully already had Android's microphone permission;
  the page's `getUserMedia` now opens. With WebView debugging on, the page's
  DevTools are reachable over adb (`adb forward tcp:9333
  localabstract:webview_devtools_remote_<pid>`, then `/json`).
- Still off: `websiteIntegration` (Fully's JavaScript interface, which
  `ScreenKeepers` calls). `autoplayAudio` on since 2026-12-09.
- Keep `disableVolumeButtons` OFF. With it on, Fully restores each stream's
  saved volume (music 7, TTS and DTMF 5) whenever one changes, and over the
  Bluetooth speaker's absolute volume those streams share one level, so it
  looped about 25 times a second and the speaker's volume bobbed up and down
  (found in `dumpsys audio`, 2026-12-09). If the volume misbehaves again,
  look at `adb shell dumpsys audio | grep -E "setStreamVolume|setAvrcpVolume"`.
- Its touchscreen takes a pen, so the browser reports `any-pointer: fine` and
  `useDeviceClass()` guessed "personal". The wall's `hearth.device` is set to
  `wall` (2026-12-09); a reset tablet needs it again.
- The WONDERBOOM switches itself off 15 minutes after the sound stops (its own
  rule, no setting; seen twice in the tablet's Bluetooth log, 2026-12-11/12)
  and only its button brings it back. So a wall-class screen never stops making
  sound: `src/lib/speakerKeeper.ts` (a 25 Hz tone at -30 dBFS, its own
  AudioContext, checked every minute), mounted by
  `SpeakerKeeper` in `ScreenKeepers.tsx`, on unless `hearth.speakerAwake` is
  `off` (Settings → Setup → Screens). It runs through the screen's off hours too.
  The speaker must stay plugged in. Tone only since 2026-12-15: the -66 dBFS
  hiss that ran beside it was heard as constant faint static (Mitchell via
  Penelope, volume 7/15). If the speaker starts dropping 15 minutes into a
  quiet stretch, that is the tone alone not counting as sound to it; find a
  sound outside the ear's sensitive range rather than bring white noise back.
  To see the link:
  `adb shell dumpsys bluetooth_manager | grep -E "rec\[.*(CONNECTION|AUDIO)_STATE"`.
- Sound goes to a paired WONDERBOOM 4 (Bluetooth, music profile only). An open
  microphone WITH echo cancellation puts Android in call mode and pulls every
  sound back to the built-in speaker, so on the wall the microphone opens
  without it (`Microphone.wantsEchoCancellation()` in `ember/audio.ts`). Its
  local prefs: `musicSpeaker` on, `emberWake` OFF (turned off 2026-12-11 so
  only the puck listens for her name; the wall still answers for it);
  "Hearth Wall" is the usual Spotify speaker.

## Git and deploy

- Windows checkout with CRLF files: WSL git shows everything modified. Use
  `git.exe` from WSL for status, commits and pushes in this folder.
- Workflow is the Dev-wide one: branch off `origin/staging`, squash-merge into
  `staging`, push `staging`, then `git push origin staging:main`. `main` has old
  PR merge commits, so merge `origin/main` into `staging` first when it's ahead.
- Railway project `hearth`, one service, production only, deploys `main`. The
  Dockerfile builder, the `/health` check (30 s) and the restart policy live in
  the Railway SERVICE SETTINGS, not in the repo: `railway.json` was removed on
  2026-11-20, ahead of Railway's config-as-code cutoff (2026-12-01). Change them
  in the dashboard or with the Railway MCP `update-service`. The entrypoint and
  the volume permissions depend on the Dockerfile build: if a build log ever
  shows Railpack instead of the Dockerfile stages, the builder setting was lost.
- The service has a volume, so each deploy has a few seconds of downtime (the
  old container stops before the new one starts).
- **The wall's page-load guard** (2026-12-14, Mitchell via Penelope: "the
  sound is coming out of the puck"): a full page load on the wall during a
  deploy's downtime (a `loadStartUrl`, or Next's hard navigation when a page
  change fails) got Railway's 502 page and stayed on it, 21:10 to 21:37 that
  night (no wall requests at all in the HTTP log), and with no wall the puck
  answered out of its own speaker. `public/wall-sw.js` is a service worker
  that `WallReloadGuard` (`ScreenKeepers.tsx`) installs on the chosen wall
  only: GET page loads that get no answer or a 502/503/504 are shown a
  "Hearth is updating" page that reloads itself every 5 s. Nothing is cached.
  It acts on `isChosenWall()`, not the hook: during hydration the hook says
  "not the wall", and acting on that unregistered the guard on every load.
  Other screens unregister it. A wall already stuck on an error page still
  needs one `loadStartUrl` to pick the guard up.
- An open screen keeps the build it loaded. Nothing in Hearth reloads it; Next
  does a full page load at the screen's next navigation (build id mismatch), so
  a wall nobody touches stays behind. To see what a screen is running, look at
  what it polls in Railway's HTTP log (RailQL
  `http{client_ua:"; wv)"} rollup count by path`): on 2026-12-08 the wall was
  still on the 2026-12-02 build hours after Ember shipped (no `/api/ember/*`).
- Which app a screen runs inside: `src/lib/screens.ts` writes
  `[screen] browser="…" inside="…"` to the deploy log once per browser per
  process, from the timers poll. `inside` is the WebView's `X-Requested-With`
  header (the kiosk app's package name), which the HTTP log doesn't keep.
- Enchanted Spoon's side of the integration (`backend/app/api/hearth.py`) lives in
  the enchanted-spoon repo and ships through that repo's own `/git` workflow;
  its rules and hooks don't load from here.

## ChatGPT connector (MCP + OAuth 2.1)

- URL to paste into ChatGPT (custom MCP server, OAuth):
  `https://hearth-production-e964.up.railway.app/api/mcp`.
- Code: `src/lib/mcp/` (config, stateless tokens, OAuth helpers, consent page,
  JSON-RPC server, tools), routes `src/app/api/mcp`, `src/app/api/oauth/*`,
  `src/app/.well-known/*`. JSON-RPC is hand-rolled (initialize, notifications,
  ping, tools/list, tools/call; GET/DELETE → 405), no SDK dependency.
- No database, so nothing is stored: DCR client ids are signed client records,
  confidential secrets are derived from them, codes (10 min) and tokens (access
  1 h, refresh 90 days from last use) are HMAC-signed with `HEARTH_MCP_SECRET`.
  Used codes, rotated refresh tokens and revocations are remembered in process
  memory only: after a restart an old refresh token works again until it expires.
  Accepted; the durable revoke is rotating the secret.
- Consent: the connect password `HEARTH_MCP_PASSWORD` (5 wrong per IP / 20
  overall per 15 min), or none for a browser holding the wall's device cookie.
  The local copy of the password and secret is in `.env.local`; Railway
  production has the same values.
- Kill switch: `HEARTH_MCP_ENABLED=0` (every connector route 404s). Disconnect
  everyone: set a new `HEARTH_MCP_SECRET` on Railway.
- Tools (30, plus four music tools that only Ember gets) call the same action functions as the wall's routes, so the
  allowlists hold (member calendars, read-set allowlist on edit/delete, the
  Tada! acting-member allowlist). A new wall route needs a tool or an
  `UNCOVERED_ROUTES` entry, or the build fails. Settings (colors) and the parent
  PIN are left out.
  `list_events` returns each event's `copies` (the real Google calendar/event
  ids behind a Hearth group's synthetic id).
- Deleting a repeating event deletes the WHOLE series (spec D2); Hearth never
  removes one date. The wall confirms first. The connector can't, so
  `delete_event` refuses a repeating event with 409 unless `whole_series: true`.
- Every Hearth event is on the family calendar (`FAMILY_CALENDAR_ID`,
  miller.family3416@gmail.com, owned by Maryann's account): `reconcileEvent` adds a
  family copy beside the assignees' own copies (spec D3, 2026-11-15). Her account
  doesn't have Mitchell's or the kids' calendars, so the family copy is where her
  reminders go (`suggested_copy` picks it when she isn't assigned).
- Reminder tools (`src/lib/calendar/reminders.ts` rules, `src/lib/google/reminders.ts`
  Google calls): Google keeps `reminders` private to each user, so the household
  token can't set anyone's alarms (spec D9's correction). These run as one
  person's own token, `GOOGLE_REMINDER_REFRESH_TOKEN` (Maryann; captured with
  `scripts/google-reminder-consent.mjs`, run under `railway run` because the
  Google client id/secret are only on Railway, not in `.env.local`), and refuse
  with "aren't set up" without it. The OAuth client's only registered redirect is
  the OAuth Playground (the household token came from there too), so the script
  uses it: she signs in, copies the Playground page's address into a file, and
  `finish <file>` sets the variable on Railway via stdin. Never put that address
  on a `railway run` command line: it runs through cmd.exe and `&code=…` launches
  VS Code. The only write is a PATCH of `reminders` alone with `If-Match` (etag) and
  `sendUpdates=none`, then a read-back. The "appointment" preset's 8 a.m. reminder
  is minutes before start, worked out in the event's zone; all-day and ≤ 8 a.m.
  starts are refused. `editEvent` rechecks after every edit and recalculates a
  stale preset (`reminders` in its result); phone reschedules only show up in
  `check_appointment_reminders`. The mock keeps reminders in memory.

## Home Base feed (Maryann's dashboard site)

- `GET /api/home-base/summary?date=YYYY-MM-DD&days=1..7`, read-only. Code in
  `src/lib/homeBase/` (`types.ts` is the contract). One envelope per source
  (`status`, `fetched_at`, `data_as_of`, `error`, `data`); each source has its own
  time limit and one failing source never fails the response.
- Auth: its own bearer token, digests in `HOME_BASE_TOKEN_SHA256` (comma list for
  rotation; unset = 404). Guarded by `requireHomeBaseToken` (listed in
  `check-route-guards.mjs`); the token opens nothing else and the device cookie
  doesn't open it. In-process limit 30 requests/minute. Make tokens with
  `node scripts/home-base-token.mjs <out-file>` (writes the raw token to the file,
  prints only the digest). Revoke: remove the digest on Railway.
- Sources: calendar (`getEventsWithStatus`, which reports skipped calendars and the
  stalest sync instead of hiding them), Tandem, Spoon, Tada! (today only; other
  dates answer `unavailable_for_date`; no counts or scores, spec D4), plus two
  apps Hearth reads only here: Homeroom `GET /api/home-base/summary` (school hours
  and Connexus lessons) and Every Cent `GET /api/home-base/budget-summary`. Each
  of those checks its own key (`HOME_BASE_KEY_SHA256` there); Hearth holds the raw
  keys in `HOMEROOM_HOME_BASE_KEY` / `EVERY_CENT_HOME_BASE_KEY` (URLs default to
  production; override with `HOMEROOM_API_URL` / `EVERY_CENT_API_URL`).
- Schema `2026-12-02.2` (Maryann's field requests): meals `remaining_uncooked_count`
  (the whole unscheduled, uncooked queue); chores `maryann_focus` from Tada!
  `GET /api/hearth/focus` (her focus cards + `top_overdue`; Hearth drops Tada's
  ratio/band, spec D4; if only that read fails the envelope is `partial`,
  `focus_unavailable`); Tandem `live_lesson` (true/false/null, Tandem's own flag);
  Every Cent gets `category_id=` for `HOME_BASE_WATCHED_CATEGORY_IDS` (default
  `8,39,13`, production's Groceries/Shopping/Dining out) and returns
  `watched_categories` + `next_payday`; Homeroom adds `deadlines` per child.
  Homeroom and Every Cent sections pass through as-is, so their new fields need
  no Hearth code. Bump `SCHEMA_VERSION` when the shape changes.
