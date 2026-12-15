# Ember on a Voice PE puck

Written 2026-12-08, before the hardware arrived.

**Nothing in this document has been run on a real puck.** The protocol facts come from
reading source code and documentation, listed with links. The bridge's satellite code is
tested against a fake device only. Section 12 lists what is still unproven. Treat the first
evening with the puck as a test, not as an install.

The puck is a Home Assistant Voice Preview Edition: an ESP32-S3 with an XMOS audio chip,
running ESPHome firmware, with the wake word spotted on the device, a speaker, an LED ring,
a dial, a center button and a mute switch.

## 1. The decision

The puck talks straight to Ember's bridge (`ember-bridge/`). There is no Home Assistant.

Why:

- The puck does not need Home Assistant. It needs one program that connects to it over the
  ESPHome native API and subscribes as its voice assistant. Home Assistant is one such
  program. The bridge can be another. The firmware does not check who the client is.
- The bridge already has every part of a voice run: speech to text, Claude with a closed set
  of tools, and the voice. A puck run reuses them. Only the transport is new.
- Home Assistant would be a second server to run, update and secure, and Ember would have to
  be wired into it as a custom conversation agent, speech engine and voice engine. That is
  more code than talking to the puck directly, and it would put a second assistant between
  the family and Ember.
- The stock firmware works for this. No rebuild is needed to start. A rebuild is needed only
  for a custom "Penelope" wake word (section 6.4).

What it costs: the bridge has to behave like Home Assistant on the wire, and that behavior
is defined by firmware source code, not by a published specification. A firmware update can
change it. Section 3 pins every fact to a firmware version.

The puck can go back to Home Assistant at any time: factory reset it (section 6.3) and it is
as it left the box.

## 2. What was checked, and how

| What | How it was checked |
| --- | --- |
| The client side of the protocol | Read `aioesphomeapi` 46.34.0 as installed in the bridge's venv, and Home Assistant's own satellite code. |
| The device side of the protocol | Read ESPHome's `voice_assistant.cpp` at tags 2026.6.0, 2026.8.0, 2026.9.0, 2026.11.0 and `dev`. |
| How the puck plays a reply | Read ESPHome 2026.9.0's `audio_http`, `audio`, `media_player` and `audio_file` components and the `micro-decoder` library. |
| What the stock firmware contains | Read `home-assistant-voice.yaml` (release 26.9.0) and `home-assistant-voice.factory.yaml`. |
| The firmware overlay in section 6.4 | Validated with `esphome config` (ESPHome 2026.11.2) on 2026-12-08. Not compiled, not flashed. |
| Streaming FLAC to a socket | Run here: PyAV 19.0.2 writes FLAC to a non-seekable sink, header first. |
| Windows reaching a WSL listener | Run here: a listener on `127.0.0.1` inside WSL answers on Windows' `127.0.0.1`. |
| The bridge's satellite code | 70 tests against a fake puck. No hardware. |

Could not read: the two Nabu Casa support pages about setup and factory reset
(`support.nabucasa.com`, linked in section 13). They refuse automated fetches. The setup and
reset facts below come from the firmware YAML instead.

## 3. How a puck talks to a voice server

Firmware facts are for ESPHome 2026.9.0, the version release 26.9.0 of the puck's firmware
is built on, unless another version is named.

### 3.1 The connection

- The server connects to the puck, not the other way round: TCP port 6053, the ESPHome
  native API, encrypted with Noise and a 32-byte pre-shared key.
- The client library is `aioesphomeapi` (Python 3.11 or newer; 46.34.0 used here). The calls
  that matter: `APIClient(host, port, None, noise_psk=...)`, `connect(on_stop=..., login=True)`,
  `device_info()`, `subscribe_voice_assistant(handle_start, handle_stop, handle_audio,
  handle_announcement_finished)` and `send_voice_assistant_event(type, data)`.
- Passing `handle_audio` asks for the microphone over the same TCP connection. Without it
  the puck sends UDP, which would need an inbound port. The bridge always passes it.
- One voice assistant client at a time. A second subscriber replaces the first.
- The stock firmware starts its wake word engine when a voice assistant client subscribes
  (`on_client_connected` runs `micro_wake_word.start`) and stops the assistant when that
  client leaves. With no client the ring twinkles red and the puck does nothing.

### 3.2 A run, from the puck's side

1. The wake word is spotted on the device. The puck plays its wake sound and sends "start"
   with: a conversation id (empty, or the last one if it is under five minutes old), flags,
   and the wake word phrase ("Okay Nabu"). The server never receives the wake word audio.
2. The server answers with port 0, meaning "send audio over this connection". The puck
   streams the microphone: 16 kHz, 16-bit, mono, in pieces of at most 1024 bytes (32 ms).
3. The puck keeps streaming until the server sends `STT_VAD_END`. The server decides when
   the person stopped talking. The firmware has no timeout of its own while it waits for the
   reply after that.
4. The server sends events. Each one moves the firmware's state and the LED ring:

| Event | Data | What the firmware does |
| --- | --- | --- |
| `RUN_START` | `url` | Remembers the address the reply will be fetched from. |
| `STT_START` | | Ring: waiting for a command. |
| `STT_VAD_START` | | Ring: listening. |
| `STT_VAD_END` | | Stops the microphone, waits for the reply. Ring: thinking. |
| `STT_END` | `text` | Logs the text. |
| `INTENT_START` | | Nothing visible. |
| `INTENT_PROGRESS` | `tts_start_streaming: "1"` | If it has an address from `RUN_START`: starts fetching and playing it as an announcement. Ring: replying. Arms the "stop" word. |
| `INTENT_END` | `conversation_id`, `continue_conversation` | Remembers both. |
| `TTS_START` | `text` | Ring: replying, if it was not already. |
| `TTS_END` | `url` | Plays the address, but only if streaming had not already started. |
| `RUN_END` | | Fires `on_end`: the stock YAML waits until the puck is no longer playing, then sets the ring idle. Must always be sent. |
| `ERROR` | `code`, `message` | Stops everything and goes idle. Ring: error, except for the codes `stt-no-text-recognized` and `duplicate_wake_up_detected`. |

5. When the reply has finished playing, the puck sends "announce finished". If
   `continue_conversation` was `"1"` it then starts a new run by itself, without a wake
   word, with the same conversation id.

Details that decide the design:

- `RUN_END` is ignored for the state while the firmware is closing its microphone, which is
  the moment right after `STT_VAD_END`. So a run where nobody spoke must end with `RUN_END`
  alone, sent while the microphone is still streaming.
