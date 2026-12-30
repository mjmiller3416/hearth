# Ember: Hearth's voice assistant

She is called **Penelope** (renamed from Ember on 2026-12-09 at the family's
request; the code, routes and this contract still say "ember"). "Penelope" is
the household's replacement for Alexa. You talk to a screen (the
wall, or a phone), Ember answers out loud and does the thing: the calendar,
chores, dinner, the shopping list, school, the weather, timers, the lights, the
living room TV, a question from the web.

This file is the contract between the two halves. Change both together.

## The two halves

- **The hub** is Hearth itself (Railway): `src/lib/ember/`, routes under
  `/api/ember/*`. It takes a turn from a screen, hands it to the bridge, and
  streams what comes back to the screen. It keeps turns in process memory only
  and never stores audio.
- **The bridge** runs on headless-server (`ember-bridge/`, Python, a systemd
  user service in WSL). Railway can't reach the home server, so the bridge
  calls out: it long-polls the hub for a turn, turns speech into text
  (faster-whisper), asks Claude (the headless `claude` CLI on the household
  subscription, with a closed set of tools), turns the answer into speech (the
  Qwen3-TTS voice worker) and posts the pieces back as they are ready.

Nothing leaves the household's own machines except the question to Claude, and
what the lights and the web tools need.

## Bridge authentication

Every `/api/ember/bridge/*` request carries `Authorization: Bearer <token>`.
Hearth holds only SHA-256 digests in `HEARTH_EMBER_BRIDGE_SHA256` (comma list
for rotation; unset: every Ember route answers 404 and no screen shows the
microphone). The token opens nothing else in Hearth, and the device cookie
doesn't open the bridge routes.

## Bridge API (bridge → hub)

All bodies are JSON, UTF-8.

### `GET /api/ember/bridge/next?wait=25`

Long-poll for the next turn. `wait` is seconds (1 to 50). Answers `204` when
none arrived in time; the bridge asks again at once. Each call also tells the
hub the bridge is alive (screens show the microphone only while one has called
in the last 90 seconds).

`200`:

```json
{
  "turn": {
    "id": "t_9f2c…",
    "conversation": "c_41aa…",
    "kind": "audio",
    "audio_b64": "<WAV, 16 kHz mono 16-bit, at most 30 s>",
    "text": null,
    "wake": false,
    "device": "wall",
    "speaker": { "key": "lincoln", "name": "Lincoln", "role": "kid" },
    "household": {
      "timezone": "America/New_York",
      "now": "2026-12-08T18:42:10-05:00",
      "members": [{ "key": "mitchell", "name": "Mitchell", "role": "adult" }]
    }
  }
}
```

- `kind` is `audio` (then `audio_b64` is set) or `text` (then `text` is set:
  someone typed, or a test).
- `wake: true` means the screen was only listening for its name. The bridge
  must transcribe, and unless the words address her (they start with
  "Penelope", optionally after "hey"/"hello"/"okay", allowing for the
  mishearings in `WAKE_MISHEARINGS` in `ember_bridge/wake.py`) it posts
  `ignored` and stops. The wake word is stripped
  before the rest goes to Claude.
- `speaker` is who the screen is set to ("who's looking"), or null for the
  family view. It is attribution, not authentication.
- `conversation` groups a turn with the ones just before it on that screen, so
  a follow-up ("make it 20 minutes") has its context. A new id means start
  fresh.
- `voice` is present only on a voice sample from Settings (see Voices):
  `{ "member": "<key>", "purpose": "sentence" | "wake" | "forget" }`. The
  bridge learns the recording (or forgets the person) instead of answering, and
  ends the turn with `done` (`spoken: false`) or an `error` sentence. `speaker`
  and `conversation` are null on these, and `forget` has no audio.
- `recording_id` is present only on a puck's turn handed to a screen: the
  recording stayed on the home server and the bridge looks it up itself
  (`audio_b64` is null; `docs/ember-satellite.md` 9.1).
