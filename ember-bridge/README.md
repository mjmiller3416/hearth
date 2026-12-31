# Ember bridge

Ember is the family's voice assistant in Hearth. This folder is the half that runs at home,
on headless-server. Hearth (on Railway) can't reach the home server, so the bridge calls
out: it asks Hearth for the next thing someone said, works out the answer, and posts the
answer back in pieces as they are ready.

For each turn the bridge:

1. turns the recording into words (faster-whisper, on the CPU);
2. for a screen that is listening for the wake word, checks the words are for Ember and
   takes her name off the front, or tells Hearth to ignore the recording;
3. asks Claude (the Claude Code CLI on the household subscription, with a closed set of
   tools);
4. speaks the answer sentence by sentence (the Qwen3-TTS voice worker, voice "Narrator")
   and sends the sound back with the text.

The contract with Hearth is `docs/ember.md` in the repo root. Nothing here is part of the
Next.js app or its Docker image.

## What it needs

- WSL on headless-server, with the Claude Code CLI signed in at `~/.local/bin/claude`. There
  is no Anthropic API key, and the bridge never passes one on.
- The voice worker (`gpu-workers/worker/qwen_server.py`). From WSL it is reached at
  `https://headless-server.taile6320f.ts.net:8451`. Its token is read from
  `/mnt/d/Dev/gpu-workers/.local/voice-worker.json` each time it is needed and is
  never copied or logged. If the worker is down, answers still arrive as text.
- `uv` at `~/.local/bin/uv` to make the Python environment. WSL's own `python3` has no
  `venv` module installed, so plain `python3 -m venv` fails here.

## Install

The Python environment lives outside the repo:

```bash
~/.local/bin/uv venv --python 3.12 --seed ~/.local/share/hearth-ember/venv
~/.local/bin/uv pip install --python ~/.local/share/hearth-ember/venv/bin/python \
    -r /mnt/d/Dev/hearth/ember-bridge/requirements.txt
```

Make the bridge's token. This writes a new random token into
`~/.config/hearth-ember/config.json` (creating the file if needed, readable only by you)
and prints only the token's SHA-256 digest:

```bash
cd /mnt/d/Dev/hearth/ember-bridge
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge token
```

Put the printed digest in Hearth's `HEARTH_EMBER_BRIDGE_SHA256` on Railway. The variable
takes a comma list, so to change tokens later: run `token` again, add the new digest beside
the old one, restart the bridge, then remove the old digest. Running `token` replaces the
token in the file at once, so the bridge can't reach Hearth until the new digest is there.

Check that every piece is ready (prints no secrets):

```bash
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge check
```

Install and start the service:

```bash
install -m 644 /mnt/d/Dev/hearth/ember-bridge/hearth-ember.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hearth-ember.service
```

The user manager already starts at boot on this machine (lingering is on), so the bridge
comes back after a restart of WSL.

## Start, stop, logs

```bash
systemctl --user status hearth-ember.service
systemctl --user restart hearth-ember.service     # after a config change or a code update
systemctl --user stop hearth-ember.service
systemctl --user disable --now hearth-ember.service
journalctl --user -u hearth-ember.service -f
journalctl --user -u hearth-ember.service --since "1 hour ago"
```

To run it in a terminal instead: `~/.local/share/hearth-ember/venv/bin/python -m ember_bridge run`
from this folder.

A log line is the level, an event name and `key=value` fields. Each turn ends with one
`turn.end` line that holds its timings in seconds (`t_transcript`, `t_first_text`,
`t_first_audio`, `t_total`). Sound, tokens and keys are never logged. What people said and
what Ember answered are logged only when `"log_level": "debug"` is set; at the normal level
a line holds only the number of characters.

## Config

`~/.config/hearth-ember/config.json`. `config.example.json` in this folder shows the usual
keys. Every key is optional except `bridge_token`. Restart the service after a change.

