# Hearth — Family Hub

**Status:** Living spec — reconciled with the codebase (Family Hub redesign, November 2026)
**Date:** August 2026; amended 2026-11-20 and 2026-12-08
**Working name:** Hearth (placeholder — rename freely, it appears nowhere user-facing except the PWA manifest)
**Names:** the meal planner is **Enchanted Spoon** (earlier drafts called it "MealGenie" — same app).

**Build status at a glance.** Phase 0 (shell, device auth, deploy) and Phase 1 (Calendar) are built. Phase 1.5 grew the calendar into a full read-write client — **create, edit, and delete** — on a **per-member-calendar** model, and added the **Settings** surface with customizable member colors. Phase 2 (Clean & Chores) is built and verified **against a mock**; the live Tada! integration is blocked on device-scoped endpoints Tada! does not yet expose (§5.2–5.3, `docs/tada-integration-requirements.md`). Phase 3 (Lists) is an unbuilt placeholder. Phase 4's Meals is live, and Shopping is live for reading the list and adding items (check-off, edit, remove and the Tada! supplies shelf are not built yet). Where this document once said "create only" and "no database," the sections below record what the code actually does and why the boundary still holds.

> **Amended 2026-11-20 — the Family Hub redesign.** The interface was rebuilt
> around what the family is doing instead of which app owns the data, and made
> to work on phones as well as the wall. What changed, and where it is recorded:
>
> - **Navigation and views:** §4 (five destinations: Today, Calendar, School,
>   Chores, Kitchen) and §4.0 (Today and the lens).
> - **Display constraints:** §6.1 (two layouts instead of one fixed canvas),
>   §6.3 (the lens replaces the calendar's member chips), §6.4 (shared and
>   personal screens; the idle return that replaced the timed view schedule).
> - **Design direction:** §7 (the token system and the evening theme; replaced
>   the same evening by the living-screen direction, see §7).
> - **Storage:** D1 and the new D13 (parent-entered allowance balances). Since
>   then the same volume also holds the weather town and the family photos
>   Home shows: display content, nothing Hearth computes on.
>
> The ownership boundary did not move: Hearth still computes and decides
> nothing. D4 (Maryann's surface shows one task, never the backlog) holds
> everywhere the cleaning task now appears, including Today.

> **Amended 2026-12-08 — personal pages, photos you can open, a screen that
> sleeps.** At Mitchell's request:
>
> - **Each person's page has something of their own** (§4.0): the kids get
>   fidgets in place of the allowance card, which is gone (D13); Maryann gets
>   her Tada! wins around her one task (D4's amendment); Mitchell gets his
>   Office at a glance (D14).
> - **The photo on Home opens** (§4.0): tap it to see it whole and browse the
>   rest.
> - **A screen can turn itself off on a schedule** (§4.7, §6.4).
> - **Repeating events** (D2): deleting one removes the whole series, and the
>   ChatGPT connector must now say so explicitly.
> - **Hearth has a voice, Ember** (D15): ask out loud for anything the wall can
>   do, plus timers, the lights and looking things up. It is meant to take the
>   place of the Alexa in the room.
> - **Ember plays music from Spotify** (D16), against Spotify's rule on voice
>   control, by Mitchell's decision.

---

## 1. What this is

A wall-mounted, always-on surface for the household's shared information in one place: the family calendar, Tada!'s cleaning and lists, and Enchanted Spoon's meal plan and shopping list.

It is **not** a fourth app in the household suite. Tada! and Enchanted Spoon own real data and real logic. Hearth owns none of it. It is a **client** — a second frontend, co-equal with the phone, that reads and writes three APIs and renders them for a screen six to ten feet away and a hand reaching up to it.

This is a change from the original framing. Hearth began as a read-only *display*; it is now an interactive *client* the family can run Tada! and Enchanted Spoon from without picking up a phone. What did **not** change is the ownership boundary: Hearth holds no household data (D1) and decides nothing. Decay ranking, "what to clean next," room logic, reward state, meal plans, shopping-list math — all of it is computed upstream. Hearth triggers and renders; it never computes or decides.

That boundary is the single most important thing in this document. Every time a feature request implies Hearth should **store household data, decide, or compute** something, that is a signal the logic belongs in Tada! or Enchanted Spoon and only its *result* belongs here. "Interactive" widened what Hearth can *trigger*; it did not widen what Hearth may *own*. (The one narrow thing Hearth does now persist for itself — a shared display preference, the family colors — holds no household data and no logic; see D1 and D12.)

### 1.1 Why it exists

The household currently runs a Skylight Calendar in the living room. Of its seven features (Calendar, Lists, Tasks, Rewards, Meals, Recipes, Photos), exactly one is in use: the calendar. Everything else duplicates — worse — what Tada! and Enchanted Spoon already do correctly for this family.

Hearth replaces the parts that are wrong and, where the household wants it, brings the parts that work — Tada!'s cleaning guidance, Enchanted Spoon's shopping list — onto the wall itself rather than only mirroring them. The wall keeps the calendar that already works and becomes a place you can *act*, not only look.

### 1.2 What it is not

- Not the task engine — Tada! is. Hearth is one of its windows.
- Not the meal planner — Enchanted Spoon is. Hearth is one of its windows.
- Not a calendar application. Google Calendar is.
- Not a replacement for the phone apps, and not their inferior twin either — the same clients, on the wall, for when your hands are full and your phone isn't.
- Not a place where new household logic gets written.

---

## 2. Locked decisions

These are settled. A future build session should not relitigate them without an explicit spec amendment. Several carry an **amendment history** — the record of how a decision moved as the wall went from display to client, and (in D2/D3) as the calendar's storage model was reworked. Read the amendments; they are the reasoning, not footnotes.

**D1 — Hearth has no database. Its only persisted state is two small files.**
*(Amended in the client rework — was "no database … configuration lives in environment variables," full stop. Amended 2026-11-20: a second file, the allowance balances, D13.)*
No schema, no migrations, no ORM, no household data at rest. Configuration lives in environment variables. The **one** exception is a single small JSON file holding the customizable family colors (D12): a shared *display preference*, not household data and not logic — it decides nothing and nobody's calendar, task, or list depends on it. It lives at `HEARTH_DATA_DIR` (a Railway volume, so it survives redeploys and every device reads the same colors) and degrades to in-process memory when no volume is set. If a phase appears to need persistence for anything *else*, stop and reconsider whether the state belongs in Tada! or Enchanted Spoon. A client that can *trigger* an upstream write is not a store — see D11.

**D2 — Google Calendar is the system of record. Hearth may create, edit, and delete events.**
*(Amended twice. Phase 1.5 first: "…does not build a calendar. It reads one." → "Hearth may create events." Client/per-member rework second: create-only → **create, edit, and delete**, with recurring events the one carve-out.)*
Hearth does not build a calendar and maintains no copy of anything. Google holds the data; phones use the Google Calendar app; widgets and notifications come from Google for free. This is driven by a hard platform constraint: PWAs cannot provide home-screen widgets on iOS or Android, so a custom calendar would mean no phone widget or two native apps. Google already ships widgets, notifications, natural-language entry, voice assistants, and offline support on both platforms — at zero build cost.

What changed, and why the create-only line was loosened: the original amendment forbade edit and delete because editing a *recurring* event opens the this-instance / this-and-following / all-events question, plus multi-editor conflicts, and none of that is what a wall is for. The resolution keeps that carve-out and nothing more:

- **Non-recurring events can be created, edited, and deleted from the wall** — including events made on a phone (they are allowlisted against the calendars Hearth reads and re-checked server-side; a synthetic wall id is never accepted).
- **Recurring events can't be edited on the wall.** Attempting to returns "Edit repeating events on your phone." The series question stays where it belongs.
- **A recurring event can be deleted, and only as a whole series** *(recorded 2026-12-08; the wall has offered "Delete every repeat?" since the Family Hub redesign)*. Hearth never removes a single date. That holds whether Hearth or a phone made the series: for a phone-made one the server deletes the series the tapped date belongs to, not the date. The ChatGPT connector can't show the wall's confirmation, so its `delete_event` refuses a repeating event unless it is told `whole_series: true`; one mistaken call would otherwise erase every occurrence from everyone's calendar with no undo.
- **Conflicts are last-write-wins** as Google resolves them. Hearth attempts no merge and holds no copy to reconcile.

**D3 — Assignment decides both an event's color and where it lives (per-member calendars; fan-out on write, de-dup on read).**
*(Amended twice, and this is the larger of the two calendar reworks. Phase 1: "color determined by the owning calendar." Phase 1.5: "color from member tags on a chosen calendar, stored in `extendedProperties.private`; two members render half-and-half." Per-member rework: the "which calendar" picker is **gone** — assignment now determines the calendars too.)*

The load-bearing idea survives untouched: **member color is the primary information channel, and a shared event reads as color bands.** What changed is the storage model beneath it.

- **Each member owns their own Google calendar.** There is no calendar picker. "Where an event lives" is *derived from* "who it concerns."
- A **whole-family event** ("Family" — the default assignment, everyone) is **one** event on the shared family calendar, and renders in the family/"everyone" color.
- An event assigned to a **subset** of members fans out into **one copy per assignee's own calendar**, all linked by a shared `hearthGroupId`. The wall reads every member calendar plus the family calendar and **de-dups the copies back into one banded chip** (hard-edged bands, not a blend — up to three; four or more collapse to the single "everyone" treatment). Because each copy lives on its assignee's own calendar, it inherits that person's real Google color natively on their phone — the wall and the phone agree without Hearth forcing a per-event color.
- *Amended 2026-11-15:* the **family calendar holds every Hearth event.** A subset event also gets a copy on the family calendar (same `hearthGroupId`, so the wall still shows one chip), beside each assignee's own copy. Maryann works from the family calendar, and her own reminders (D9's correction) can only sit on a calendar her account has; the members' calendars aren't shared with her. A plain, untagged phone-made event edited on the wall stays where it is (no group id to fold a family copy back into its chip). Phone-made events on a member's calendar are not copied: there's no background sync.
- **Editing an assignment re-reconciles the fan-out:** copies that should stay are patched, missing ones are created, and only then are the ones that should no longer exist deleted (the event is never deleted into nothing). Deleting removes every copy by its `hearthGroupId`.
- **Untagged events fall back to their owning calendar's color** — a member's own event reads in their color, an untagged event on the family calendar reads "everyone." This is exactly the Phase 1 behavior, so every pre-existing and phone-made event keeps rendering the way it does today, with no backfill.

Hearth's own metadata — `hearthGroupId`, `hearthMembers`, `hearthCountdown`, `hearthOwner` — rides in `extendedProperties.private`: arbitrary key/value data Google persists, returns on read, and never shows in its own UI. It behaves like an internal tag while requiring no database and no sync layer, which is why the fan-out does not violate D1.

Member colors are no longer hard-locked to a person. Defaults are set in `globals.css` / the `MEMBERS` config, and every member color (plus the family color) is **customizable at runtime in Settings** (D12).

**D4 — Maryann's surface guides one task at a time; it never shows the backlog.**
*(Amended in the client rework — was "shows what is done, not what is left," from when the wall was display-only. The amendment sharpens this decision; it does not loosen it.)*
This is the most consequential design decision in the project and the one most likely to be quietly reversed by a well-meaning future change.

Tada! exists because a list of everything that needs doing produces paralysis. Its core principle is *guide, don't list* — one task at a time, surfaced by decay, via focus session. The original decision protected that principle by keeping Maryann's tab to done-today only, reasoning that "a wall is a list, so any undone task on the wall rebuilds the paralysis."

That reasoning was half right. The enemy is the **list**, not the **presence of an undone task**. The focus session is the *anti*-list: it shows one thing — the task decaying fastest, optionally scoped to the room she is standing in — and nothing else. Bringing *that* to the wall is bringing the cure, not the disease. It is the single feature that made Tada! worth building, and running it from the wall is exactly what "use Tada! solely from Hearth" means.

So Maryann's surface — the **Clean** view (§4.2) — has two parts:

- **The session.** The next task by decay, one at a time, with a room picker. Complete it, the next fades in. This is a write (§5.3). Tada! chooses the task; Hearth only renders and completes.
- **Done today.** The celebration, unchanged: completed tasks accumulate as they land — no denominator, no progress bar, no percentage.

What stays permanently forbidden, and is the real content of this decision: **no ranked backlog, no full to-do list, no denominator, no "N remaining," no "up next" beyond the one current task.** If a change to the Clean view makes the *quantity* of undone work visible, that change is wrong no matter how much empty space it fills. The wall guides and celebrates. It never tallies what's left.

**D5 — The Chores view shows what is left, and the kids can check it off there.**
*(Amended in the client rework — the kids' view is now its own sidebar item, "Chores," and completion is no longer the *only* write. See D11.)*
The asymmetry with Maryann's surface is intentional and is not an inconsistency. The kids' surface inside Tada! is already a list — they don't have the paralysis problem, they have a tracking problem, and a chore list you can't check off is just nagging. The wall becomes their primary surface so they stop tracking on their phones.

Kid completion is one of Hearth's write paths, and the original one. It now shares its mechanism with Maryann's session completions (§5.3) rather than standing alone.

**D6 — Enchanted Spoon: Meals is read-only; Shopping List is read-write.**
*(Amended in the client rework — was "MealGenie integration is read-only"; the "Recipes" view is replaced by "Shopping List." The rename landed with Phase 4's Shopping view; see §4.)*

- **Meals** shows the current week's plan and lets you tap a meal to open its card — ingredients and recipe — the same Meal Planner view Enchanted Spoon already renders. Read-only. Editing the plan (assigning or swapping meals) stays on the phone; the wall reads the plan and reads recipe detail, nothing more.
- **Shopping List** is a full read-write client of Enchanted Spoon's list: check items off, add, remove, edit — live-synced. Enchanted Spoon remains the single source of truth and holds all list logic; every change writes straight to its backend. This is a deliberate exception to the old read-only rule, and it is safe precisely because Enchanted Spoon was built to receive these writes — Hearth still stores and computes nothing.

What remains out of scope: writing to the **meal plan** itself. Assigning recipes to days needs per-user planning judgment that belongs on the phone. Reading the plan and its cards does not.

*Amendment, 2026-12-14 (Mitchell: Maryann wants to reorder the meals from the wall):* the plan takes two writes from the wall, both mirroring the Meal Planner's own actions on entries already planned: **mark cooked** (shipped with Phase 4) and **reorder** (Kitchen → Arrange: each meal moves a place earlier or later; `PUT /api/hearth/meals/order`, see `docs/enchanted-spoon-integration.md`). Choosing which meals are on the plan (adding, removing, swapping) and un-completing still stay on the phone.

**D7 — Test on spare hardware before touching the Skylight.**
Hearth is a URL. It runs in any browser. Build it, run it on a spare tablet or a leftover browser tab for two weeks, and find out whether a wall display is something this house uses or something that seemed good at 7am walking past the couch. Hardware comes last, in Phase 5, and only if the thing earns its place.

**D8 — If the Skylight is used, disable the launcher. Never wipe or flash it.**
There are no public firmware images for these devices and Skylight support declines to provide them. A failed flash is an unrecoverable brick. `pm disable-user com.skylight` is reversible with one command; a bad `dd` is not.

**D9 — Reminders are per-calendar, and that imprecision is accepted — but the per-member fan-out narrows its blast radius.** *(Added in Phase 1.5; amended in the per-member rework.)*
Google fires reminders to everyone subscribed to the owning calendar with notifications enabled, not to a set of tags. Under the earlier single-calendar model this meant a reminder on Lincoln's appointment pinged the whole household. Under the per-member fan-out (D3), an assigned event's copy lives on **each assignee's own calendar**, so its reminder lands with that person — closer to correct for free. A **whole-family** event on the shared family calendar still notifies everyone subscribed, and that residue is accepted.

*Correction (2026-11-15):* the premise above is wrong. Google keeps an event's `reminders` private to each user ("the event's reminders for the authenticated user"); they are not shared with a calendar's subscribers. The wall writes as the household account, so a reminder set on the wall is the household account's own and alarms nobody else; the people on the calendar get their own calendar's default notifications. The ChatGPT connector's reminder tools (`get_event_reminders`, `update_event_reminders`, `check_appointment_reminders`) therefore act as **Maryann's own account** (`GOOGLE_REMINDER_REFRESH_TOKEN`), patching only `reminders`. The wall's Reminder field is unchanged for now.

The alternative — real Google attendees instead of extended properties — would notify each person individually and correctly, but generates invitation emails and RSVP prompts for every piece of family logistics and needs email addresses for the kids. Too noisy for the value. Accepted as-is; switching the mechanism later is a contained change to the read and write paths, not a redesign.

**D10 — Countdown is a Hearth-only flag.** *(Added in Phase 1.5.)*
Stored as `hearthCountdown` in `extendedProperties.private`, rendered by Hearth (a live days · hours · minutes · seconds countdown in the main header while the calendar is open), ignored by Google. Countdown and repeat are mutually exclusive — counting down to a recurring event means counting to the next occurrence, a different feature — and the create/edit path rejects a request that sets both.

**D11 — Hearth is a client, not a display. It writes.** *(Added in the client rework; write list extended by the calendar rework.)*
The wall is a full interactive surface for the calendar, Tada!, and Enchanted Spoon, co-equal with the phone — the family can manage events, run cleaning sessions, check off chores, flag low supplies, and manage the shopping list without picking up a device. Every write goes straight to the owning upstream; Hearth keeps no local state and reconciles nothing (the color file in D1/D12 is a display preference, not a write to household data). This does not weaken D1: the difference between a display and a client is whether it can *trigger* upstream actions, not whether it *holds* household data.

The write actions are a deliberately short, closed list:

- **Event create, edit, and delete** (Google Calendar, D2 — non-recurring only).
- **Task completion and its undo** (Tada!, D4/D5).
- **Supply flag-low** (Tada! — a *single* Tada! write; its effect on the Enchanted Spoon shopping list is Tada!'s own backend fan-out, not a second write Hearth makes, §4.6/§5.3).
- **Shopping-list items** — check, add, remove, edit (Enchanted Spoon, D6).
- **Meal plan entries** — mark cooked, and reorder (Enchanted Spoon, D6; reorder added 2026-12-14).
- **Color settings** — the shared display preference (D12), the only write that lands in Hearth's own file rather than an upstream.

Any write beyond this list is a spec amendment, not a small addition. This note is the record of every time it has grown.

**D13 — Allowance balances are parent-entered and kept by Hearth.** *(Added 2026-11-20. Amended 2026-12-08: no screen shows them any more.)*
*Amendment, 2026-12-08:* the allowance card on a kid's page and its panel in Settings were removed at Mitchell's request ("that didn't work out"); a kid's page has fidgets there instead (§4.0). What is left is the server side: the routes, `allowance.json` with any amounts and the PIN already entered, and the connector's two tools. Nothing on a screen reads them. Removing those too is a separate decision, not yet made; until then the rules below still bind that code.

The decision as made:

The kids' money is on Greenlight, and Greenlight gives a household no supported way to read balances: no consumer API, no aggregator listing, and terms that forbid scraping (README → Allowance and Greenlight records what was checked). So that the kids can still see what they have, a parent types the amount in, and Hearth stores it.

This is the first *household data* Hearth holds, and D1's test ("stop and reconsider whether the state belongs in Tada! or Enchanted Spoon") was applied: it belongs in neither, because no upstream has it. The exception is kept as narrow as the color file's:

- **One amount per kid**, with when it was entered and an optional short note, in `allowance.json` beside the color file. No transactions, no history, no allowance schedule, no arithmetic. Hearth still computes nothing.
- **Never presented as synced.** Every balance carries `source: "manual"` and the screen says "A parent entered this <date> · Not synced with Greenlight" every time. A synced source, if one ever exists, is a new `source` value with its own label.
- **Who sees what is enforced by the server, not the page:** a kid's lens gets that kid's balance only; no lens, an adult's lens and a sibling's lens get no amounts; all balances together, and any change, need the parent PIN (hashed in the same file, rate-limited). The shared wall keeps the amount covered until tapped.
- **No private Greenlight endpoints, scraping or Greenlight credentials, ever.**

Widening this file (a ledger, chores-for-money, automatic allowance) is a spec amendment, and most of those ideas belong in Tada!, which owns reward state.

**D14 — The Office on Mitchell's page is a glance that Mission Control pushes, and it carries no one's words.** *(Added 2026-12-08.)*
Mitchell's business runs through Mission Control's Office (AI staff on the home server). His page on Hearth shows it at a glance: who is working, and how many questions and approvals are waiting on him. Two things shape it:

- **Mission Control calls Hearth, never the reverse.** Mission Control is reachable only on the home network's private tailnet, and making it public is not Hearth's call. So it posts a small summary to `POST /api/office/glance` about once a minute, with a token that can do nothing else; Hearth keeps only the latest, in memory.
- **No free text.** The summary is first names, job titles, presence and two counts. No task titles, no drafts, no client names, no messages: this is a family screen in the living room, and the business's content stays in Mission Control. Adding a text field to the summary is a spec amendment. Acting on anything happens in Mission Control; on Mitchell's own devices the tile links there, and the wall (which can't reach it) shows no link.

The tile shows only on Mitchell's lens. The lens is attribution, not authentication (§6.3), which is the other reason the summary carries nothing sensitive.

*Amended 2026-12-14 (Mitchell): his page shows Mission Control's notifications, and the Office tile comes off it.* Notifications are the one exception to "no free text", and only these rules keep it safe on a family screen on a public host:

- **Only notifications.** Mission Control's own notification system, of the kinds an explicit list in its config allows (Mitchell fills it; a kind not on it is never sent). Never an inbox item, a session, a draft or a message.
- **The same push.** Mission Control posts its whole current list to `POST /api/office/notifications` with the glance's token, on every change and about once a minute; the list replaces the last, and a notification leaves the wall when Mission Control stops sending it.
- **Known fields and limits.** `{id, title, body?, level, at}`, level `info` / `attention` / `urgent`; 20 at most, titles 80 characters, bodies 160, one line each. Hearth keeps only these fields, in memory, never on disk, and never logs the text.
- **Mitchell's page only** (`lens.office`), read-only (the wall can't reach Mission Control, so nothing dismisses), kept out of the record of use, and never a connector tool, one of Penelope's tools or part of the Home Base feed.

*Amended 2026-12-18 (Mitchell): "send messages to the wall … Penelope would say it over the wonderboom", to goof around with the family.* The second text Mission Control may send, and the only one the room hears:

- **Typed by Mitchell, said by Penelope.** Mission Control posts `{text}` to `POST /api/office/say` with the glance's token. Hearth hands it to the wall as a turn to follow, and the bridge says it word for word in her voice. Claude never sees it, so a message can't be taken as a request ("turn off the lights" in a message is only said).
- **Limits.** One line, 1 to 300 characters, six a minute. Only while a wall is open (409 otherwise, so Mission Control can say it went nowhere). Hearth never logs or stores the text; the bridge's record of use keeps it with the turn, on the home server, like any reply.

The glance itself keeps its rule: it has no free text. With its tile gone nothing shows it; whether to retire the route and Mission Control's push is Mitchell's decision.

**D15 — Ember is Hearth's voice: it can do what the wall can do, and little else.** *(Added 2026-12-08.)*
Mitchell asked for Hearth to replace the family's Alexa. The assistant is called **Ember** ("Hey Ember"), a microphone button in the bar on every screen. What shapes it:

- **Two halves, and the home server stays closed.** Speech recognition, the assistant and the voice run on the home server (the *bridge*). Hearth holds the *hub*: it takes a recording from a screen, hands it to the bridge and streams the answer back. The bridge calls Hearth, long-polling for work; nothing on the internet calls the home server. Turns live in memory only and recordings are never written down. The contract is `docs/ember.md`.
- **A closed set of tools.** Ember can use the wall's own actions (calendar, chores and cleaning, meals, shopping, the school day, weather), timers and alarms, the lights, and web search. It cannot see the allowance, set anyone's reminders, read the photos, or reach anyone's email or the business. It runs the same action functions as the wall and the ChatGPT connector, so every allowlist holds (who may complete whose chore, which calendars can be written). Widening the set is a spec amendment.
- **It answers to a shared room.** Anyone in the room can speak to it, kids included, and "who's looking" is at most a hint about who is asking. So it is given nothing that a child or a visitor shouldn't be able to trigger by voice: no purchases, no money, no messages sent as a parent. Buying things by voice is not built; there is no supported way to order from Amazon for a household, and a voice in the living room is the wrong thing to hold a card.
- **Listening is a choice made on each screen.** By default Ember hears nothing until its button is tapped. "Listen for Hey Ember" is a per-device setting, off until someone turns it on. While on, the screen's microphone stays open and each thing it hears is sent through Hearth to the bridge, which transcribes it and drops it unless it begins with the name. Nothing shows on screen and nothing is kept for speech that wasn't for Ember. The setting's own text says this in plain words.
- **Timers belong to Hearth, not to the bridge.** A timer or alarm is kept in Hearth's data folder, shows as a chip on every screen and rings on every screen until someone taps Stop. They work with the bridge down, and the ChatGPT connector can set them too. A ringing timer wakes a screen that is in its off hours (§6.4).
- **When the bridge is down** the microphone is greyed and says so; nothing else on the wall is affected (§6.2 holds for Ember as for every other source).

**D16 — Ember plays music from Spotify, knowing Spotify's policy says not to.** *(Added 2026-12-08.)*
Mitchell asked for music by voice, Spotify preferred. What shapes it:

- **The decision.** Spotify's Developer Policy (III.3) forbids an assistant that lets a person control Spotify by voice, with no exception for a private household. Mitchell was shown the clause and the alternatives (radio by voice with Spotify by touch only; no Spotify) and chose Spotify by voice. The accepted risk is Spotify switching the household's developer app off, which ends music and nothing else. Nobody but Mitchell changes this decision.
- **Kept as small as the request allows.** The music tools are Ember's alone; the ChatGPT connector has none. Hearth asks Spotify for playback permissions only (state, control, and `streaming` so a screen can be a speaker): not the library, playlists or history. Nothing of Spotify's is stored beyond the sign-in itself (`spotify.json`: the refresh token, the account's name, the usual speaker).
- **Hearth plays nothing itself.** It asks Spotify to play on a speaker the account can see. Which one: the speaker named; else the household's usual one (Settings); else the one music is on; else the only one; otherwise Ember asks.
- **A family screen.** A song marked explicit is not picked by name unless `HEARTH_MUSIC_EXPLICIT=1`. The now-playing sheet shows the cover and title with "On Spotify", as Spotify asks.
- **A screen can be a speaker.** "Play music on this screen" is per device and off by default. It is the one place an upstream token reaches a browser: Spotify's in-page player cannot start without the account's hour-long access token, so a paired screen with the switch on may fetch it (`GET /api/music/token`). The refresh token never leaves the server.
- **The sign-in expires.** Spotify ends it about six months after it was made. Settings shows the date.

**D17 — The wall has a Lights page for the Govee lights.** *(Added 2026-12-08, Mitchell: "add a dedicated page on the wall for govee controls".)*
- **Hearth calls Govee itself.** The page reads and changes the lights through Govee's developer API from Hearth's server, with the household key in `GOVEE_API_KEY`, not through the home server: the lights stay usable from the wall when the bridge is down. The key never reaches a browser. Ember keeps its own light tools in the bridge, with the same key.
- **Rooms come from names.** Govee's API has no rooms, so a room is a light's name without its trailing number. Renaming lights in the Govee Home app is how rooms change; Hearth stores nothing about them.
- *Amended 2026-12-13 (Mitchell: "Add the Christmas lights in the living room to the light controls"):* **lights on a smart plug are lights.** A Govee plug whose name says it is a light ("Christmas Lights") is listed with the lights and only switches on and off; a plug named anything else is never touched. Its name doesn't say its room, so one short table in the code (`LIGHT_ROOMS`, the same in Hearth and in the Ember bridge) puts it in the living room, and "Living room light" now reads as the room "Living room". Still nothing stored: the table is code, keyed by the name given in the Govee app.
- *Amended 2026-12-30 (Mitchell, via Penelope: "change what the lights do for each mode. On or off, brightness"):* **the modes are the family's to change.** What each mode does (per light: on, off or left alone, brightness, white or color) is kept in Hearth's data dir, and the wall's buttons, the schedules and Penelope all use it.
- **Light on Govee's limits.** The page polls only while it is on screen, and the server shares one short cache among every screen.
- **Not in the ChatGPT connector.** Switching the house's lights is the wall's and Ember's; widening that to the connector is a spec amendment.

**D18 — The wall switches to whoever is standing in front of it.** *(Added 2026-12-13, Mitchell: "Ideally camera would detect motion, determine who's there, swap to their page." He and Maryann agreed to the kids' faces being learned.)*
- **Faces are learned on the home server, nowhere else.** Each person is taught once at the wall (Settings → Faces). The home server keeps a face print per person (numbers that can't be turned back into a picture) in its own folder; "Forget" deletes it. No picture is ever written, and Hearth learns only who is known and how many looks it took.
- **The camera watches only while a wall is awake** and someone has been taught; it is off in the screen's off hours.
- **A person seen is a lens, not a login.** The wall shows their page (spec §6.3: attribution, not auth). Touching the wall always wins: the camera never switches a screen someone touched in the last 20 seconds, or one holding a recipe or Penelope's answer. When they leave, the wall goes back to the family view only if the camera chose the person. Two people in front: the family view.
- **Never to ChatGPT or any outside service.** Faces join photos and voices: no connector tool, no upstream call.

**D19 — Packages on the way, from Mitchell's own mail.** *(Added 2026-12-14, Mitchell: "Build packages tile. Read mj.miller3416@gmail.com for emails. Omit my info@ emails from the scans.")*
- **Read on the home server, never on Railway.** A small reader there (`home-server/packages/`) holds the only Gmail sign-in (read-only scope) and posts a summary to Hearth with its own key, the way the Office glance is pushed (D14). Hearth never reads mail and holds the latest summary in memory only.
- **Known fields only, and nothing that could spoil a gift.** For each package: the carrier, the status (ordered, on the way, out for delivery, running late, delivered) and the expected day or range. No item names, tracking numbers, addresses or senders. The store's name only when the home server's config turns it on (off by default). A new field is an amendment here, on both sides.
- **One mailbox, and not the business's.** Only the personal account named in the reader's config; mail to or from the business address is left out of every search and dropped if it gets through. The addresses live in the reader's config, not the code.
- **On Mitchell's page only** (`lens.office`), once Hearth has the reader's key. Never a connector tool, never one of Penelope's, never in the Home Base feed.

**D20 — An Amazon list, not an Amazon cart.** *(Added 2026-12-30, Mitchell: "I need Penelope to be able to add things to our Amazon cart".)*
- **Hearth never signs in to Amazon or browses it.** Amazon has no cart API for a household and answers automated browsers with a bot check (tried that day; disguising the browser was ruled out). So a thing asked for by voice goes on Hearth's own list, and a person opens each one in Amazon and adds it there. Nobody can spend money by talking.
- **The second list Hearth stores itself** (`amazon.json`; the first exception to D1 for household data beyond D13): the names, amounts, and the product link a person chose for each name, so it is chosen once. Groceries stay Enchanted Spoon's (D6).
- *Amended 2026-12-30 (Mitchell: "I want it to automatically add it to our cart"):* **a parent's iPhone can text the list to Amazon's own Alexa Shopping**, which fills the cart. Hearth hands the shortcut the text (its own token, one route) and never contacts Amazon. Every text says "Don't buy anything". Only what a parent asked for by voice, or said yes to on a screen, is texted; a kid's or an unknown voice's waits. Each thing is handed over once: a text that fails is sent again by hand, never by itself.
- **On the Kitchen page, only while it holds something.** The wall shows the names; the Amazon links are on phones and computers.
- **Penelope and the ChatGPT connector** may read, add and remove. Choosing a product is done by a person. Both are told to say "on the Amazon list", never "in the cart".

**D12 — Family colors are customizable, and that preference is Hearth's one piece of persisted state.** *(Added in Phase 2. As of D13 it is one of two.)*
Member color is load-bearing (D3, §7), so the household can tune it. The Settings view (§4.7) lets anyone recolor each member — and the shared "Family" color — from a fixed set of swatches. The choice is written to the single shared file in D1 (`HEARTH_DATA_DIR`) and injected as CSS custom-property overrides at first paint on every device, so the wall and a phone/laptop always agree and there is no recolor flash. This is the deliberate, bounded exception to "no persistence": it holds a preference, not household data, and nothing computes on it. Swatch set, the write path, and the fallback-when-no-volume behavior are all fixed; widening this file to hold anything else is a spec amendment.

---

## 3. Architecture

### 3.1 Shape

```
                    ┌──────────────────────┐
                    │   Hearth frontend    │
                    │  Next.js on Railway  │
                    │  (no DB; one shared  │
                    │   colors file only)  │
                    └──────────┬───────────┘
                               │  reads + writes
             ┌─────────────────┼──────────────────┐
             │                 │                  │
   ┌─────────▼──────┐ ┌────────▼────────┐ ┌───────▼────────┐
   │ Google Calendar│ │    Tada! API    │ │ Enchanted Spoon│
   │      API       │ │  (mock-first —  │ │      API       │
   │ per-member cals│ │  endpoints not  │ │  meal plan ·   │
   │  + shared fam; │ │  yet live) ·    │ │  cards (read) ·│
   │  1 household   │ │ clean session · │ │  shopping ↕    │
   │  OAuth token;  │ │ rooms · lists · │ │                │
   │ create/edit/   │ │ completions ·   │ │                │
   │ delete ↕       │ │ supplies ↕      │ │                │
   └────────────────┘ └─────────────────┘ └────────────────┘
```

Consistent with the existing stack: Next.js (16, App Router) frontend, Railway deploy from a Dockerfile, single-branch auto-deploy. No FastAPI backend of its own — Next.js route handlers are sufficient and keep secrets server-side.

### 3.2 Why route handlers, not client-side fetching

All three upstream APIs need credentials that must never reach the browser, because the browser in question is a wall-mounted tablet in a living room that guests walk past. Every upstream call goes through a Next.js route handler that holds the token server-side and returns only the shaped data the view needs. This applies to writes as well: event create/edit/delete, task completions, and shopping-list mutations post to Hearth route handlers, which attach the credential server-side and forward to the upstream — the browser never sees a token or calls Google/Tada!/Enchanted Spoon directly.

Authorization is enforced in the route and page logic, **not** in middleware. There is deliberately no `middleware.ts`/`proxy.ts`: App Router middleware can be bypassed by crafted `.rsc` and segment-prefetch URLs that resolve to the same route without matching the middleware rule (CVE-2026-44575 / -45109). The `app/(protected)/layout.tsx` server component gates every page (its check runs during RSC render, covering the `.rsc` variants); every route handler calls `requireDevice()` as its first statement, before parsing a body. This also gives a natural place to implement the stale-data behavior in §6.2.

*(Added 2026-11-14 — ChatGPT connector.)* Hearth also serves an MCP server at `/api/mcp` with its own OAuth 2.1 authorization server, so the household can run the wall's actions from ChatGPT. It is a **second client of the same actions**, not new capability: each tool runs the same server-side action function as the wall's route handler, so D11's closed write list, the member-calendar model (D3), the recurring-event carve-out (D2) and the acting-member allowlist (§5.3) apply unchanged. It authenticates with an OAuth access token instead of the device cookie (consent needs a connect password, or the wall's own browser), and keeps no state at rest (signed tokens, so D1 holds).

### 3.3 Deployment

One Railway service in the existing project. Environment variables carry all configuration and secrets. The single new piece of infrastructure is an **optional persistent volume** mounted at `HEARTH_DATA_DIR`, which holds only the shared colors file (D1/D12); with no volume, colors fall back to in-process memory and simply reset on redeploy. No database, no ORM, no schema.

---

## 4. Views

> **Amended 2026-11-20.** The six per-app destinations below were regrouped
> into five, by activity:
>
> | Destination | Holds | Was |
> |---|---|---|
> | **Today** (`/`) | everything for today, with the everyday actions in place (§4.0) | new |
> | **Calendar** | §4.1 | Calendar |
> | **School** | the kids' Tandem week | Schedule |
> | **Chores** | §4.3 (Kids) and §4.2 (Cleaning) as two modes | Clean, Chores |
> | **Kitchen** | §4.5 beside §4.6 | Meals, Shopping |
>
> The Lists placeholder (§4.4) left the navigation until it is built. The
> sections below still describe each view's rules; read "sidebar" as the rail
> on a wide screen and the tab bar on a phone.

### 4.0 Today and the lens *(added 2026-11-20)*

**Today** is where every screen starts and where a shared screen rests. It
answers "what matters today" from every source at once: today's events and
what's coming up, the kids' school day (now and next), the kids' chores with
their check targets, the one next cleaning task with its Done target (D4: one
task, never a count), tonight's dinner with its recipe one tap away, and the
shopping list with its add field. Each card is its own source with its own
loading, not-connected and stale states (§6.2).

**The lens** is the app's one "who's looking" choice (§6.3). Nobody selected is
the family's day. A kid's lens leads with their school day and their chores.
An adult's lens narrows the calendar to their events and the family's.

**Each person's page has one thing that is theirs** *(2026-12-08)*:

- **The kids: fidgets.** A small tray of things to spin, pop and swing, brought
  over from Drift (Mitchell's fidget app). They are toys: nothing is scored,
  saved or sent anywhere, and sound is off until the kid turns it on. This
  took the place of the allowance card (D13).
- **Maryann: Tada!.** Her one next task with its Done (the same guided session
  as everywhere else, D4), and around it what Tada! celebrates: the days in a
  row she has shown up, what she has done today and this week, her badges.
  Every number counts up. See D4's note below.
- **Mitchell: the Office.** His staff at a glance (D14).

**D4 on Maryann's tile.** The tile adds numbers to her surface for the first
time, so the rule is restated for it: a number may appear only if it can never
tell her how much is left. Done today, done this week, minutes of care, a
running streak and earned badges qualify; anything with a denominator, a
target, a "remaining" or an unearned badge does not. A streak that has ended is
not mentioned at all. Tada!'s `GET /api/hearth/me` is built to the same rule and
its tests pin the exact fields.

**Personal pages** *(2026-12-14, from Mitchell's review of the wall)*. A lens
used to filter the family page and little else: the face switch flipped it and
nothing visible happened. Now, on a wide screen:

- **Every personal page**: the scene on Home takes the person's color, and the
  left column (photo, clock, dinner on the family view) becomes **Right now**
  in their color: a large greeting with their name, the clock, date and
  weather, ONE next thing chosen for them and the hour (with its action), and
  dinner as one slim row (the kids see its name only).
- **The kids**: Right now is their class now or next ("School's done" and
  tomorrow's first class after the last) and their next event in the week.
  The main area is their own chore board from the Chores page, and today at
  school. The calendar tile is gone from their wide page (Calendar is in the
  dock); the fidgets are a round button in the bar while a kid is looking
  (still a tile on a phone, which has no bar).
- **Mitchell**: Right now is his newest notification that wants him
  (`attention` or `urgent`), else his next event. Then his calendar and his
  notifications (D14's amendment), the weather with the next two days, and the
  music (what is playing, previous / play-pause / next; with nothing playing,
  ask Penelope), and packages on the way once the home server sends them
  (D19). The Office tile, the kids' chores, Cleaning and Shopping are not on
  his page.
- **Maryann**: Right now is her one Tada! task with its Done and her wins
  around it (D4 as below). Then her calendar, the kids' chores as one row each
  (who, a ring, "6 of 11"; the family view's Chores tile is the same rows), and
  the shopping list. She has not said what she wants here yet; this is a
  minimum until she is asked.

This replaces "Mitchell: the Office" and the fidgets tile above on a wide
screen; D4 and §4.3 still hold (no stars, no streaks for the kids).

**The photo on Home opens** *(2026-12-08)*. Tapping the photo behind the clock
shows it whole, with the month it was taken; swipe or use the arrows to browse
the rest, and "Don't show" (asked twice) takes one down. Left alone on a shared
screen it closes itself.

The original text of this section follows.

The sidebar is the whole navigation model. It carries **six content destinations** — the Skylight's familiar set, split so each person's surface stands on its own (Maryann's **Clean**, the kids' **Chores**) and with **Shopping** (formerly the "Recipes" placeholder) as the list the household actually uses (D6) — plus a **Settings** affordance anchored at the bottom of the rail (§4.7).

Two notes on where the code sits today:

- The sixth content view is **Shopping**, renamed from the "Recipes" placeholder in Phase 4. It reads the list and adds items; check-off, edit, remove and the Tada! supplies shelf are still to come.
- **Clean** and **Chores** are built but run against a mock — see the status column and §5.2–5.3.

| View | Source | Phase | Writes? | Built? |
|---|---|---|---|---|
| Calendar | Google Calendar API | 1 · 1.5 | Create, edit, delete — non-recurring (D2) | ✅ |
| Clean | Tada! | 2 | Yes (task completion + undo) | ✅ mock-only |
| Chores | Tada! | 2 | Yes (task completion + undo) | ✅ mock-only |
| Lists | Tada! | 3 | No | ⬜ placeholder |
| Meals | Enchanted Spoon | 4 | No | ✅ live (real Enchanted Spoon) |
| Shopping | Enchanted Spoon · Tada! | 4 | Yes (list items → Enchanted Spoon; supply flags → Tada!) | 🟨 live: read + add items |
| Settings | Hearth (colors file) | 2 | Yes (color preference, D12) | ✅ |

The whole chrome and every view are authored on a fixed **1920×1080** canvas and scaled to fit the viewport by a `<Stage>` wrapper — one drawn resolution, fitted, never reflowed (§6.1).

### 4.1 Calendar

Month view as the default (matches current habit — see the existing Skylight usage). Week view is a secondary toggle; there is no day view.

Each event renders with color bands keyed to the members it concerns (D3): one member fills the chip solid, two or three render as hard-edged bands, four or more collapse to the single "everyone" treatment; an untagged event falls back to its owning calendar's member color, and an untagged event on the family calendar reads "everyone." Person chips across the top act as filters — the same interaction the household already knows — and double as the "who's acting" selector elsewhere (§6.3). Today is visually distinct; past days are dimmed, not hidden. The soonest event flagged countdown (D10) counts down live — days, hours, minutes, seconds — in the main header.

**Creating and editing.** Tapping an empty day (or the floating **+**) opens the **Add / Edit Event** panel — a centered pop-up over the grid, its sections ordered to match the Skylight the household already knows: Title, All-day, Start, End, Repeats, Countdown, Reminder, **Assign**. There is **no calendar picker**: Assign (defaulting to a "Family" chip = everyone) decides where copies are written (D3). Text entry uses an in-app on-screen keyboard so the OS keyboard never appears and the canvas never shrinks. Tapping an existing event opens the same panel pre-filled for **edit or delete** — including events made on a phone — except recurring events, which the panel refuses with "Edit repeating events on your phone" (D2). On submit the write goes straight to Google and the event lands on the wall immediately (optimistic, reconciled on the next poll); on failure the panel stays open with fields intact and the server's message inline.

### 4.2 Clean

Maryann's surface, and the reason she wants to run Tada! from the wall (D4). One view, two parts.

**The session** — the guide, brought over faithfully.

- A **room picker** across the top: "whole house" by default, or tap a room to scope the session to where she's standing.
- **One task at a time** — the single task Tada! surfaces as decaying fastest for that scope. Large, alone, uncluttered. Tada! chooses it; Hearth does not rank.
- A **large complete target**. Completing writes to Tada! (§5.3); the task settles done and the next fades in — cross-fade, no list reflow. The just-completed task offers a brief **Undo** (§5.3, Q5).
- **No visible queue, no remaining count, no "3 of 12," no "up next"** beyond the one task on screen (D4). One task, then the next.
- **Rest state, not reproach** — when nothing has decayed enough (or the picked room is clean), say so plainly: "All caught up in the kitchen." An empty session is success.

**Done today** — the celebration, unchanged from the original Maryann tab. Completed tasks accumulate as they land: no total, no progress bar, no denominator. Tasks finished in the session land here; so do completions made from her phone, live (§5.3 sync).

### 4.3 Chores

The kids' surface — the original Kids tab, promoted to its own destination.

One column per kid, in their member color, showing today's assigned chores with a large tap target to mark complete. Tapping writes to Tada! (§5.3) and the row settles into a done state, with a brief **Undo** (Q5). No streak display, no badges, no stars — Tada! owns reward state and it is not this screen's job to render or duplicate it. The wall becomes the kids' primary surface (D5) so they stop tracking on their phones.

### 4.4 Lists

Tada!'s lists, read-only, showing item counts and contents. Respects Tada!'s `kind` field and section structure. Does not offer add/edit — that happens on a phone where typing works. (Distinct from **Shopping** in §4.6, which is Enchanted Spoon's list and *is* editable.)

### 4.5 Meals

The current week's meal plan from Enchanted Spoon: meal name and day, a glanceable "what's for dinner." Tapping a meal opens its **card** — ingredients and recipe — the same card Enchanted Spoon renders in its Meal Planner. Read-only but for "Cooked" and "Arrange" (D6): the wall reads the plan and the card, can mark a meal cooked and can put the planned meals in a new order (Arrange: each meal moves a place earlier or later, saved a moment after the last move), but does not assign, swap, or edit meals (that stays on the phone). Recipe detail lives here now, on demand, rather than in a standalone browsable grid.

### 4.6 Shopping

Enchanted Spoon's shopping list, live and interactive — the same list the phone shows, on the wall (D6). Check items off as you pull them from the pantry; add what you notice you're out of; remove and edit. Every change writes straight to Enchanted Spoon (§5.5), which is the single source of truth; there is no separate Hearth copy. Group items by Enchanted Spoon's existing section/category structure rather than inventing one. This is the kitchen's natural surface for it — hands full, phone on the counter.

**Supplies shelf.** Below the list sits the household's supplies roster from Tada! — the recurring things you keep stocked (cleaning products, paper goods). Tap one you're low on and Tada! flags it, which adds it to the Enchanted Spoon list above. This is the one place two upstreams meet in a single view: the list is Enchanted Spoon, the supplies are Tada!. Each tap is **one** Tada! write (§5.3); the cross-app add is Tada!'s backend, so Hearth never writes to Enchanted Spoon to place a flagged supply. A supply that's already flagged reads as such and isn't offered again until it's bought. Keep the shelf visually secondary to the list — it's a quick-add, not the main event.

### 4.7 Settings

*(2026-12-08)* **This screen** also holds a schedule to turn the screen off: an off time and a back-on time, per device, off by default. While off the screen is black and stops keeping itself awake, so the display's own sleep can take over (a kiosk browser is not asked to switch the panel off: a panel that is off can't feel the touch that wakes it). A touch wakes it for two minutes. See §6.4. The allowance panel that used to sit here is gone (D13). It goes black only once the screen has been left alone for a couple of minutes, never under a hand (the first night, switching it on inside its default hours blacked the wall out at once), and for a few seconds the black says how to wake it.

The one place the wall configures itself. Its primary control is the **family color palette** (D12): each person's color, and the shared "Family" color, chosen from a fixed set of swatches. The choice is stored server-side in Hearth's shared file and shared across every device, so the wall and a phone/laptop agree, with no recolor flash on load. Below it, a short **This device** note explains that the screen is authorized once with the device token and stays signed in — no login, no timeout — and how to re-pair a screen (open its URL with `?token=…`). Settings sits at the bottom of the sidebar rail, apart from the six content destinations.

---

## 5. Integration contracts

### 5.1 Google Calendar

**Setup:** Create a dedicated household Google account. Share **each member's own calendar** and the **shared family calendar** into it with **write** access ("Make changes to events" — the write scope covers reading). Run the OAuth consent flow once with `https://www.googleapis.com/auth/calendar.events` and store the resulting refresh token in Railway. One token, one consent flow — for all calendars.

Configuration is two environment variables (there is **no** `CALENDAR_MAP` — that was the earlier single-calendar model): `MEMBERS`, a JSON array of `{ key, name, color, calendarId }` (the canonical, ordered, taggable people, each with their own write-target calendar), and `FAMILY_CALENDAR_ID`, the shared calendar for whole-family events and phone-made events added there directly. `HOUSEHOLD_TIMEZONE` supplies the IANA zone Google requires on event creation.

**Reading:** `events.list` with `singleEvents=true` (recurring events arrive pre-expanded) and a `syncToken` for incremental polls, held in process memory over a rolling window (last month → three months out); out-of-window navigation does a direct fetch. Poll every 60 seconds. A `410 Gone` discards the token and re-syncs. The wall reads every member calendar plus the family calendar and de-dups fan-out copies into one banded chip each (D3). One unreadable calendar (a bad share) is skipped, not fatal — the rest still render (§6.2).

**Do not use secret iCal URLs.** Google's iCal feeds can lag by hours, which breaks the case that matters most — Maryann adds an appointment and expects to see it on the wall within a minute.

**Writing:** create/edit/delete flow through a single `reconcile` step that brings an event to exactly the calendars it should live on (patch kept copies, create missing ones, then delete removed ones — never into nothing). A whole-family assignment writes one event to `FAMILY_CALENDAR_ID`; a subset fans out one copy per assignee's calendar under a shared `hearthGroupId`. The write handler allowlists targets from member config (a client can't name a calendar) and, for editing/deleting a phone-made event, re-checks its `{calendarId, eventId}` against the read set. Recurring events are refused server-side (D2).

**Color mapping:** each member's color is a palette slug on the `MEMBERS` entry, resolved to a CSS token, and customizable in Settings (D12). A member's fan-out copy inherits their own Google calendar color natively; Hearth does not force a per-event `colorId`.

**Local UI without Google:** `HEARTH_CALENDAR_MOCK=1` serves deterministic synthetic events (grid, filters, day panel, week view, and the full create/edit/delete reconcile, all offline). Ignored in production builds even if set, so it can never reach the wall.

### 5.2 Tada! — reads

> **Not yet live.** The Clean and Chores views are built and verified against a mock (`HEARTH_TASKS_MOCK=1`). The current Tada! backend does **not** expose the device-scoped endpoints below — it authenticates by session cookie (PIN login) with no inbound device token, its completion `source` is a closed enum that rejects `"hearth"`, and it has no acting-member override, single-next-by-room read, or per-kid chores aggregate. The exact contract Hearth's client already calls — and the specific backend gaps — are in **`docs/tada-integration-requirements.md`**. Until Tada! ships them, `/clean` and `/chores` degrade to a calm "not connected" state; wiring the real backend is then env-only (§5.3, "Once it's live"). This answers Q2 and Q3: the endpoints must be added upstream.

Needs endpoints for:
- **Next task by decay** — the single highest-decay task for the Clean session, optionally filtered to a room. Tada!'s existing focus-session selection, exposed to a device client and returning **only id/name/room, never the decay score** (D4). Hearth does not rank.
- **Room list** — the rooms available to scope a session.
- **Today's completions for a given adult** — the Clean done-today view.
- **Today's assigned + completed chores per kid** — the Chores view.
- **Lists with items** — the Lists view (Phase 3).
- **Supplies roster** — the household's stocked supplies and which are flagged low, for the Supplies shelf in the Shopping view (§4.6). A Tada! read that surfaces in Phase 4, not Phase 2.

The decay math and room model already exist inside Tada! for its own focus session; these endpoints expose existing logic rather than adding any. Where a device-scoped variant is needed, that is a small additive change at an existing seam — detailed gap-by-gap in the requirements doc.

### 5.3 Tada! — writes

Task completion is the shared write primitive for both Tada! surfaces: kids checking off chores (Chores) and Maryann completing tasks in her session (Clean). It stays narrowly scoped:

- A **device token** distinct from user auth, stored in Hearth's environment (`TADA_DEVICE_TOKEN`), sent as a Bearer header and never reaching the browser. There are **three distinct tokens** — Hearth's wall-login `HEARTH_DEVICE_TOKEN`, the shared `TADA_DEVICE_TOKEN`, and Tada!'s inbound check — and they must not be conflated (see the token model in `docs/tada-integration-requirements.md`).
- Scoped to **`complete_task`** and its **undo**, plus the §5.2 reads — no create/delete of task definitions, no settings, no reward-state changes.
- Each completion carries the **acting member**, chosen by tapping a person chip on the wall (Maryann for her session; the specific kid for a chore). Hearth validates the acting member against an allowlist (`TADA_MEMBERS`) and rejects anything else `403` *before* writing. This is attribution by selection, not authentication — see §6.3.
- Completions written with **`source="hearth"`** so they are distinguishable in `CompletionLog`.

"Sync" between Tada! and Hearth is not a sync layer: Hearth reads live and writes straight through, so a completion made on the wall and one made on a phone are the same write to the same store, and both surfaces reflect it on the next poll. There is no local copy to reconcile (D1).

**Supply flag-low (Phase 4).** A second, narrowly-scoped Tada! write, surfaced in the Shopping view's Supplies shelf (§4.6): mark a supply low, and Tada! adds it to the Enchanted Spoon shopping list. Hearth calls **one** Tada! endpoint; the cross-app add is Tada!'s own backend, and Hearth makes no Enchanted Spoon write for it. Scope the device token to this too — the supplies roster read (§5.2) and the flag-low write — with no create/delete of supply *definitions*. (See Q8.)

**What changed from the original spec:** the write is no longer kid-only. Maryann's session requires completing tasks *as herself*, so the device token acts on behalf of any household member who uses the wall, not just the kids. That is a broader grant, and it is acceptable because the wall is a trusted device inside the home — the same trust model the Skylight already had. It would **not** be acceptable on a public or portable device, and that boundary is stated wherever the token is provisioned. (See Q3.)

*Resolved (Phase 2, Q5): **undo on the just-completed row in both views.** Clean's completed task settles into a brief done state with an Undo; each Chores row offers a brief Undo after it's checked. Both call `POST /api/tasks/undo`, scoped by the same acting-member allowlist as completion. A wall tap is the more mis-tap-prone gesture, so correcting it should not require picking up a phone.*

### 5.4 Enchanted Spoon — Meals (read-only)

Current week's meal plan, plus each meal's **card** (ingredients, recipe) on tap — the data Enchanted Spoon already returns for its Meal Planner. Read-only. Editing the plan stays on the phone (D6). If Enchanted Spoon's in-flight shopping-list sync refactor is still moving when Phase 4 starts, it affects §5.5 below — but Meals and Shopping ship together, so delay the whole phase rather than integrating against a shifting surface.

### 5.5 Enchanted Spoon — Shopping List (read-write)

Hearth's Enchanted Spoon write surface. Reads the current list with its sections/categories; writes item check/uncheck, add, remove, and edit. Enchanted Spoon is the single source of truth and holds all list logic; Hearth sends intent and renders what comes back, keeping no local copy (D1).

- A **device token** for Enchanted Spoon, scoped to the shopping list's read and item-mutation endpoints only — not the meal plan write, not settings.
- Writes go through Hearth's route handlers server-side (§3.2), never from the browser.
- Because the list is shared and live, treat Enchanted Spoon's response as truth on every write. If the phone and the wall touch the same item, it is last-write-wins as Enchanted Spoon resolves it; Hearth does not attempt its own merge.

This write path is straightforward given Enchanted Spoon's backend, which already owns the list logic — Hearth is adding a second client to an interface built to receive one, not new server behavior. (See Q7.)

The **Supplies shelf** rendered in this view (§4.6) is *not* an Enchanted Spoon write path: those flags go to Tada! (§5.3), and Tada!'s backend places the item on this list. From Enchanted Spoon's side, a supply-flagged item is just another list item arriving through its normal interface. Hearth writes to exactly one upstream per gesture, never two.

---

## 6. Display constraints

A wall display is not a small phone. The constraints are genuinely different and should drive the design rather than being retrofitted.

### 6.1 Physical

> **Amended 2026-11-20.** "Landscape, fixed" below is no longer the whole
> story: phones are first-class. The app has two layouts, wide (900px and up)
> and phone. The wide layout is still drawn to the wall's proportions: the root
> font size follows the viewport (20px at 1920×1080), so the wall reads the same
> at any resolution, but it now reflows instead of scaling a fixed canvas. The
> wall-specific rules (touch only, in-app keyboard, always on, ambient first)
> apply to a *shared* screen (§6.4); a phone uses its own keyboard and pickers.

- **Read distance:** six to ten feet. Body text that works at arm's length is illegible here. Set the minimum type size by walking across the room and looking, not by picking a number. The scale lives in `globals.css` under `@theme` — tune those tokens against the hardware, don't scatter sizes through components.
- **Touch only.** No hover states, no right-click, no physical keyboard; text entry uses the in-app on-screen keyboard. Every target sized for a hand reaching up to a wall, not a thumb on a phone.
- **Landscape, fixed.** Built for 1920×1080 and drawn on that fixed canvas, scaled to fit whatever viewport it runs in (never reflowed). Confirm the target device's actual resolution in Phase 0.
- **Always on.** Static elements in fixed positions for sixteen hours a day. Prefer light backgrounds over large flat dark fields, and avoid a permanently bright element in one fixed spot.
- **Ambient first.** Most interactions are a two-second glance from across the room, not a session. Optimize for the glance.

### 6.2 Failure behavior

A wall display showing a stack trace is worse than one showing yesterday's data. Every view degrades the same way:

1. Keep the last known good render.
2. Mark it quietly stale — a small timestamp, not a red banner.
3. Retry on the normal poll interval.
4. Never blank the screen, never show a raw error, never require a tap to recover.

If Hearth cannot reach an upstream for an hour, the wall shows the last good data with a subtle "as of 8:14" and nothing more dramatic than that. An unconfigured or not-yet-live integration (e.g. Tada! today) degrades the same calm way, not with an error.

### 6.3 No login, but a "who's acting" selector

> **Amended 2026-11-20.** The selector is now the **lens**, in the header on
> every screen rather than on the calendar alone, and it narrows what is shown
> as well as attributing writes. It is still attribution, not authentication.
> The one thing it does not unlock by itself is anyone else's allowance (D13).

Nobody logs into a wall. Authentication is a long-lived device token in the environment, set once by opening `/setup?token=…`, which stores an httpOnly cookie — no session, no timeout, no PIN prompt. What the wall does need, now that it writes as different people, is a lightweight **member selector**: the person chips already used to filter the calendar double as "who is acting" for a completion. Maryann taps her chip and runs her session; a kid taps theirs to check off a chore.

This is attribution, not authentication. The household trusts whoever is standing at the wall; the device token carries the real authority (§5.3), and the chip only says which member to attribute the write to. Shopping-list writes need no selector — the list is shared and unowned. Neither do calendar writes or color changes.

### 6.4 Shared screens and personal screens *(added 2026-11-20)*

Hearth tells a shared screen (large, touch-only: the wall) from a personal one
(a phone or laptop), and Settings can override the guess.

- A **shared** screen types with the in-app keyboard, uses the evening theme
  at night, and after three idle minutes returns to Today with nobody
  selected. Two things hold that return off, because walking away is the
  point of them: a recipe that is open (up to 45 minutes, for cooking from
  it) and nothing else; the wall keyboard and the enlarged photo close
  themselves instead. That return replaced the timed
  view schedule (the wall switching to Schedule, Chores, Meals and Calendar at
  set times): Today shows what each of those times used to switch to.
- A **personal** screen remembers its lens (a kid's phone opens on that kid's
  day), follows its own light/dark setting, and stays where it was left.
- **Either can sleep on a schedule** *(2026-12-08)*, set on the device itself
  in Settings (§4.7): between the two times the screen is black and no longer
  held awake; a touch brings it back for two minutes.

---

## 7. Design direction

*(Replaced 2026-11-20. The first direction here was "a household ledger, not a
dashboard": a warm paper ground, ink for everything, saturation reserved for
people, almost no motion. Mitchell's verdict on the build was that it still
felt like a dashboard and was drab. He asked for something lively and colorful
in the spirit of an Echo Show, and for that design system to be dropped. What
follows is what the code does now.)*

**Concept: a living screen, like a picture frame that knows the family's day.**

- **The scene.** The whole screen is a sky. On Home it follows the household
  clock (dawn, day, dusk) with a sun that sits higher toward noon; every other
  page takes its area's color (Calendar ocean, School sunrise, Chores grape,
  Kitchen leaf, Settings slate). Soft lights drift across it slowly. In the
  evening theme every scene becomes the night sky, with a moon and stars.
- **Home is a frame, not a grid of equal cards.** The left third is the sky
  itself: the clock as the largest thing on screen, the date, and tonight's
  dinner as one big picture. The rest is a few tiles of different sizes.
- **Tiles have their own color.** Deep glass for the calendar (member colors
  read best on it), sun for school, grape for chores, ocean for cleaning, leaf
  for money, and white paper for the shopping list and for every sheet and
  form. Color now carries place as well as person.
- **People keep their colors.** Member color is still how the calendar, the
  school week and the chore lists are read (D3, D12). Avatars and color bars
  carry a white rim so a person's color still reads on a tile of a similar hue.
- **Type:** Outfit for the clock, titles and numerals; DM Sans for everything
  else. Both load through next/font, so there are no font requests at runtime.
- **Navigation:** no rail and no header. One bar at the bottom holds who's
  looking, the five destinations and the countdown; a phone gets a floating tab
  bar.
- **Motion:** slow and ambient only (the drifting lights, the sun breathing, a
  check popping in when a chore is done). Nothing slides or flashes, and
  reduced-motion turns it all off.

D4 is untouched by any of this: the cleaning session still shows one task and
nothing about what is left.

---

## 8. Open questions

Resolve these before or during the phase noted.

| # | Question | Phase | Status |
|---|---|---|---|
| Q1 | Target device resolution and physical size | 0 | Built to 1920×1080 landscape (drawn on a fixed canvas, scaled to fit); confirm against real hardware in Phase 5. |
| Q2 | Do Tada!'s endpoints cover the §5.2 reads (next-task-by-decay, room list, per-kid chores, …) or do device-scoped variants need adding? | 0 | **Answered: they must be added upstream.** The gaps and exact contract are in `docs/tada-integration-requirements.md`; Hearth runs mock-first until then. |
| Q3 | Does Tada! have a device token that can complete a task as *any* household member (§5.3), scoped to `complete_task` + the §5.2 reads? | 0 | **Answered: not yet — Tada! must add an inbound device token, an acting-member override, and `"hearth"` to the `source` enum** (`docs/tada-integration-requirements.md`). |
| Q4 | Does Enchanted Spoon expose, at a device-callable seam, the current-week meal plan **and** each meal's card (ingredients, recipe)? | 4 | Open. |
| Q5 | Do the Clean and Chores views surface undo on a just-completed row, or are wall mistakes corrected on a phone? | 2 | **Resolved: undo on the just-completed row in both views** (§5.3). |
| Q6 | Does the Skylight unit reach Android developer options at all? (Ten minutes with a USB cable answers this.) | 5 | Open. |
| Q7 | Does Enchanted Spoon expose shopping-list read + item mutation to a scoped device token, and is its shopping-list sync refactor settled enough to build against (§5.5, D6)? | 4 | **Partly resolved:** read and add are live on `/api/hearth/shopping` (X-API-Key, the same integration account as Meals). Check/edit/remove are not exposed yet. |
| Q8 | Does Tada! expose the supplies roster (read) and flag-low (write) to the device token, and does flagging low already add to the Enchanted Spoon list in Tada!'s backend? | 4 | Open. |

---

## 9. Phase map

| Phase | Scope | New sidebar item | Status |
|---|---|---|---|
| 0 | Shell, routing, device auth, Railway deploy | — | ✅ Done |
| 1 | Calendar view + Google integration (read) | Calendar | ✅ Done |
| 1.5 | Calendar write: **create, edit, delete** (non-recurring) on the **per-member-calendar** fan-out model; member tags, countdown; **Settings** + customizable colors | (Settings) | ✅ Done |
| 2 | Clean (session + room picker + done-today) and Chores (kids) — Tada! reads + completion/undo writes | Clean, Chores | ✅ Built, **mock-only** (live blocked on Tada! endpoints — §5.2, `docs/tada-integration-requirements.md`) |
| 3 | Lists view | Lists | ⬜ Placeholder |
| 4 | Meals (plan + cards) and Shopping (read-write list + Tada! supplies shelf); rename "Recipes" → "Shopping" | Meals, Shopping | 🟨 **Meals ✅ live** (real Enchanted Spoon, `docs/enchanted-spoon-integration.md`); **Shopping 🟨 live for read + add** (check/edit/remove and the supplies shelf to come) |
| 5 | Hardware deployment and kiosk configuration | — | ⬜ Not started |

Phase 1.5 grew beyond the original "create only": it reworked the calendar onto per-member calendars (assignment decides where an event lives and its color, D3), added **edit and delete** for non-recurring events including phone-made ones (D2), and introduced the **Settings** surface with customizable, persisted family colors (D12) — Hearth's one piece of at-rest state.

Phases 2 and 4 each add two content destinations. Phase 2's **Clean** and **Chores** are the same Tada! integration and the same completion write seen from two angles — Maryann's guided session and the kids' checklist — so they share a client module and build together; Clean is the larger piece and carries the phase. They are complete and verified against a mock, and go live with no Hearth code change once Tada! ships the device-scoped endpoints. Phase 4's **Meals** and **Shopping** are both Enchanted Spoon and share its client; Meals is a thin read while Shopping is the heavier read-write surface, and splitting them would strand Meals in a near-empty phase. Shopping also hosts the Tada! **supplies shelf** (§4.6). If Enchanted Spoon's shopping-list refactor is mid-flight, defer the whole phase (D6, §5.5, Q7). *(Amended: the two shipped separately after all. **Meals landed first and live** — Enchanted Spoon already exposed the `X-API-Key` app-to-app auth path the read needed, so the read-only view was safe to build against the real backend without waiting on the shopping-list refactor. Meals reads `/api/hearth/meals` on that integration path; see `docs/enchanted-spoon-integration.md`. Shopping and the supplies shelf remain a later pass.)*

Phase 5 is conditional on the two-week trial from D7 going well. If the household doesn't use it, the correct outcome is to stop after Phase 4 and leave the Skylight alone.