- `announce` is present only on a message Mission Control sent for the wall
  to say (`POST /api/office/say`, spec D14's 2026-12-18 amendment): `kind` is
  `text`, `text` is null, and the bridge says `announce` word for word (`say`,
  `audio`, `done`) without transcribing, without Claude and without listening
  after it. The screen follows it like a puck's turn (`relayed`).
- `heard` is present only on a puck's turn that the home server heard
  (`docs/ember-satellite.md` 9.2; the bridge sets it with `heard=` on the relay
  route). `"named"`: the recording opens with her name, which the bridge takes
  off the words. `"open"`: it was said in the few seconds she keeps listening
  after an answer, without her name, so it may not be meant for her. Claude is
  told so and answers only `PASS` in that case; the bridge then ends the turn
  with `done` (`spoken: false`) and no `heard` or `say` event, so overheard
  talk never shows on a screen.

A turn is handed out once. If the bridge dies mid-turn the hub ends it with an
error after 90 seconds without an event.

### `POST /api/ember/bridge/turns/{id}/events`

Body: `{ "events": [ … ] }`, in order. Answers `200 { "cancelled": false }`.
`cancelled: true` means the person stopped it: stop speaking and thinking, post
nothing more. `404` means the hub no longer knows the turn (treat as cancelled).

Events (anything else is dropped):

| Event | Meaning |
| --- | --- |
| `{ "type": "heard", "text": "what's for dinner" }` | The transcript (wake word removed). Sent once, as soon as it is known. |
| `{ "type": "ignored" }` | `wake` turn that didn't address Ember. Ends the turn silently. |
| `{ "type": "speaker", "key": "lincoln", "name": "Lincoln" }` | Optional, before `heard`. The voice matched this household member's fingerprint. The hub passes it on only for a member it knows, under its own name for them. |
| `{ "type": "thinking", "label": "Checking the calendar" }` | Optional. A few plain words about a tool being used. |
| `{ "type": "say", "text": "Tacos. " }` | A piece of the reply, in order; the screen joins them. |
| `{ "type": "audio", "rate": 24000, "b64": "<s16le mono PCM>" }` | Speech, in order. Keep each under 64 KB of PCM. Odd byte counts are fine. |
| `{ "type": "done", "spoken": true, "expects_reply": false }` | The end. `spoken: false` = no audio was produced (the screen then uses its own voice). `expects_reply: true` = the reply asked a question; the screen listens again. A `done` with `spoken: false` and no `say` before it means nothing is to be said: music was started, paused or changed and the music is the answer (2026-12-13), or the words were not for her. The screen then brings its music back up at once. |
| `{ "type": "error", "message": "I couldn't reach my voice." }` | The end, with a sentence fit to show and say. |

### `GET /api/ember/bridge/tools`

`200 { "tools": [ { "name", "title", "description", "input_schema", "read_only" } ] }`:
every Hearth tool Ember may use (the same registry as the ChatGPT connector,
plus timers). The bridge offers these to Claude as they are.

### `GET /api/ember/bridge/household`

`200 { "household": { "timezone", "now", "members": [ { "key", "name", "role" } ] } }`:
the same block a turn carries. For a turn the hub never saw, which is one that
began at a Voice PE puck (`docs/ember-satellite.md`): the bridge hears,
answers and speaks those by itself, and reads this so Claude still knows the
family's clock and who lives here.

### `GET /api/ember/bridge/lights`

`200 { "modes": { "work", "relax", "bedtime", "party" } }`: what each light mode
does, as the family set it on the Lights page. Each is
`{ "everywhere": <setting>, "plugs": "on" | "off" | "leave", "lights": { <Govee device id>: <setting> } }`
and a setting is `{ "power": "on" | "off" | "leave", "brightness", "kelvin", "rgb" }`
(one of the last two is null). The bridge asks before it sets a mode. When it
can't, it uses what it was last told, else the usual levels (`MODES` in
`govee.py`).

### `POST /api/ember/bridge/changed`