| Key | Default | What it is |
| --- | --- | --- |
| `hub_url` | `https://hearth-production-e964.up.railway.app` | Where Hearth is. |
| `bridge_token` | none | Written by `python -m ember_bridge token`. Never type one by hand. |
| `model` | `haiku` | The Claude model (`haiku`, `sonnet`, `opus` or a full model name). |
| `voice` | `Narrator` | The voice worker's voice. The worker's `/voices` lists them. Always sent with every request. |
| `stt_model` | `small.en` | The speech model. `base.en` is about 0.4 seconds quicker and a little less accurate. |
| `govee_api_key` | none | The key for the lights. See Lights. |
| `effort` | unset | Passed to Claude as `--effort` (`low`, `medium`, `high`, `xhigh`, `max`) when set. Higher is slower. |
| `voice_url` | `https://headless-server.taile6320f.ts.net:8451` | Where the voice worker is. |
| `voice_token_file` | `/mnt/d/Dev/gpu-workers/.local/voice-worker.json` | The file holding the worker's token (key `token`). |
| `claude_command` | `~/.local/bin/claude` | The Claude Code CLI. |
| `stt_threads` | `8` | CPU threads for speech to text. More was slower on this machine. |
| `warm_on_wake` | `true` | Ask the voice worker to load its model as soon as any recording arrives from a listening screen, even one that turns out not to be for Ember. Keeps the first spoken answer quick, at the cost of keeping about 8 GB of GPU memory in use while people are talking near a listening screen. Set `false` to load it only once Ember has been addressed. |
| `keep_voice_ready` | `false` | `true`: every 10 minutes, ask the voice worker to stay loaded, so the first answer after a quiet spell isn't 3 to 10 seconds late (it unloads after 30 idle minutes). Holds about 8 GB of GPU memory. It won't load the voice with under 12 GB free, and lets a loaded one go with under 3 GB free. Journal: `voice.keep_ready`. On in the live config since 2026-12-27. |
| `log_level` | `info` | `debug` also logs the words. |
| `voices_dir` | `~/.local/share/hearth-ember/voices` | Each person's voice recordings and fingerprint. See Who is speaking. |
| `speaker_model` | `~/.local/share/hearth-ember/models/wespeaker_en_voxceleb_resnet34_LM.onnx` | The fingerprint model (`python -m ember_bridge voice-model`). |
| `face_model` | `~/.local/share/hearth-ember/models/face_detection_yunet_2023mar.onnx` | The wall camera's face detector (`python -m ember_bridge face-model`); also needs `wall_file`. |
| `face_recognizer_model` | `~/.local/share/hearth-ember/models/face_recognition_sface_2021dec.onnx` | Face prints, for teaching and watching (same command). Without it only the camera check works. |
| `faces_dir` | `~/.local/share/hearth-ember/faces` | Each person's face prints, one owner-only file each. Never leaves this machine. |
| `speaker_threshold` | `0.50` | How alike (cosine) a voice must be to someone's fingerprint to be named. |
| `speaker_margin` | `0.15` | How far ahead of the next person the best match must be. |
| `stt_device` | `cpu` | `cuda`: speech to text runs on the graphics card (the model in `stt_gpu_model`), about ten times quicker and better over music. `stt_model` stays loaded on the CPU and answers whenever the card can't. Needs the NVIDIA libraries in the venv (see Install). |
| `stt_gpu_model` | `large-v3-turbo` | The speech model used on the graphics card. About 1.6 GB of its memory. |
| `usage_dir` | unset | Keep a record of real use here: one line per turn and per puck run, with the recording. See The record of use. Unset: nothing is kept. |
| `usage_days` | `30` | How many days of that record are kept. |
| `wall_file` | unset | The wall tablet's settings file (`tablet_ip`, `remote_admin_password`, as `~/.config/hearth-wall/config.json` has them). Set: "louder", "quieter", "volume five" and a puck's dial change the tablet's own volume, so there is one volume for everything its speaker plays. Unset: they change the music's volume only. |
| `tv_file` | unset | The living room TV's pairing file, written and set by `tv-pin` (see The living room TV). Unset: the TV tools say how to pair it. |
| `voice_choices` | unset | Voices the family can step through by saying "change your voice": names on the voice worker, separated by commas. The one chosen is kept in the state folder and wins over `voice`. |

## The record of use

With `usage_dir` set, everything said to her is kept on this machine so the hearing can be
improved against what the family really said, not against made-up tests:

- `<usage_dir>/<YYYY-MM-DD>/log.jsonl`: one line per turn (how it was heard, the transcript,
  the words after her name, who it sounded like with every member's score, the reply, the
  tools called, the timings, and whether it was done at once without Claude) and one per
  puck run (what started it, the name detector's score, how it ended).
- The recording beside it as a WAV: each turn's, and each run's that came to nothing
  ("nothing said", a run-on, a stop), which is the only way to tell those apart later.
- Folders and files are readable by this user only. Days older than `usage_days` are deleted.
  Nothing leaves the machine. Voice lessons (Settings → Voices) are not kept here.

```sh
python -m ember_bridge usage                 # the latest day, a line each
python -m ember_bridge usage --day 2026-12-13 --last 20
python -m ember_bridge usage replay          # transcribe every kept recording again and
                                             # print the ones that come out differently now
```

`usage replay` is the test for a change to speech to text (a model, a hint, a setting): run
it before and after.

## Tests

```bash
cd /mnt/d/Dev/hearth/ember-bridge
source ~/.local/share/hearth-ember/venv/bin/activate
python3 -m pytest
```

About a minute. These use a fake hub (`tests/fake_hub.py`), a fake voice worker and a fake
`claude`, and touch nothing real. They cover the wake word, cutting a reply into sentences,
batching and ordering of events, stopping a turn, the requests sent to Govee, the config
file and the `token` command, the tool endpoint Claude talks to, and the whole loop.
The Voice PE pucks are covered the same way, against a fake puck (`tests/fake_puck.py`).

The real run uses the real `claude`, the real speech model and the real voice worker, with
only the hub faked. It uses a little of the subscription and takes about 30 seconds:

```bash
EMBER_E2E=1 python3 -m pytest -m e2e
```

It prints how long each step took, and it proves the tool lock-down (see below).

`python3 tests/fake_hub.py` starts a fake hub you can type questions into. Point a config at
the address it prints (`HEARTH_EMBER_CONFIG=/some/file.json` picks another config file) to
try the bridge by hand without Hearth.

## How fast it is

Measured on headless-server on 2026-12-08 with the real `claude` (haiku), the speech model
and the voice worker, the hub faked on the same machine. Seconds from the bridge receiving
the turn, voice model already loaded:

| Turn | Words known | First text | First sound |
| --- | --- | --- | --- |
| Typed, new conversation | at once | 0.78 to 0.93 | 1.28 to 1.70 |
| Typed, same conversation | at once | 0.50 to 0.88 | 1.00 to 1.20 |
| Spoken, with the wake word | 0.64 to 0.72 | 1.17 to 1.26 | 1.65 to 1.72 |
| Spoken, not for Ember | 0.60 to 0.69 (ignored) | | |

Claude's first words take the longest (about half a second once a process is running),
then speech to text (about 0.65 seconds), then the voice's first sound (about 0.45 seconds
after a sentence is complete). In the house, add the trip to Railway and back for each
piece.

Since 2026-12-13, with `stt_device: "cuda"`, speech to text takes about 0.12 seconds instead
of 0.65 to 1.8, a puck's run works the words out while its recording travels to the hub and
back, and the plain commands in `ember_bridge/quick.py` (pause, skip, louder, the time, a
room's lights on, off, to a brightness or a color, the Christmas lights, the TV on or off, what song
this is) are done without Claude at all. For the rest, the lights' names are in the note Claude
reads, so it changes them without listing them first.

Three things keep it quick: a Claude process is started the moment a turn arrives, while
the recording is still being transcribed, and is then kept for the conversation; the voice
worker is asked to get ready at the same moment; and the first sentence is sent to the
voice as soon as it is complete, while Claude is still writing the rest.

The voice worker unloads its model after 30 idle minutes. The next answer then has to wait
for it to load. If a sentence's sound has not started within 6 seconds, the bridge stops
trying for that turn: the text still arrives and the turn ends with `spoken: false`, so the
screen can read it out itself. The worker keeps loading, so the following answer is spoken.

## What Claude can and can't do

Each conversation gets its own `claude` process, started with a closed set of tools:

- Hearth's own tools, exactly as Hearth lists them, run by Hearth with the turn's id;
- five tools for the lights;
- six for the living room TV (see The living room TV below);
- Claude Code's built-in web search and web page reader.

Nothing else: no shell, no file tools, no subagents, no skills, no user or project
settings, no CLAUDE.md or memory, no hooks, and none of the account's claude.ai connectors.
The process runs in an empty folder and keeps no transcript on disk. The page reader is
also kept away from this machine, the home network and the tailnet.

`ember_bridge/brain.py` holds the command line with a comment on every flag. Three checks
stand behind it:

- On every turn the bridge reads the CLI's own list of the process's tools. If it ever
  holds something outside the closed set, the process is killed and nothing it wrote is
  passed on (`claude.not_locked_down` in the log).