- In 2026.9.0, once the puck has been told to play, a watchdog ends the reply if the media
  player has not started within 2 seconds or stops playing for 2 seconds. In 2026.11.0 the
  wait for the start is 15 seconds (`tts_playback_start_timeout`). So the puck is told to
  fetch only once audio exists, and the stream must never run dry.
- A stop on the device (center button, or the word "stop" while a reply plays) reaches the
  server as `handle_stop(True)` while a run is open. After `TTS_END` the firmware tells
  nobody: it just closes the HTTP fetch.

### 3.3 How the spoken reply gets back

The reply is not sent over the API connection. The puck fetches it over HTTP from an address
the server gave it, and plays it through its media player.

- The stock media player is ESPHome's `speaker_source` with `audio_http`, decoding with
  `esphome-libs/micro-decoder`.
- `http://` and `https://` are both accepted. Home Assistant uses plain HTTP on the home
  network for this, and so does the bridge. HTTPS would need a certificate the puck trusts.
- The stock build compiles only the FLAC and MP3 decoders. WAV is not compiled in unless the
  firmware is built with `audio: codecs: wav:`. A WAV reply would not play on the stock
  firmware.
- The stock announcement pipeline declares FLAC, 48000 Hz, mono. Home Assistant converts
  every reply to exactly that with ffmpeg, writing to a pipe. So the puck is used to a FLAC
  stream whose header does not carry a length.
- Chunked transfer encoding is supported, so the reply can be played while it is still
  being made.
- Timeouts in the HTTP client: 5 seconds to connect and get headers (several attempts), and
  a 500 ms body read timeout that is retried.

The bridge therefore serves each reply as one chunked FLAC stream, 48 kHz mono, at a
single-use address with a random token, and adds silence once the voice has gone quiet and
the puck is about to run out, so the stream never stalls between sentences or while Claude
uses a tool.

### 3.4 The wake word

- Spotted on the device by microWakeWord. The models are compiled into the firmware. They
  cannot be added at run time.
- The stock firmware has `okay_nabu` (the default), `hey_jarvis` and `hey_mycroft`, plus an
  internal `stop` model that is only armed while a reply plays.
- One wake word is active at a time (`max_active_wake_words = 1`). The voice assistant
  client can list them and choose one (`get_voice_assistant_configuration`,
  `set_voice_assistant_configuration`). The puck saves the choice in flash. The bridge does
  this when a satellite has `wake_word` set in the config.
- What the server learns: the phrase, in "start". Not the audio, not a score.
- A custom model is a `.tflite` file plus a JSON manifest (version 2). The manifest fields:
  `type` ("micro"), `wake_word`, `author`, `website`, `model` (the tflite file, relative to
  the manifest), `trained_languages`, `version` (2) and `micro` with `probability_cutoff`,
  `sliding_window_size`, `feature_step_size`, `tensor_arena_size` and
  `minimum_esphome_version`. In YAML a model is a short name, a `github://` path, a full URL
  to the manifest, or a local path.

### 3.5 The ring, the button, the dial, the mute switch

All of this is in the stock YAML and runs on the device.

| What you see or do | What it means |
| --- | --- |
| Warm white twinkle | Waiting for Wi-Fi details over Bluetooth (Improv). |
| Blue twinkle, or solid warm white | Starting up. Ends when a voice assistant client connects, or after 10 minutes. |
| Red twinkle | No Wi-Fi, or no API client connected. This is what the puck shows whenever the bridge is not connected to it. |
| Waiting, listening, thinking, replying | Driven by `STT_START`, `STT_VAD_START`, `STT_VAD_END`, and `INTENT_PROGRESS` or `TTS_START`. |
| Error | `ERROR` from the server. Goes back to idle one second after `RUN_END`. |
| Center button, one press | Stops, in this order: a ringing timer, a running voice run, an announcement, music. If nothing is running and the puck is not muted, it starts a voice run without the wake word. |
| Center button, double, triple, long press | Sent to API clients as an event entity. The bridge does not read entities, so these do nothing yet. |
| Center button, held | Factory reset: a warning sound at 10 seconds, confirmed at 22 seconds, reset on release. |
| Dial | The puck's own volume number, which API clients are told (its media player entity). With `wall_file` set and a screen speaking for the puck, the bridge turns each change into the wall tablet's volume and sets the number back to the tablet's level (`_watch_dial` in `satellite.py`), so the dial is the volume of everything. The wall's music player has a level of its own as well: every `wake` the bridge relays then carries `one_volume: true`, and the wall brings that player back to its usual level after each ducking, so the tablet's volume is the only knob. Otherwise: the puck's own speaker. |
| Mute switch | Cuts the microphones on the device and plays a sound. The server is not told. |

Timers: the server can send timer events (`send_voice_assistant_timer_event`). A finished
timer makes the puck ring until the button or the wake word stops it. Announcements: the
server can make the puck play an address at any time, and optionally listen afterwards
(`send_voice_assistant_announcement_await_response`). The bridge uses neither yet.

## 4. The sequence the bridge sends

| Moment | Bridge sends | Ring |
| --- | --- | --- |
| "start" arrives | Answers 0 (audio over the connection). `RUN_START {url}`, `STT_START`. Starts loading the voice and a Claude process. | Waiting |
| First 60 ms of speech | `STT_VAD_START` | Listening |
| 0.7 s of quiet after speech | `STT_VAD_END`, then transcribes. | Thinking |
| Words are known | `STT_END {text}`, `INTENT_START`, asks Claude. | Thinking |
| First sentence has audio | `INTENT_PROGRESS {tts_start_streaming: "1"}`. The puck fetches the stream. | Replying |
| Reply is complete | `INTENT_END {conversation_id, continue_conversation}`, `TTS_START {text}`, `TTS_END {url}`, `RUN_END`. The stream is closed once its last audio is sent. | Replying until playback ends, then idle |

The other endings:

| What happened | Bridge sends |
| --- | --- |
| Nobody said anything for 8 seconds (5 for a follow-up) | `RUN_END` alone, while the microphone is still open. Speech to text and Claude are not called. |
| The speech model heard no words | `STT_VAD_END`, `ERROR {code: stt-no-text-recognized}`, `RUN_END`. The ring does not show an error for this code. |
| Speech to text failed | Speaks "Sorry, I couldn't make that out. Try again." through the normal reply path. |
| Claude failed before saying anything | Speaks its usual apology through the normal reply path. |
| The voice is down | `ERROR` (the ring shows it), `RUN_END`. |
| Stop on the puck, or the puck hangs up the fetch | Kills the Claude process for that conversation, stops the voice, `RUN_END`. |
| A new "start" while a run is open | The old run is dropped and sends nothing more. One `RUN_END` per run, never from a replaced run. |
| The connection drops | The run is dropped. Nothing is sent. The bridge reconnects. |