Body: `{ "areas": ["lights"] }`. Answers `204` at once; `400` for any other
area. The bridge changed something without one of Hearth's tools, so Hearth
can't know: today only the lights, which the bridge works through Govee
itself. Hearth reads every light again (about 1.5 seconds later, once Govee's
own answer shows the change) and then stamps `lights` in the timers poll's
`changed`, so the bar's switch and the Lights page catch up. Best effort: a
bridge that can't reach Hearth carries on.

### `POST /api/ember/bridge/voices`

Body: `{ "available": true, "ready_at": 6, "members": { "<key>": { "sentences": 7,
"wake": 18, "ready": true, "updated": "<ISO time>" } } }`. Answers `204`. Who
has taught Penelope their voice, as counts; the hub keeps only those fields,
only for household members, in memory. The bridge posts it on start, after
each change and every two minutes, so a restarted hub learns it again.

### `POST /api/ember/bridge/tools`

Body: `{ "turn_id": "t_…", "name": "add_shopping_item", "arguments": { … } }`.
`turn_id` is `null` for a puck's turn, and the body may then carry `"device"`
(where the puck is, in words); the hub ignores it today. `"speaker"` (optional)
is the member key of the person the bridge recognised by VOICE; `play_music`
plays explicit songs only when that member is an adult.
`200 { "ok": true, "status": 200, "result": … }` or
`200 { "ok": false, "status": 409, "error": "…" }` (a refusal is an answer for
Claude to read, not a transport failure). Unknown tool: `404`.

The hub runs the same action the wall's own routes run, so every allowlist
holds. When a tool changed something, the hub tells the screen which area to
refresh; the bridge does nothing extra. With no turn there is no screen to
tell, so the hub stamps the area instead and every screen picks it up with its
next timers read (below), about 20 seconds at most.

### The wall's camera: `/api/ember/bridge/faces*`

`src/lib/ember/faces.ts` and `ember_bridge/faces.py`. Hearth picks the mode
(teach > check > watch > idle); the bridge follows.