- `tests/test_brain.py` checks the command line and the environment.
- The real run (`EMBER_E2E=1`) asks the model to name every tool it has, compares the CLI's
  own list with the expected one, asks it to read a file and run a shell command, and has
  the page reader try addresses at home.

The bridge serves its tools to Claude over HTTP on `127.0.0.1` (the MCP protocol), on a
port picked at start, with a separate address and password for each Claude process. HTTP
was chosen over a child process on stdio because the tools need the running bridge (the
turn's id, the connection to Hearth, the lights' cache), and because nothing secret then
has to be handed to another program.

A conversation is kept for 10 minutes after its last turn, then dropped. At most four
Claude processes are kept (about 150 MB each); a conversation that loses its process gets a
new one that is told the last few exchanges.

## The living room TV (VIZIO)

`ember_bridge/tv.py` talks to the TV's own SmartCast API on the home network
(`https://<tv>:7345`, self-signed). Penelope's TV tools: `tv_status` (on, and the app on
screen), `tv_power`, `tv_button` (play, pause, skip ahead/back, volume up/down, which the
sound bar follows, mute, home, back, OK, arrows), `tv_input` (see below), `tv_open_app` (Netflix, YouTube, Prime
Video, Disney+, Paramount+, Peacock, Max; turns the TV on first) and `tv_play` (a Netflix
title or a YouTube video). Done without Claude: "turn the TV on/off", "pause/resume the
TV" (or "the movie", "the show"), "turn the TV up/down" (three presses), "mute the TV",
"open Netflix" / "put on Disney Plus", "switch the TV to Xbox" / "change the input to HDMI 2".

**Inputs** (2026-12-21): `tv_input` takes the name given to an input on the TV, its socket, or
"antenna", "SmartCast" and the like. The list is read from the TV each time, so renaming an
input in the TV's own settings is all it takes to teach Penelope a new device. That day it was
HDMI-1 "VIZIO AIO" (the sound bar), HDMI-2 "XBOX", HDMI-3, COMP and the tuner. It is reported
done only once the TV says the input is showing. It can't turn on what is plugged in. Reading
the inputs was checked on the TV; the switch itself follows pyvizio and is untried on it.

What works for titles, and what doesn't (each tried on the TV, 2026-12-13):

- **Netflix**: opens on a title when it starts fresh with a deep link, so a running Netflix
  is closed first through the TV's DIAL server (port 56789). Claude finds the title's number
  with a web search (netflix.com/title/<n>). Netflix still asks whose profile it is.
- **YouTube**: ignores links at launch and over DIAL; a video plays by casting it to the
  TV's Chromecast (pychromecast, port 8009, about 8 s), signed out. The bridge finds the
  video with YouTube's own search page (only the words are sent).
- **Prime Video, Disney+, Paramount+, Peacock, Max**: open, but take no title yet. Their
  launch addresses (`/app/current` shows them) may take one; untried.
- **Profiles**: the remote's arrows don't reach Netflix (OK does), so Penelope can't pick a
  profile there. Picking the speaker's profile elsewhere is untried.
- The fast-forward key scrubs until play is pressed (Max), so `skip_ahead` presses play after
  two seconds a press. There is no "next episode" key.

Pairing, once, with the TV on and someone in front of it:

1. `python -m ember_bridge tv-pair 192.168.1.209` (the TV's address): the TV shows a PIN.
2. `python -m ember_bridge tv-pin <PIN>`: the token, the TV's MACs and its broadcast
   address go into `tv.json` beside the config (owner-only) and `tv_file` is set in the
   config. Restart the service.

Until then the TV tools answer that it isn't set up and how. `check` says whether it is
paired and on. The TV shows "Penelope" in its paired devices; removing her there means
pairing again.

Facts (the household's TV, 2026-12-13): model VQM65C-1004, SmartCast API 3.7.3, at
192.168.1.209 (MAC 24:ee:5d:19:c1:aa; give it a DHCP reservation, the address is in
`tv.json`). Whether it is on (`/state/device/power_mode`) reads without pairing; the power
keys (`/key_command/`, codeset 11, code 1 on, 0 off) need the token in the `AUTH` header.
Turned off, the TV leaves the network about 16 to 18 seconds later (Eco power mode). "On"
then sends a Wake-on-LAN packet to its Wi-Fi MAC (to its address and to 192.168.1.255,
UDP 9 and 7), which turns it on, picture and all; it answers again in about 4 seconds and
the whole command takes about 6. That goes straight out of WSL (its NAT passes it; checked
2026-12-13). A TV switched off moments ago still answers "off" until it goes; "on" then waits for it to
leave the network and wakes it. Pressing power-on in that window was ignored, and the
Wake-on-LAN that followed brought back the sound without the picture (2026-12-13).

## Lights (Govee)

With no `govee_api_key`, every light tool answers that the lights aren't set up and how to
get a key. To set them up:

1. In the Govee Home app: Profile, then Settings, then Apply for API Key. The key comes by
   email. Asking for a new key cancels the old one.
2. Put it in the config as `govee_api_key` and restart the service. The wall's Lights page
   uses the same key (`GOVEE_API_KEY` on Railway); asking Govee for a new key switches the old
   one off, so a new key goes to both places.

Ember can then list the lights with their state, turn them on or off, and set brightness,
a color (by name or red, green, blue) or a color temperature, for one light, several, or
all of them. Govee's API has no rooms or groups, so a room word such as "kitchen" picks
every light with that word in its name: name the lights in the Govee app accordingly.

Lights on a Govee smart plug count as a light when the plug's name says so ("Christmas
Lights", "Desk Lamp"); they switch on and off and nothing else, and a plug named anything
else is never touched. A light whose name doesn't say its room gets one from `LIGHT_ROOMS`
in `govee.py` (the Christmas lights are in the living room; the Lights page has the same
table in `src/lib/govee/types.ts`, so change both). A light's exact name picks that light
alone, so "turn off the living room light" leaves the tree lit and "the living room
lights" switches both. "The Christmas tree" finds the Christmas lights.

The bridge keeps the list of lights for 10 minutes and stays under Govee's limits by
waiting when it has to. The facts it relies on (the address, the header, the limits) are
at the top of `ember_bridge/govee.py` with the pages they came from. The requests are
tested against a fake. Against Govee itself (key set 2026-12-08), listing the lights and
reading their state work (11 lights, and since 2026-12-13 the Christmas lights' plug, which
took an on/off command: it was sent the state it was already in); brightness, color and
color temperature have not been tried from the bridge yet.

## Who is speaking

Each person teaches Penelope their voice once, from Settings → Penelope → Voices on any
screen: about ten short sentences, then her name 15 to 20 times. Each recording comes here as
a turn with a `voice` field (docs/ember.md) and stays here, in `voices_dir` (folder 0700,
files 0600):

- Sentences become a fingerprint: a 256-number speaker embedding from WeSpeaker ResNet34,
  run by sherpa-onnx on the CPU (about 20 ms a clip). A person is recognised once six are
  learned; their fingerprint is the mean of them. The WAVs are kept too, so a better model
  can enrol everyone again without asking.
- The name clips are only kept (`<key>/wake-<n>.wav`), as real voices for the next
  training of the puck's wake word (`wake-word/`).
- Every spoken turn (screen or puck) is compared alongside speech to text. A match above
  `speaker_threshold` and `speaker_margin` ahead of the next person names the speaker: the
  screen shows the name, and Claude is told who it is ("recognised by voice"), which
  outranks the screen's lens or the puck's owner. Kids get the kid Penelope from this.
- It is attribution, not security: a voice can be imitated. Nothing that needs a parent
  depends on it.
- Hearth only learns counts (`POST /api/ember/bridge/voices`, on start, after each change,
  every two minutes). "Forget" in Settings deletes the person's folder and fingerprint.

Install the model (downloads 26 MB, kept only if its SHA-256 matches):

```bash
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge voice-model
```

Without `sherpa-onnx` or the model the bridge runs as before and nobody is recognised;
`check` says which is missing. Tested 2026-12-09 on five synthetic voices: 30 of 30 clips
named correctly, own-voice scores 0.43 to 0.95 (mean 0.72), the closest stranger 0.49.
Never yet tried with the family's real voices: if someone is often missed, lower
`speaker_threshold` a little; if someone is taken for someone else, raise `speaker_margin`.

### The wall's camera (who is in front of it)

The wall switches to the page of whoever stands in front of it (`ember_bridge/faces.py`).
Stills come from Fully Kiosk's motion detection (`getCamshot`, 352×288), which the bridge
switches on only while Hearth wants the camera: watching (a wall is awake and someone is
taught), teaching (Settings → Faces) or a camera check (Settings → Camera check). While
watching, a still is fetched only for a few seconds after someone starts talking to Penelope
(two a second), unless Hearth asks for a steady watch (its face switch, off since 2026-12-19):
every fetch can crash the kiosk app (`GLANCE_SECONDS` in `faces.py`). Each still
is decoded and measured in memory and dropped; nothing is written. OpenCV's YuNet finds
faces and SFace turns each into a print of 128 numbers. Teaching keeps 15 clear prints of a
person in `faces_dir`; watching compares each face with everyone's (mean of the three
closest, at least 0.45 and 0.07 ahead of the next person) and tells Hearth when the same
person is in 2 of 3 looks, two faces are there, or the person it named hasn't been seen for
45 s (nobody there, or only a face it doesn't know). Hearth gets
names and counts, never a print. Needs `wall_file`, `opencv-python-headless` and the two
models (YuNet 230 KB, MIT; SFace 37 MB, Apache-2.0; each kept only if its SHA-256 matches):

```bash
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge face-model
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge faces   # who is known, how far apart
```

The journal has `faces.presence` (who, with every person's score), `faces.taught`,
`faces.forgot` and `faces.check_ended`. If someone is often missed, lower `MATCH_THRESHOLD`;
if someone is taken for someone else, raise `MATCH_MARGIN` (both in `faces.py`).

## Satellites (Voice PE)

One puck is live since 2026-12-11 (`nabu`, the living room). The plan, the sources, the
firmware and network steps are in `docs/ember-satellite.md` in the repo root. Read that first.

A Home Assistant Voice Preview Edition puck can talk to the bridge directly, with no Home
Assistant. The bridge connects out to each puck over the ESPHome native API (port 6053),
receives the microphone after the wake word, and answers with the same speech model, Claude
and voice as a screen's turn. The puck fetches the spoken answer over HTTP from a small
server inside the bridge.

With no `satellites` in the config the bridge is exactly what it was: nothing listens, and
`aioesphomeapi` is not even imported.

Config keys (none of them are in `config.example.json`):

| Key | Default | What it is |
| --- | --- | --- |
| `satellites` | `[]` | A list of pucks. Each is an object: `name` (for the logs and commands), `host` (the puck's IP address), and optionally `port` (6053), `encryption_key` (written by `adopt`, never by hand), `room` (words Claude can use, such as "kitchen speaker"), `speaker` (a household member's first name, when the puck is one person's) `wake_word` (the id of a wake word built into the firmware, such as `hey_jarvis`, or `penelope` on the build in `firmware/`) and `speak_on` (`wall`: that Hearth screen shows the puck's turns and says the answers through its own speaker; the puck answers itself when no wall is open; docs/ember-satellite.md 9.1), and `hearing` (`server`: the puck streams its microphone and the bridge listens for the name, see below). |
| `follow_up_seconds` | `6` | For a puck with `hearing: server`: how long she keeps listening after an answer, so the next thing needs no name. `0`: only after she asked a question. |
| `ear_threshold`, `ear_looks` | from the model file (3.0, 2) | The name detector's bar, and how many looks in a row must agree. Raise either for fewer false wakes; `ear_looks: 1` hears more in a loud room. |
| `ear_both_channels` | `false` | `true`: the puck's second microphone channel (no noise suppression) may set her off as well, as it could until 2026-12-15. A third or more of the false wakes of the first two days came from it alone, and none of the 63 real wakes on record needed it. |
| `ear_model`, `ear_threads` | `wake-word/penelope-ear.npz`, `2` | The detector's weights and CPU threads. |
| `satellite_audio_url` | none | The address a puck fetches speech from, as the puck sees it: `http://<this PC's LAN address>:8455`. Without it a puck hears nothing. |
| `satellite_audio_bind` | `127.0.0.1` | Where the bridge listens for those fetches inside WSL. Windows forwards the LAN port to it. |
| `satellite_audio_port` | `8455` | The port for both. |
| `satellite_audio_format` | `flac` | `flac` (48 kHz mono, what the stock firmware decodes) or `wav` (only for firmware built with a WAV decoder). |

Commands:

```bash
cd /mnt/d/Dev/hearth/ember-bridge
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge adopt kitchen   # give a new puck its encryption key
~/.local/share/hearth-ember/venv/bin/python -m ember_bridge check           # ends with one line per puck
```

`adopt` makes a random key, saves it in the config, hands it to the puck and connects once
more with it. It prints no key. A puck keeps its key until it is factory reset.

### Hearing on the server

With `"hearing": "server"` on a puck (and the firmware in `firmware/`), the puck's own wake
word is switched off and the puck streams its microphone to the bridge all the time. The
bridge listens for "Penelope" itself (`ember_bridge/ear.py`: Whisper base.en's encoder plus
a small network, `wake-word/penelope-ear.npz`), starts the recording a moment BEFORE the
name so nothing is clipped, waits out a pause in the middle of a sentence (an end-of-turn
model, `pipecat-ai/smart-turn-v3`, fetched from Hugging Face on first use), and keeps
listening a few seconds after each answer. `docs/ember-satellite.md` 9.2 has the whole
design; `wake-word/README.md` has the detector's recipe and numbers.

It costs one or two CPU threads while there is sound in the room and nothing while it is
silent. The room's sound goes to this machine only and about six seconds of it is held in
memory. What the room says when nobody has said her name is never written down. With
`usage_dir` set, each recording that her name (or the button, or the listening after an
answer) started IS kept on this machine for `usage_days` days: see The record of use. If the
detector can't load, or the puck runs firmware without the `ember_*` actions, the puck keeps
its own wake word.

In the log, `satellite.connected` and `satellite.offline` say how each puck is,
`satellite.wake_words` what it listens for, `satellite.run_end` how each question went, and
`satellite.audio_not_fetched` means the puck could not reach `satellite_audio_url` (the
Windows port forward or firewall rule is missing). A puck that is off is retried for ever,
2 seconds apart at first and up to a minute, and never stops the bridge.

## The request box

"Penelope, the shopping list shows milk twice." With `requests_dir` set in the config,
Penelope has one more tool, `send_request`, which writes what was said into that folder. A
job on this machine then works on it, ships it and emails the parents.
`request-box/README.md` has all of it. Unset (the default), she has no such tool.

## Troubleshooting

| What you see | What it means |
| --- | --- |
| `config.no_token`, and the service stays stopped | Run the `token` command, set the digest on Railway, start the service. |
| `hub.refused status=401` | Hearth doesn't know this token: the digest on Railway doesn't match the config. |
| `hub.refused status=404` | Ember is switched off in Hearth (`HEARTH_EMBER_BRIDGE_SHA256` is unset). |
| `hub.down`, later `hub.back` | Hearth couldn't be reached. The bridge retries, waiting 1 second and doubling up to 30. |
| Answers arrive as text only | `voice.unreachable` or `voice.gave_up` in the log: the voice worker is down, loading, or the token file can't be read. `python -m ember_bridge check` says which. |
| The microphone is missing on every screen | The bridge isn't running or can't reach Hearth: screens show it only while the bridge has asked for a turn in the last 90 seconds. |
| `claude.start_failed`, or every answer is "Sorry, I can't think right now" | Run `~/.local/bin/claude` once in a terminal: it may need signing in again, or the subscription's limit is used up. |
| Ember answers when nobody asked, or misses her name | The names accepted are in `ember_bridge/wake.py` (`WAKE_WORD` and `WAKE_MISHEARINGS`). |

## Files

| File | What it holds |
| --- | --- |
| `ember_bridge/service.py` | The loop: ask for turns, back off when Hearth is down, run up to three turns at once. |
| `ember_bridge/turn.py` | One turn from start to finish. |
| `ember_bridge/hub.py`, `events.py` | Calls to Hearth; batching events and noticing a stop. |
| `ember_bridge/stt.py`, `wake.py` | Speech to text; the wake word. |
| `ember_bridge/brain.py`, `prompt.py` | Running `claude`; what it is told. |
| `ember_bridge/mcp_server.py`, `tools.py`, `govee.py` | The tools Claude is offered. |
| `ember_bridge/tts.py`, `sentences.py` | The voice; cutting a reply into sentences. |
| `ember_bridge/config.py`, `log.py`, `__main__.py` | Settings, logging, the command line. |
| `ember_bridge/voices.py` | Who is speaking: learning voices, forgetting them, naming the speaker of a turn. |
| `ember_bridge/satellite.py`, `satellite_audio.py`, `satellite_setup.py` | Voice PE pucks: the connection and one run; hearing the end of a command and serving the reply's audio; `adopt` and the pucks' lines in `check`. |
| `hearth-ember.service` | The systemd user unit. |
| `tests/` | The fakes and the tests. |