Follow-up: when the answer ends with a question, `continue_conversation` is `"1"`. The puck
plays the reply, then opens the microphone by itself with the same conversation id. The
bridge keeps the same Claude conversation and waits 5 seconds for an answer instead of 8.

Every number above (0.7 s, 8 s, 5 s, the loudness thresholds) is a first guess. They are
constants at the top of `ember_bridge/satellite_audio.py`, marked for tuning on hardware.

## 5. What is in the bridge

| File | What it holds |
| --- | --- |
| `ember_bridge/satellite.py` | The connection to each puck (kept for ever, retried 2 s apart at first and up to 60 s), one run from "start" to `RUN_END`, and the only import of `aioesphomeapi`. |
| `ember_bridge/satellite_audio.py` | Hearing the end of a command by loudness, the FLAC encoder, and the small HTTP server the puck fetches replies from. |
| `ember_bridge/satellite_setup.py` | `python -m ember_bridge adopt <name>` and the pucks' lines in `check`. |
| `ember_bridge/ear.py` | Hearing on the server (section 9.2): the name detector, the watcher that runs it over a puck's stream, and the end-of-turn model. Loaded only when a puck has `"hearing": "server"`. |
| `tests/fake_puck.py` | A fake puck that plays the firmware's side: it stores the address, fetches when told, reports "announce finished" and starts a follow-up. |

With no `satellites` in the config, none of this is loaded. The bridge does not import
`aioesphomeapi`, opens no listener and starts no task. A test checks this in a fresh
interpreter.

A puck that is off, unreachable or has the wrong key is logged once and retried. It never
stops the bridge or a screen's turn.

### Config

Added to `~/.config/hearth-ember/config.json`:

```json
{
  "satellites": [
    { "name": "kitchen", "host": "192.168.1.60", "room": "kitchen speaker" }
  ],
  "satellite_audio_url": "http://192.168.1.55:8455"
}
```

| Key | Default | What it is |
| --- | --- | --- |
| `satellites[].name` | required | A short name for logs and commands. |
| `satellites[].host` | required | The puck's IP address. mDNS names do not cross into WSL. |
| `satellites[].port` | 6053 | The native API port. |
| `satellites[].encryption_key` | none | Written by `adopt`. |
| `satellites[].room` | the name | Words Claude can use for where the puck is. |
| `satellites[].speaker` | none | A household member's first name, when the puck is one person's. |
| `satellites[].wake_word` | none | The id of a wake word in the firmware (`hey_jarvis`). Unset leaves the puck as it is. |
| `satellites[].speak_on` | none | `wall` (or `phone`, `personal`): that kind of Hearth screen shows the puck's turns and says the answers through its own speaker (section 9.1). Unset, or no such screen open: the puck answers itself. |
| `satellites[].hearing` | none | `server`: the puck streams its microphone and the bridge listens for the name (section 9.2; needs the firmware in `ember-bridge/firmware/`). Unset or `puck`: the puck's own wake word. |
| `follow_up_seconds` | 6 | With `hearing: server`: how long she keeps listening after an answer that asked nothing. 0 turns it off. |
| `ear_threshold` | from the model file | The detector's bar (a score; 3.0 as trained). Higher = fewer false wakes, more misses. |
| `ear_looks` | from the model file | How many looks in a row must agree (2 as trained). 1 hears more in loud rooms and wakes by mistake more. |
| `ear_both_channels` | false | True: the microphone channel without noise suppression may set her off too (the better of the two scores counts). More false wakes; may hear a name the noise suppression smeared. |
| `ear_model`, `ear_threads` | the file in the repo, 2 | The detector's weights and its CPU threads. |
| `satellite_audio_url` | none | The address the puck fetches speech from, as the puck sees it. Without it a puck hears nothing. |
| `satellite_audio_bind` | `127.0.0.1` | Where the bridge listens inside WSL. |
| `satellite_audio_port` | 8455 | The port for both. |
| `satellite_audio_format` | `flac` | `flac`, or `wav` for firmware built with a WAV decoder. |

## 6. Firmware

### 6.1 The stock firmware is enough to start

Nothing has to be built or flashed to get a first answer out of the puck. The stock
firmware accepts any native API client as its voice assistant. With it the wake word is
"Okay Nabu", or "Hey Jarvis" or "Hey Mycroft" if `wake_word` is set in the config.

The release read for this plan is 26.9.0 (ESPHome 2026.9.0). 26.11.0 was a pre-release.
`python -m ember_bridge check` prints the version the puck actually has. If it is older than
26.9.0, update it first with the web installer over USB-C (section 13), from a desktop
Chrome or Edge.

### 6.2 Wi-Fi without Home Assistant

The factory firmware has Improv over Bluetooth and Improv over USB serial. Either gives the
puck its Wi-Fi name and password with no Home Assistant:

- Bluetooth: open `https://www.improv-wifi.com/` in Chrome or Edge on a laptop with
  Bluetooth, or in Chrome on Android. Connect to the puck, press the center button when
  asked (that is the authorization), and enter the network. The ring twinkles warm white
  while it waits.
- USB: connect the puck to a laptop with a USB-C data cable, open the web installer, connect,
  and choose the Wi-Fi option.

The ESP32-S3 uses 2.4 GHz Wi-Fi only.

These steps are from the firmware YAML and ESPHome's Improv documentation. They have not
been tried.

### 6.3 The API key

The stock YAML has `api: encryption:` with no key. Until a key is set the puck accepts a
client that uses the well-known all-zeros key. The first client to connect can set a real
key (`noise_encryption_set_key`). The puck stores it in flash, and from then on accepts only
that key. Only a factory reset removes it.

`python -m ember_bridge adopt <name>` is that first connection. It makes a random key, saves
it in the bridge's config, gives it to the puck and connects once more with it to be sure.
It never prints the key. Run it soon after the puck joins the network: until then anyone on
the home network could claim the puck first.

Firmware built on ESPHome 2026.8 or later accepts the all-zeros key. 2026.6 does not and
takes its first key over an unencrypted connection (2026.7 was not checked). `adopt` tries
the all-zeros key first and falls back to the unencrypted way. ESPHome's source says the
unencrypted way is to be removed after 2027.2.0.

### 6.4 Custom firmware, for "Penelope"