- `GET /api/ember/bridge/faces?wait=25&have=<key>` long-polls until the mode's
  key differs from `have` (no `have`: waits while idle), then `200 { "wanted",
  "mode": "idle|check|teach|watch", "member", "key", "steady", "until", "forget": [keys] }`.
  A watch looks only while someone is talking to Penelope, unless `steady` (the
  wall's face switch is on): then three times a second.
  Each call is also how screens know the bridge is watching. `forget` repeats
  every 10 s until the bridge's book no longer has the person.
- `POST /api/ember/bridge/faces`: one look's numbers, `{ "verdict":
  "none|far|dark|blurry|good|several|unseen", "light": 0-255, "faces": [{
  "size": 0-1, "score": 0-1, "light", "sharp", "verdict" }] }`, plus during a
  teaching `"teach": { "member", "looks", "needed", "done" }`. Answered with
  the mode as above; a check's look after the check is over also gets `"ended":
  "stopped|time_up|not_started"`. Only those fields are kept.
- `POST /api/ember/bridge/faces/presence` `{ "member": key|null, "several" }`:
  who is in front of the wall, sent on to wall screens as the relay message `{
  "type": "presence", "member", "several" }`. `200 { "told": n }`.
- `POST /api/ember/bridge/faces/book` `{ "ready_at", "available", "members": {
  key: { "prints", "ready", "updated" } } }`: who it knows, as counts. `204`.

Never a picture or a face print: the prints stay in the bridge's `faces_dir`.
The running check or teaching, the counts and pending forgets are written to
`camera-check.json`, so they survive a restart.

## Screen API (device cookie)

- `GET /api/ember/status` → `{ "configured", "online", "wake_word": "Penelope" }`.
- `POST /api/ember/turns` → `{ "id", "conversation" }`. Either `audio/wav`
  bytes with `?wake=0|1&speaker=<key>&device=<class>&conversation=<id>`, or
  JSON `{ "text", "speaker", "device", "conversation" }`.
- `GET /api/ember/turns/{id}/stream` → `text/event-stream`; each `data:` line is
  one event above, plus `{ "type": "changed", "areas": ["shopping"] }` (areas:
  `calendar`, `chores`, `meals`, `shopping`, `timers`, `music`) from the
  hub. Ends after `done`, `error` or `ignored`.
- `DELETE /api/ember/turns/{id}` → stop (`204`).
- Voices: see below.
- Camera: `GET /api/ember/faces` → `{ configured, watching, running, until,
  reading, tally, teach, taught, book, presence, watch }`; `POST /api/ember/faces`
  `{ "action": "start" | "stop" }` (the check), `{ "action": "teach" |
  "forget", "member" }`, `{ "action": "stop_teach" }`, and `{ "action": "watch" }`
  (204; a wall that is awake, every 20 s).
- Timers: `GET/POST /api/ember/timers`, `DELETE /api/ember/timers/{id}`. The
  `GET` also answers `changed`: `{ "<area>": <ms> }`, when Ember last changed
  each area from a turn no screen was part of. A screen that sees a stamp move
  raises the same `hearth:changed` a `changed` event does.

## Voices (who is speaking)

Settings → Penelope → Voices. Each person reads about ten sentences, then says
her name 15 to 20 times, one recording each. The recordings and the
fingerprints stay on the home server (`ember-bridge/README.md`, "Who is
speaking"); Hearth holds a recording only until the bridge takes it, and keeps
nothing but the counts. A recognised speaker is attribution, never
authentication: nothing a parent must approve depends on it. None of this is
an MCP tool: voice data never goes to ChatGPT.

- `GET /api/ember/voices` → `{ "configured", "online", "available", "known",
  "readyAt", "members": [ { "key", "name", "role", "sentences", "wake",
  "ready", "updated" } ] }`. `known` is false until the bridge has reported
  since Hearth started.
- `POST /api/ember/voices/samples?member=<key>&purpose=sentence|wake` with
  `audio/wav` (at most 30 s) → `201 { "id" }`. Read
  `/api/ember/turns/{id}/stream` for `done` or `error`. Unknown member or
  purpose `400`, not a WAV `415`, too long `413`.
- `DELETE /api/ember/voices/{member}` → `201 { "id" }`, same stream. The home
  server deletes the person's recordings and fingerprint.
- While a sample records, the screen's name-listener is paused
  (`recordVoiceSample` in `src/lib/ember/client.ts`).

## Tools Claude gets

1. **Hearth's** (through the hub): calendar, chores, meals, shopping, school,
   weather, timers.
2. **Lights** (in the bridge, Govee's developer API): list, on/off, brightness,
   color, color temperature, and the wall's work, relax and bedtime modes
   (`lights_mode`). Needs `govee_api_key` in the bridge's config;
   without it the tools answer that the lights aren't set up. Lights on a
   smart plug named as lights (the Christmas lights) are listed too, on and
   off only. A light's exact name picks it alone; a room picks every light
   in it.
3. **The TV** (in the bridge, the VIZIO's own SmartCast API on the home
   network, 2026-12-13): `tv_status`, `tv_power`, `tv_button` (play, pause,
   skipping, volume, navigation), `tv_input` (what is plugged in, by the name the
   TV has for it, or a socket), `tv_open_app` (the family's seven apps) and
   `tv_play` (a Netflix title; a YouTube video by casting). Needs a one-time
   pairing (`tv-pair`, `tv-pin`; ember-bridge README); without it the tools
   say how.
4. **The web**: Claude Code's own `WebSearch` and `WebFetch`.
5. **The request box** (in the bridge, only when `requests_dir` is set):
   `send_request` writes a problem or an idea someone told her into a folder on
   the home server. It starts nothing and reaches nothing. A separate job picks
   the file up (`ember-bridge/request-box/README.md`).

Nothing else. The bridge starts `claude` with a strict tool list and no
settings, so the account's other connectors (mail, the business's books) are
never within Ember's reach. A voice in the living room must not be able to ask
for them.