A custom wake word has to be compiled in. That means building the firmware with ESPHome and
flashing it. The model is `ember-bridge/wake-word/penelope.tflite` with its manifest
`penelope.json` (id `penelope`), trained on 2026-12-09 from synthetic voices only. Its
README has the recipe and the numbers: on voices it never heard it woke on 92 to 98 % of
quiet clips and 76 to 87 % of noisy ones, with 6 false wakes in 20 hours of other speech,
and near-misses ("develop", "calliope", "penny", the family's names) wake it on well under
1 % of tries. Being one word, it also wakes when someone talks about Penelope. It has not
been compiled into firmware or tried with a real voice, so expect to adjust its cutoff
after a few days of use. The first model, `hey_ember.tflite` (2026-12-08), is kept in the
same folder for history.

**Built and flashed on 2026-12-11.** The real overlay is
`ember-bridge/firmware/penelope-voice.yaml`, and `ember-bridge/firmware/build.sh` builds it
(ESPHome 2026.11.3 in `~/.local/share/esphome-venv`, working folder
`~/hearth-puck-firmware`, secrets from `~/.config/hearth-ember/puck-secrets.yaml`, mode
600: `wifi_ssid`, `wifi_password`, `api_key`). `build.sh --upload <puck IP>` flashes it over
Wi-Fi; the first one took 22 seconds, with no password. The puck is now `penelope-puck` and
reports `hey_jarvis, hey_mycroft, okay_nabu, penelope`, and with `wake_word: "penelope"` in
the bridge config it listens for Penelope. The key `adopt` saved still works because the
YAML sets the same key. The new model is appended after the stock ones. Later compiles
reuse the build folder.

The example below is the shape of that overlay, as first validated on 2026-12-08:

```yaml
# ember-voice.yaml
packages:
  # The stock firmware, pinned to a release tag.
  voice_pe: github://esphome/home-assistant-voice-pe/home-assistant-voice.yaml@26.9.0

esphome:
  name: ember-kitchen
  friendly_name: Ember Kitchen
  name_add_mac_suffix: false

wifi:
  ssid: !secret wifi_ssid
  password: !secret wifi_password

api:
  encryption:
    key: !secret ember_api_key    # must equal the satellite's encryption_key in the bridge config

time:
  - platform: sntp                # optional: nothing in the stock YAML uses the clock
    id: sntp_time
    timezone: America/New_York    # unverified: set the household's zone

micro_wake_word:
  models:
    # A path beside this YAML: copy penelope.json and penelope.tflite from
    # ember-bridge/wake-word/ into a "wake-word" folder there. Unverified.
    - model: wake-word/penelope.json
      id: penelope
```

`secrets.yaml` beside it holds `wifi_ssid`, `wifi_password` and `ember_api_key`. A remote
package cannot read secrets, which is why they are set here in the local file.

Things to know before building:

- A key in the YAML wins over a key saved in flash and cannot be changed at run time. Use
  the key `adopt` already saved: copy `encryption_key` for that satellite from the bridge's
  config into `secrets.yaml`. The other choice is to leave the `api:` block out and keep the
  key in flash. Whether a saved key survives the first custom flash is not verified.
- Pinning the YAML to a tag does not pin everything. The stock YAML takes its own
  components from the `dev` branch of `home-assistant-voice-pe` and its sounds from
  `raw/dev/sounds`, at any tag.
- The build made this way is the non-factory one. It has no Improv and no self-update. The
  Wi-Fi details are in the YAML, and updates are new builds.
- The stock YAML's wake word sensitivity control names `okay_nabu`, `hey_jarvis` and
  `hey_mycroft`. The overlay keeps all three for that reason. `penelope` uses the cutoff in
  its own manifest.
- Commands (now wrapped by `build.sh`): install ESPHome in its own environment
  (`uv venv ~/.local/share/esphome-venv`, `uv pip install --python
  ~/.local/share/esphome-venv/bin/python esphome`), then `esphome config ember-voice.yaml`,
  `esphome compile ember-voice.yaml` and `esphome upload ember-voice.yaml --device <puck IP>`.
  The stock firmware has ESPHome's network update (`ota: platform: esphome`) with no
  password, so the first upload should work over Wi-Fi. If it does not, flash
  the `.factory.bin` over USB-C with `https://web.esphome.io/`. The first compile downloads
  the ESP-IDF toolchain and takes a long time.

### 6.5 What in the stock YAML assumes Home Assistant

Less than the name suggests. There is no `homeassistant:` time source, no
`homeassistant.event` action and no service call in the stock YAML. What it assumes is "an
API client is connected":

- The ring twinkles red when no API client is connected, and the assistant is "not ready"
  when no voice assistant client is subscribed. The bridge being connected satisfies both.
- The double, triple and long press events, the wake word sensitivity select, and the
  switches and sensors are entities meant for Home Assistant's dashboard. Without a client
  that reads entities they are simply unused.
- The factory firmware's self-update is an update entity that Home Assistant would trigger.
  Without it, updates are done with the web installer or a custom build.
- The comment "Uses key set by Home Assistant" on `api: encryption:` is the run-time key
  from section 6.3. `adopt` does the same thing.

## 7. Networking

Two connections, in opposite directions.

**Bridge to puck, port 6053.** Outbound from WSL. WSL's NAT allows this with no change. Use
the puck's IP address in the config and give the puck a DHCP reservation on the router.

**Puck to bridge, port 8455.** Inbound. This is the one that needs work, because WSL2 in NAT
mode is not reachable from the home network. The options:

| Option | Verdict |
| --- | --- |
| Windows port proxy plus a firewall rule | **Recommended.** Two commands, no restart, affects one port. |
| WSL mirrored networking | Works in principle, but needs `wsl --shutdown`, which stops every service in WSL, and changes networking for all of them. Too wide for one port. |
| A relay program on Windows | Does the same as the port proxy with more moving parts, and still needs the firewall rule. |
| The Tailscale name (`headless-server.taile6320f.ts.net`) | Does not work. The puck is not on the tailnet and cannot resolve or reach that name. |

How the recommended option works: the bridge listens on `127.0.0.1:8455` inside WSL. WSL
already forwards Windows' own `127.0.0.1:8455` to it (verified on this machine). The port
proxy listens on the PC's LAN address and forwards to Windows' `127.0.0.1:8455`. The
firewall rule lets only the puck in.

Both commands need an **administrator PowerShell on Windows**. They were not run.

```powershell
netsh interface portproxy add v4tov4 listenaddress=192.168.1.55 listenport=8455 connectaddress=127.0.0.1 connectport=8455

New-NetFirewallRule -DisplayName "Ember satellite audio" -Direction Inbound -Protocol TCP -LocalPort 8455 -RemoteAddress <puck IP> -Profile Private -Action Allow
```

Then set `satellite_audio_url` to `http://192.168.1.55:8455`.

- `192.168.1.55` is the PC's wired address today. Give the PC a DHCP reservation too, or
  both the proxy and the config go stale when the address changes.
- The proxy rule survives restarts. It depends on the IP Helper service, which is running.
- Check the proxy: `netsh interface portproxy show v4tov4`.
- Check the path from Windows, once the bridge is running with a satellite configured:
  `curl.exe http://192.168.1.55:8455/ping` answers `ember`. This does not test the firewall
  rule, because the request comes from the PC itself.
- Undo: `netsh interface portproxy delete v4tov4 listenaddress=192.168.1.55 listenport=8455`
  and `Remove-NetFirewallRule -DisplayName "Ember satellite audio"`.

Not verified: the hop from the port proxy into WSL's localhost forwarding. If `/ping` works
on `127.0.0.1` but not on `192.168.1.55`, use the fallback: set `satellite_audio_bind` to
`0.0.0.0`, and point the proxy's `connectaddress` at WSL's own address (`wsl hostname -I`).
That address changes whenever WSL restarts, so the rule has to be made again each time.

The audio is plain HTTP on the home network. Each reply has its own address with a random
token, can be fetched once, and is forgotten after it is played or after a minute.

## 8. Arrival-day checklist

In order. Stop at the first step that does not behave as described and read the log.

Before the puck is powered:

1. Decide which computer will be used for Wi-Fi setup: a laptop with Bluetooth and Chrome or
   Edge, or one with a USB-C data cable.
2. On the router, be ready to add two DHCP reservations: the PC (`192.168.1.55` today) and
   the puck.

The puck:

3. Power it with a USB-C supply. The ring should show warm white, steady or twinkling.
4. Give it Wi-Fi (section 6.2). The ring changes to a blue twinkle: it is on the network and
   waiting for a client. After 10 minutes without one it changes to a red twinkle. Both are
   expected at this point.
5. Find its address in the router's client list (the name starts with
   `home-assistant-voice-`). Reserve it.

The bridge:

6. Add the satellite and `satellite_audio_url` to `~/.config/hearth-ember/config.json`
   (section 5).
7. Give the puck its key:
   `cd /mnt/d/Dev/hearth/ember-bridge && ~/.local/share/hearth-ember/venv/bin/python -m ember_bridge adopt kitchen`.
   Expect `adopt.done`.
8. Run `... -m ember_bridge check`. Expect a `check.satellite ready=True` line with the
   firmware version and `voice assistant: yes`. If the firmware is older than 26.9.0, update
   it with the web installer before going on.

Windows:

9. In an administrator PowerShell, run the two commands in section 7 with the puck's
   address.

Start:

10. `systemctl --user restart hearth-ember.service`, then
    `journalctl --user -u hearth-ember -f`. Expect `satellite.connected` and
    `satellite.wake_words`. The puck's ring should stop twinkling and go idle.
11. From Windows: `curl.exe http://192.168.1.55:8455/ping` answers `ember`.

Try it:

12. Say "Okay Nabu, what time is it." The ring should go waiting, listening, thinking,
    replying, idle, and the log should end with `satellite.run_end outcome=answered`.
13. Ask for something that uses a tool: "Okay Nabu, add milk to the shopping list." Check the
    list on a screen. It shows within about 20 seconds (section 9).
14. Ask something that needs a follow-up: "Okay Nabu, set a timer." Ember should ask for how
    long, and the puck should listen again without the wake word.
15. Stop a long answer with the center button, then with the word "stop".
16. Say the wake word and then nothing. The ring should return to idle after about 8
    seconds with no error.
17. Flip the mute switch and say the wake word. Nothing should happen.

If something is wrong:

| What you see | Where to look |
| --- | --- |
| `satellite.offline why=unreachable` | The address in the config, or the puck is not on Wi-Fi. |
| `satellite.offline why=bad_key` or `why=needs_key` | The puck has a different key. Factory reset it (hold the center button past the second sound), set up Wi-Fi again, `adopt` again. |
| The ring keeps twinkling blue or red | The bridge is not connected. Check the lines above. |
| The ring reaches "thinking" and the puck never speaks; the log has `satellite.audio_not_fetched` | The puck cannot reach `satellite_audio_url`: the port proxy, the firewall rule or the address. |
| The puck starts to speak and cuts off | The stream or its format. Read `satellite.run_end` and the puck's own log, and see section 12. |
| It cuts the person off, or waits too long after they finish | The thresholds at the top of `satellite_audio.py`. |
| It never hears speech (`outcome=nothing said` every time) | The loudness thresholds. The puck's microphone level is unknown until measured. |

Going back: remove `satellites` from the config and restart the service. The bridge is then
exactly what it was. To hand the puck to Home Assistant, factory reset it.

## 9. What the hub does for a puck

A puck's turn never goes through the hub: the bridge hears it, answers it and speaks it
without Hearth knowing a turn happened. Three things connect the two, all in `docs/ember.md`:

- **Tools.** `POST /api/ember/bridge/tools` runs a tool when `turn_id` is `null`. For a puck
  turn the bridge sends `"turn_id": null` and a `"device"` string (the puck's `room` or
  `name`), which the hub ignores today. The same allowlists apply. A turn from a screen
  sends exactly what it always did.
- **The household.** A screen's turn carries the family's time zone, the time there and the
  members. A puck's has none, so the bridge reads `GET /api/ember/bridge/household` while
  the person is still talking (2 seconds at most; without it Claude gets the home server's
  own clock and no names). A puck with `speaker` set is matched to that member, so a kid's
  own puck is answered as a kid is.
- **Screens hear about a puck's writes.** A write from a screen's turn reaches that screen
  on its stream. A puck's has no stream, so the hub stamps the areas it changed and every
  screen reads the stamps with its timers poll: "add milk" on the puck shows on the wall
  within about 20 seconds.

### 9.1 Speaking on a screen (`speak_on`)

Built 2026-12-11 for the living room: the puck is the ear, and the wall's Bluetooth speaker
is the voice. With `speak_on: "wall"` on a puck:

1. On the puck's "start", the bridge posts `POST /api/ember/bridge/relay?device=wall`
   `{event: "wake"}` while the person talks. The hub passes it to every open wall, which
   shows "listening" and turns its music down at once. The answer is how many walls heard it.
   A run begun by her name (not the listening after an answer) sends `sound: true`: the wall
   plays the two-note "heard you" sound through its own speaker, and the puck's chime is not
   used (2026-12-13: every sound comes from the room's speaker). A bridge that moves the
   wall tablet's own volume (`wall_file`) adds `one_volume: true`: the wall's music player
   then returns to its usual level after each ducking (`restScreenSpeaker`).
2. When the person stops, the bridge sends `STT_VAD_END` and, if a wall heard the wake, keeps
   the recording in memory (`RecordingShelf` in `turn.py`) and posts only its id to the same
   route (JSON `{recording: "r_…", conversation?, speaker?, heard?}`: `conversation` when the
   puck handed back a hub conversation id, `speaker` from the puck's owner). The puck's audio
   never goes to Hearth (2026-12-14, Mitchell: Hearth is on a public host; until then the WAV
   was posted, and Hearth now refuses one with 415). The hub makes it an ordinary wall turn
   (`wake: false`) carrying `recording_id`, and the bridge takes the recording back off its
   shelf when the turn comes back to it. The bridge's own turn loop answers it like any screen's turn,
   with voice ID, the household, tools and the conversation. The wall follows the turn
   (`{type: "turn"}` on its relay stream) and plays the answer through its own speaker.
3. The puck's ring stays on "thinking" (the firmware has no timeout in that state). The
   bridge waits on `GET /api/ember/bridge/relay/<id>?wait=60` until the wall posts
   `POST /api/ember/turns/<id>/played {expects_reply}` after its last sound.
4. Then `INTENT_END` and `RUN_END` end the run (in the firmware, `RUN_END` while it waits for
   a response means "nevermind" and goes idle). If the answer asked a question, the run
   ends instead with `continue_conversation: "1"` and a 0.3-second silent reply
   (`TTS_END`). The firmware only listens again after playing something, so the puck plays
   that silence and then listens for the answer in the same conversation.

A turn that ends with `done spoken: false` because music was started, paused or changed
(the bridge's `Parts.acted`) ends the run as "done on screen": the puck does not listen on
afterwards, and the wall brings its music back up at once instead of after its usual pause.

Fallbacks: no wall open (0 screens, 409, a hub without the route) means the puck answers by
itself, as before. If nobody speaks, `{event: "idle"}` releases the wall, and the wall also
gives up by itself after 20 seconds. A stop on the puck calls
`DELETE /api/ember/bridge/relay/<id>`, which cancels the turn and stops the wall. A stop on
the wall ends the turn, and the puck's wait ends unplayed. A wall that vanishes mid-turn is
treated as ended 30 seconds after the turn's end. The wall's own name-listening pauses
from the puck's wake until the turn is over, so one "Penelope" gets one answer.

Hearth restarting (a deploy): the wake and the hand-over are each tried again for
`RELAY_HUB_RETRY_SECONDS` (15). Only a try that certainly never reached Hearth is made
again (`HubUnavailable.reached` false: a refused connection, a 429, 502 or 503). One that
may have got through made a turn there, and a second hand-over would have the question
answered, and its tools run, twice. Once Hearth has been unreachable in this run, "no
screen" is tried again as well, for the moment between Hearth answering and the wall's
page reconnecting. After a failure that may have reached Hearth the puck answers by
itself, as after any failed hand-over; if Hearth did take the turn the wall answers too
(the cure would be a key on the relay route that lets Hearth know a repeat, not built).

Two limits on a run (2026-12-13): `MAX_RUN_SECONDS` (240) while the bridge is still working
on it, and `RELAY_MAX_SECONDS` (900) once a screen has the question, because how long the
wait takes is then the answer's length (a story ran past four minutes and the run ended as
a timeout with the wall still talking). Hearth unreachable for 240 seconds in a row during
that wait still ends the run. A stop at the button while the wake is still on its way ends
the run there; it used to carry on and ask Claude.

Routes: `GET /api/ember/relay?device=wall` (the wall's stream, device cookie) and
`POST /api/ember/turns/[id]/played` (device cookie); the three bridge routes use the bridge
token. All five are in `UNCOVERED_ROUTES`. The wall opens its stream in `EmberMount` when
`useDeviceClass()` is `wall` (`watchRelay` in `src/lib/ember/client.ts`).

### 9.2 Hearing on the server (`hearing`)

Built 2026-12-12. The puck's own wake word model missed too often with any noise in the
room (measured: about one name in three at ordinary noise levels, three in four when it is
loud), and its run cut people off: 0.7 seconds of quiet ended the recording, and the
microphone closed the moment the answer ended. With `"hearing": "server"` on a puck the
puck is only a microphone and a ring; the home server does the listening.

**What the puck does.** The firmware in `ember-bridge/firmware/` adds four actions to its
API. The bridge calls them; nothing else can (the API is encrypted with the puck's key).

| Action | What it does |
| --- | --- |
| `ember_listen` | Starts the voice assistant, which streams the microphone to the bridge and never stops by itself (the firmware has no timeout while streaming). |
| `ember_hush` | Stops it. |
| `ember_phase(phase)` | Shows a phase on the ring: 1 idle, 2 waiting for the command, 3 hearing it, 4 thinking, 11 error. |
| `ember_chime` | Plays the "heard you" sound from the puck's own speaker, when its "Wake sound" switch is on. |

At connect the bridge switches the puck's own wake words off (`listen_for(())`), calls
`ember_listen`, and keeps the stream alive: no audio for 1.5 seconds means it asks again.
Both microphone channels arrive (the one with noise suppression, and the one without that
the puck's own model listens to); only the first is listened to for the name, unless
`ear_both_channels` is on. On shutdown the bridge calls `ember_hush` and gives the
puck its wake word back, so a puck is never left deaf.

**Hearing the name** (`ember_bridge/ear.py`). `NameWatch` keeps the last 6 seconds of the
stream in memory. While there is any sound, it looks four times a second at the last
2 seconds of the channel with noise suppression (of both, with `ear_both_channels`, and
the better score counts: that was the rule until 2026-12-15, and the raw channel alone
set off a third or more of the false wakes): Whisper base.en's encoder (the bridge already has
faster-whisper) turns them into features, and a small network trained for this
(`wake-word/penelope-ear.npz`) scores them. The name counts when two looks in a row score
at or above the bar. One look takes about 5 ms of one core. A silent room is not looked
at. `ember-bridge/wake-word/README.md` has how it was trained and how it measures against
the puck's own model.

**The run** (`StreamRun` in `satellite.py`). The bridge makes the run itself; the firmware
is not in one, so no event is sent to the puck except through the actions above.

1. The recording starts 1.6 seconds before the name was heard, so "Penelope, what time is
   it" said in one breath is whole. That is counted from the moment the detector heard
   it, also when the words were checked first and the run begins later (the check takes
   over a second when the graphics card fails on a clip): the name's level and the room's
   are taken from that moment too. The ring shows "waiting" and the chime plays. The wall
   is told (`{event: "wake"}`) and turns its music down.
2. End of speech is patient. Talking is loudness and Silero's voice detector as before,
   plus a floor from the talker: sound a quarter as loud as the person who said the name
   is the room (a TV, the kids), not more talking. At 0.5 and 1.0 seconds of quiet the
   end-of-turn model (pipecat's smart-turn v3, about 27 ms a call) is asked whether the
   sentence sounded finished; it ends there when the model says so (0.6 at the first look,
   0.4 at the second) and at 1.6 seconds whatever it says. Without the model: 1.0 second,
   and the talker's floor still holds (`talker_floor`; until 2026-12-13 it went with the
   model, so a model that failed to load took the fence against a TV with it).
   Before ending on the model's word, the words so far are transcribed (graphics card
   only): a sentence that plainly stops mid-way ("On the settings page, when you swipe
   left or right,") waits for 2.5 seconds of quiet instead (2026-12-14). A command is
   recorded for 15 seconds at most, an answer to her question for 30.
3. The recording goes to the wall as in 9.1, with `heard=named`, and the bridge's turn
   loop takes the name off the words (`wake.after_name`; a name said twice, "Penelope.
   Penelope, pause", loses both, but "Penelope, Penelope Cruz was in..." keeps its
   second). The ring shows "thinking" until the wall has played the answer.
4. Then she listens again, without the name: `follow_up_seconds` (6) after an answer that
   asked nothing, 5 seconds after one that asked a question (one ending in a question
   mark, or whose last sentence asks them to talk: "Tell me what happened."). What is heard after a
   question is the answer to it. What is heard after anything else goes out with
   `heard=open`, and Claude is told it may not be meant for her: when it isn't, she answers
   only `PASS`, and the bridge ends the turn without showing or saying anything.

   A room is rarely quiet after an answer, so this listening is fenced in (the first
   evening on the real puck, 2026-12-12, it recorded a TV for 30 seconds, answered it, and
   listened again):
   - Sound much quieter than the person who just spoke is the room. Their level is kept
     for 90 seconds for this.
   - It records 8 seconds at most. Sound still going then was not a follow-up; nothing is
     transcribed or sent, and she goes idle.
   - After a `PASS` she does not listen again.
   - Two follow-ups in a row without her name, then she waits for her name (an answer to
     her own question doesn't count).

   A recording begun by the name is cut off at 15 seconds.
5. Her name while she is talking stops her and starts a new run. The button stops her, or
   starts listening when nothing is going on.
6. No wall open: the bridge hands the run to the firmware (`RUN_START` with the reply's
   address, `STT_VAD_END`, and so on as in section 4), the puck says the answer itself,
   and the stream is asked for again afterwards.

**Fallbacks.** Firmware without the actions, a detector that fails to load, or
`hearing` unset: the puck keeps its own wake word and everything in sections 3 to 9.1
applies unchanged. Voice training hushes the watcher instead of the wake words.

**Privacy.** The living room's sound now leaves the puck all the time, to the home server,
over the home network, inside the encrypted API connection. The bridge holds about six
seconds of it in memory and writes none of it down; only a question (from just before the
name to the end of the sentence) is transcribed and sent on, as before. The puck's mute
switch cuts the microphone in hardware and still works. Nothing in this goes to the hub or
outside the house. Since 2026-12-13, with `usage_dir` set, those question recordings (and
the ones her name started that came to nothing) are also kept on the home server for
`usage_days` days, readable by the bridge's user only, so the hearing can be improved against
what was really said (the bridge README, "The record of use"). What the room says when her
name wasn't heard is still never written down.

**A TV in the room** (2026-12-13) sets the detector off now and then, and its scores overlap
the family's own (TV: 3.06 to 4.28; real wakes that evening: 3.34 to 5.13). Two guards:

- A detection scored under 3.6 (`SURE_NAME_SCORE`) is not taken at its word. The last two
  seconds are transcribed (only when speech to text is on the graphics card, where that takes
  a tenth of a second) and the run begins only if her name is in the words. A refused one is
  logged as `satellite.name_unconfirmed` and kept in the record of use as "not her name",
  with its audio, so a wrongly refused name can be found.
- A recording the name started whose transcript doesn't hold her name is handed to Claude as
  `heard: "unsure"` (the bridge changes it from `"named"`; the hub never sees the value):
  she answers when the words are plainly a request and otherwise answers `PASS`, and then
  nothing is shown or said and the puck doesn't listen on.

- A detection scored 3.6 or over begins the run at once (no waiting), and the same words
  check runs alongside. The wake relayed to the wall waits up to half a second for it
  (`NAME_SOUND_WAIT_SECONDS`) and leaves `sound` out when her name is not in the words: she
  listens and the ring lights, but the room's speaker stays quiet. The record of use keeps
  `name_in_words` for the run. A TV scored 4.23 with "What else? She loves you".

The words check is deliberately narrow. Measured on the family's own "Penelope" recordings:
written as her name 66 times in 68 in a quiet room, but 52 in 70 with music 10 dB under the
voice, 39 in 70 at 5 dB under, and 35 in 70 with other talk 10 dB under. Applied to every
detection it would refuse about half the real wakes whenever something else is playing.

**In the log:** `satellites.hearing` (the detector and the end-of-turn model loaded),
`satellite.stream_start`, `satellite.name_heard` (with the score), `satellite.pause` (the
end-of-turn model's answers, at debug), `satellite.run_on` (the listening after an answer
gave up on sound that never stopped), `turn.passed`, and every ten minutes
`satellite.listening`: how many looks the detector took, its best score, and the room's
quietest and loudest quarter second, in numbers only.

**CPU.** numpy's OpenBLAS starts a thread per core and they spin after each small matrix
product, which the detector does four times a second: three cores were busy doing nothing
until `ember_bridge/__init__.py` set `OPENBLAS_NUM_THREADS=1`. With it the whole bridge
uses about an eighth of one core while the room has sound in it.

Still missing, and not built on either side:

- **Timers do not ring on the puck.** "Set a timer" from a puck sets Hearth's timer, which
  rings on the screens. For the puck to ring, the bridge needs to learn about timer changes
  (a read, or a field in the long poll) and pass them on with
  `send_voice_assistant_timer_event`.

**The first evening on the real puck (2026-12-12, living room, people and a TV in it).**
Checked with a spoken clip played through the wall's speaker, and by the family using it:

- "Penelope, what time is it?": name heard (scores 3.5 to 4.1 for the clip, 3.6 to 4.8 for
  people in the room), the name taken off, the end judged 1.3 to 1.9 s after the name,
  the wall's answer starting about 2.4 s after the end of the question.
- A follow-up without the name ("And what day is it tomorrow?") was answered. A sentence
  not meant for her ("No, the blue one goes in the dishwasher.") got `PASS`, no sound, and
  no more listening. Room sound that went on through the listening was dropped at 8 s.
- Not seen: a false wake that could be told from a person saying the name. Ten minutes of
  that room: 2,328 looks, quietest quarter second 42 (RMS), loudest 14,970, so with people
  in the room the detector looks nearly all the time (an eighth of one core).
- One recording begun by the name ran to the 15 s limit: sound in the room, as loud as
  the speaker, never let it end. `train-ear/endpoint_noise.py` measures that case (twelve
  spoken commands over continuous talk; `ember-bridge/wake-word/README.md` has the table):
  with the talk 5 dB or more under the person the recording ends a median 0.5 to 1.1 s
  after they stop; at the same level, 2.5 s, 10 s at worst. Two other rules were tried
  and not kept (a floor raised from the room's level before the name; asking the
  end-of-turn model with no pause): no better, and they cut people off.

## 10. Music on the puck, later

The puck's media player plays any FLAC or MP3 it can fetch over HTTP, so the bridge could
start a radio stream or a file with one media player command over the same API connection.
Spotify is different: its audio cannot be fetched from an address, it needs a Spotify
Connect receiver, and the puck is not one. The two routes are a receiver on the home server
(librespot) whose output the bridge encodes and serves to the puck the way it serves speech,
or the firmware's Sendspin player, which wants a Sendspin server such as Music Assistant
(found by mDNS, TCP port 8928) that has its own Spotify provider. Neither was tested, and
mDNS discovery from WSL is its own problem. Speech would need to duck or pause the music,
which the stock firmware already does for announcements.

## 11. Existing projects

One project that serves a Voice PE without Home Assistant was found:
`ottocoster/voicepe-standalone`. It is a single script built around a different speech
service, with no license and no users to speak of. Its notes on the hardware agree with the
firmware source, which was useful as a second opinion. It is not something to build on.
`OHF-Voice/linux-voice-assistant` is the reverse: a satellite, not a server. The reference
implementation of the server side is Home Assistant's own `assist_satellite.py`, and that is
what the bridge's event order was taken from.

## 12. Not verified on hardware

Everything that touches the real device. In rough order of risk:

1. That the puck plays the bridge's FLAC stream at all: a chunked HTTP response, a header
   with no length, silence padding in the middle. The format matches what Home Assistant
   sends, but the bytes come from a different encoder.
2. The 2-second playback watchdog in firmware 2026.9.0 against a reply that pauses while
   Claude thinks or uses a tool. The silence padding exists for this. It is a guess that it
   is enough.
3. Hearing the end of a command. The thresholds are guesses, and the puck's microphone level
   after its own gain and processing is unknown. (Server hearing, 9.2: tried in the real
   room on 2026-12-12; see the end of 9.2.)
4. How well the speech model does on the puck's microphone audio.
5. The follow-up: that the puck restarts by itself after `continue_conversation`, with the
   same conversation id, and that 5 seconds is a sensible wait.
6. Stopping: that the button and the "stop" word reach the bridge as described, at each
   stage of a run.
7. `adopt`: setting the key with the all-zeros key on real firmware, and the fallback for
   older firmware.
8. Choosing the wake word over the API, and that the puck keeps the choice.
9. The port proxy into WSL's localhost forwarding, and the firewall rule.
10. Wi-Fi setup by Improv, and the factory reset timings. The support pages could not be
    read.
11. The Penelope wake word on a real voice: the firmware is flashed (2026-12-11) and the
    puck reports it, but nobody has said it to the puck yet.
12. Which firmware version the puck arrives with. The run-time behavior differs between
    versions (the 2-second and 15-second waits, the all-zeros key).
13. Delay from the end of speech to the first sound. Not measured.
14. The `wav` format option, which needs custom firmware.
15. Long connections: whether the API link survives a night, a router restart, a firmware
    update. Reconnection is tested only against the fake.
16. The second microphone channel newer firmware sends is ignored by the firmware's own
    runs. Server hearing looks at it when it arrives; whether this firmware sends it was
    not checked.
17a. Server hearing (9.2), not yet tried by a person: her name said while she is talking
    (barge-in), the button, a whole day of false wakes (TV, the family's own talk), a
    quiet night's microphone level against the gate (40), the "heard you" sound.
17. Music, timers on the puck and announcements are not built.

## 13. Sources

Client library and reference server:

- `aioesphomeapi`: https://github.com/esphome/aioesphomeapi (46.34.0 from PyPI)
- Home Assistant's satellite: https://github.com/home-assistant/core/blob/dev/homeassistant/components/esphome/assist_satellite.py
- Home Assistant's audio proxy: https://github.com/home-assistant/core/blob/dev/homeassistant/components/esphome/ffmpeg_proxy.py

Firmware:

- Voice assistant state machine: https://github.com/esphome/esphome/blob/2026.9.0/esphome/components/voice_assistant/voice_assistant.cpp
- API key handling: https://github.com/esphome/esphome/blob/dev/esphome/components/api/__init__.py and https://github.com/esphome/esphome/blob/dev/esphome/components/api/api_connection.cpp
- HTTP audio source: https://github.com/esphome/esphome/blob/2026.9.0/esphome/components/audio_http/audio_http_media_source.cpp
- Which decoders are compiled: https://github.com/esphome/esphome/blob/2026.9.0/esphome/components/audio/__init__.py and the `media_player` and `audio_file` components beside it
- Decoder library: https://github.com/esphome-libs/micro-decoder and https://github.com/esphome-libs/micro-wav
- The puck's firmware: https://github.com/esphome/home-assistant-voice-pe (`home-assistant-voice.yaml`, `home-assistant-voice.factory.yaml`)
- Wake word models: https://github.com/esphome/micro-wake-word-models and https://github.com/kahrendt/microWakeWord

Documentation, read from its source repository https://github.com/esphome/esphome.io (branch
`current`, folder `src/content/docs/components/`): `voice_assistant.mdx`,
`micro_wake_word.mdx`, `api.mdx`, `packages.mdx`, `improv_serial.mdx`, `improv_ble.mdx`,
`media_player/speaker_source.mdx`, `media_source/audio_http.mdx` and `sendspin.mdx`. The
rendered pages are under https://esphome.io/components/. Sendspin: https://www.sendspin-audio.com

Setup:

- Web installer: https://firmware.nabucasa.com/install/voice-pe/
- Improv over Bluetooth: https://www.improv-wifi.com/
- Not readable by an automated fetch (403): https://support.nabucasa.com/hc/en-us/articles/25800178374557-Resetting-Home-Assistant-Voice-Preview-Edition and https://support.nabucasa.com/hc/en-us/articles/25800241218717

Other projects:

- https://github.com/ottocoster/voicepe-standalone
- https://github.com/OHF-Voice/linux-voice-assistant
