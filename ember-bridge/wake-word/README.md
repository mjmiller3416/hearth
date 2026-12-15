# Penelope wake word

An on-device wake word model, "Penelope" (one word, no "hey"), for ESPHome's
[`micro_wake_word`](https://esphome.io/components/micro_wake_word/) component
(the [microWakeWord](https://github.com/OHF-Voice/micro-wake-word) framework),
made for a Home Assistant Voice Preview Edition puck. Trained on 2026-12-09
from synthetic speech only, when the assistant's name changed from Ember to
Penelope. It has never been on a device. The first model, "Hey Ember"
(2026-12-08), is kept beside it, with its own numbers under
[The first model: Hey Ember](#the-first-model-hey-ember-2026-12-08).

| File | What it is |
| --- | --- |
| `penelope.tflite` | The quantized streaming model (int8 in, uint8 out), 62,280 bytes. |
| `penelope.json` | ESPHome model manifest, schema version 2. Id `penelope`. |
| `hey_ember.tflite`, `hey_ember.json` | The first model, kept for history. Not the one to build with. |
| `train/` | The scripts and configuration that produced both, numbered in the order they ran. No data, no checkpoints. |
| `penelope-ear.npz` | A second, bigger listener for the same word that runs on the home server, not on the puck (2026-12-12). Its own section below. |
| `train-ear/` | The scripts that produced and measured it. |

## In short

- The manifest's setting: `sliding_window_size` 5, `probability_cutoff` 0.97
  (the same as Hey Ember and the stock Hey Jarvis). The puck's firmware
  overrides it to 0.93 since 2026-12-11: it missed too often over music
  (`../firmware/penelope-voice.yaml`).
- **Waking** (synthetic voices only). 81 % of 2,200 noisy test clips from the
  generator it was trained on. On voices it never heard: 92 % in quiet and
  76 % in noise for 16 Piper voices, 98 % and 87 % for 28 Kokoro voices. Three
  voices, all British, wake it only about half the time in quiet.
- **False wakes.** 6 in 20.4 hours of recorded speech in which nobody says the
  word: 1 in 5.3 hours of dinner-party recordings (DiPCo), 0.21 an hour on a
  second dinner-party set (CHiME-6), 0.56 an hour on audiobook reading
  (LibriSpeech). None of the three on LibriSpeech is near a word that sounds
  like the name.
- **Sound-alikes.** 18 near-misses (penny, hey penny, antelope, envelope,
  cantaloupe, telescope, calliope, develop, elope, penalty, pinocchio, nelly,
  hello, and the household's names) woke it on 0.1 to 0.6 % of clips. The
  worst were "develop" (8 of 424 clips over the four held-out conditions) and
  "calliope" (5 of 424). "Penny", "antelope", "envelope" and the family's
  first names never did.
- **Against Hey Ember** at the same setting and the same number of false
  wakes: fewer misses everywhere (test split 19 % against 23 %; Piper voices
  92 / 76 % against 81 / 61 %; Kokoro 98 / 87 % against 89 / 69 %), and
  nothing like "Hey Amber", which woke that model one time in three. A
  four-syllable name with no common word inside it is an easier target than
  "ember" (see [Would a bare "Ember" work?](#would-a-bare-ember-work)).

## The listener on the home server (`penelope-ear.npz`, 2026-12-12)

The model above runs on the puck's own chip, and in the living room it was not good enough:
measured on the family's real recordings of the name, it heard 98 % of them in quiet but
only 64 to 88 % under ordinary household noise, 50 to 92 % over music, and 18 to 58 % while
someone else was talking. So since 2026-12-12 a puck can stream its microphone to the home
server instead (`"hearing": "server"`, `docs/ember-satellite.md` 9.2), where a much larger
model listens. This file is that model's trained part.

**What it is.** Whisper base.en's encoder (already on the server for speech to text) reads
the last 2 seconds of sound and gives 100 feature vectors, averaged in pairs to 50. A small
network (one dense layer, three dilated 1-D convolutions, a max over time, two dense layers;
about 270,000 weights, stored as half-precision arrays, 0.5 MB) turns those into one score.
The bridge runs it with numpy (`ember_bridge/ear.py`, `name_logit`); there is no TensorFlow
at run time. A look takes about 5 ms of one core, and it looks four times a second while
there is sound. The file's `meta` entry holds the settings it was measured at: score at or
above 3.0, in two looks in a row.

**How it was trained** (`train-ear/`, working folder `~/hearth-wake-training/ear`, about
7 GB):

1. `mk_train.py` builds 2-second windows as a puck might hear them: a name, a sound-alike
   word, part of the name, or none, placed in a simulated room under household sounds,
   music or other people talking. 38,500 for training and 4,300 for validation, from the
   synthetic "Penelope" clips and sound-alike words made for the puck's model
   (`~/hearth-wake-training/samples`), LibriSpeech, AudioSet household clips, FMA music and
   MIT room responses; validation uses voices and noises the training never sees. A third
   set of 1,800 comes from the family's own recordings (Settings → Voices), which count
   double.
2. `feats.py` runs Whisper's encoder over every window once and saves the features.
3. `train.py data base.en ear_a.npz` trains a first network (Keras, on the CPU, a few
   minutes).
4. `mine_dump.py` then `mine.py ear_a.npz -2.0 house music speech` run that first network
   over 17 hours of training-side audio with no name in it and keep every window it scored
   too high (about 1,500).
5. `train.py data base.en ear_c.npz fam 4` trains again with those added four times over,
   and the family's recordings. `save_ear.py ear_c.npz penelope-ear.npz 3.0 2 "<note>"`
   writes this file.

**How it measures.** The test set (`gen_testset.py`) is the family's 50 real recordings of
the name, each alone and under held-out household sounds, music and other speech at four
loudness ratios, with room echo, plus 1,180 trials in which nobody says it. Everything is
scored as a live stream, a look every quarter second (`eval_ear.py`, `eval_series.py`;
`eval_mww.py` scores the puck's model on the same files).

Share of names heard. "15 dB" is noise well under the voice, "0 dB" is noise as loud as it.

| | quiet | household 15 / 10 / 5 / 0 dB | music 15 / 10 / 5 / 0 dB | other speech 15 / 10 / 5 / 0 dB |
| --- | --- | --- | --- | --- |
| The puck's own model (cutoff 0.93) | 98 % | 88 / 68 / 64 / 26 | 92 / 76 / 50 / 26 | 58 / 18 / 18 / 0 |
| Server, first network, never heard the family, one look | 98 % | 98 / 96 / 92 / 82 | 98 / 98 / 92 / 80 | 94 / 82 / 74 / 32 |
| Server, as shipped (two looks in a row) | 98 % | 98 / 94 / 88 / 72 | 98 / 98 / 92 / 70 | 96 / 80 / 70 / 30 |
| Server, as shipped but one look (`ear_looks: 1`) | 98 % | 98 / 96 / 94 / 82 | 98 / 98 / 94 / 80 | 96 / 82 / 82 / 48 |

False wakes on long audio with no name in it (none of it used in training):

| | 57 min of speech | 60 min of household sounds | 12 min of music | 13 min of sound-alike words, back to back |
| --- | --- | --- | --- | --- |
| Server, first network, one look | 0 | 14 | 0 | 2 |
| Server, as shipped (two looks in a row) | 0 | 0 | 0 | 0 |
| Server, as shipped but one look | 0 | 2 | 0 | 2 |

And none of the 1,180 no-name trials fired with the shipped settings.

**Read these with care.**

- The shipped network was trained on the same 50 family recordings the "names heard" test
  uses (under different noise), so its rows in the first table are not an independent
  test. The independent row is the first network's, which had never heard anyone in the
  family, and it is about the same. The false-wake counts are independent for every row.
- All of it is recordings mixed by program. None of it is the puck's microphones in the
  real living room, and the second microphone channel (which the bridge also looked at
  until 2026-12-15, taking the better score of the two) has not been measured at all.
  The real room turned out very differently: the next section.
- Two looks in a row costs about a quarter second and some of the loudest cases (the 5 and
  0 dB columns). It was chosen because a false wake makes her light up, chime and perhaps
  answer people who were not talking to her. `ear_looks: 1` in the bridge's settings is
  the other choice; `ear_threshold` moves the bar (the scores of real names sit between
  about 3.6 and 4.2, so anything above 3.5 starts to cost).
- A second round of mining found almost nothing new (40 windows in 17 hours), so the
  household false wakes that remain with one look are sounds unlike anything in the
  training audio. More and different household recordings would be the way to go further.
  A model retrained with that round (`ear_d.npz` in the training folder) was no better:
  one household false wake an hour with two looks, against none, so the shipped one stayed.
- The first evening on the real puck (2026-12-12) is written up at the end of section 9.2
  of `docs/ember-satellite.md`: people in the room and a played clip both woke her (scores
  3.5 to 4.8), and nothing that could be told from a person saying the name did.

**To retrain** (for a new name, or with more of the family's recordings): the steps above,
run from `~/hearth-wake-training/ear`. `mk_train.py`, `train.py`, the two `*_dump.py`
scripts, `gen_testset.py` and `eval_mww.py` want `~/hearth-wake-training/venv-mww`
(soundfile, TensorFlow); `feats.py`, `mine.py`, `fa_ear.py` and the two `eval_*.py` scripts
want the bridge's venv (faster-whisper). The test set
and the family features in that folder are made from the recordings in
`~/.local/share/hearth-ember/voices` and, like them, never leave this machine.

### Retrained on the real room (2026-12-15)

**What the first two days showed.** The record of real use (`ember_bridge/usage.py`) for
2026-12-13 and 2026-12-14 holds 259 runs the detector started: 63 where the name is in the
words, 191 where it isn't (a TV, the family talking to each other, a clatter), 5 that can't
be told. About a hundred false wakes a day, three for every real one, and their scores
(3.0 to 5.08) cover the real ones' (3.34 to 4.85): no bar separates them. The network's
score tops out near 4.6 (label smoothing), so to it these sounds simply were her name.
None of the made-by-program tests above saw it coming: they count zero.

**Two changes.**

1. **Only the processed microphone channel decides** (`ear_both_channels`, off). The record
   keeps that channel. Replayed on it, the network of 2026-12-12 fires for 63 of the 63
   real names and for only 97 of the 191 false wakes, and 58 of those never reach the bar
   in any look around the trigger (31 never get above 0): only the raw channel (no noise
   suppression), whose better score counted, can have set those off. So the raw channel
   was behind a third to a half of the false wakes and was needed for none of the real
   ones on record.
2. **The network was trained again with the room in it.** Same network, same data as
   before, plus three sets cut from the record: the windows around each false wake
   (1,219, repeated 12 times), the rest of those clips (1,701, 3 times: the room as the
   puck's microphone hears it), and the windows around each real "Penelope" (315, 10
   times). The recipe is below.

**How it measures.** The honest test is a network trained with one day's clips and replayed
on the other day's, read as the stream is (looks a quarter second apart, two in a row at or
over 3.0; processed channel):

| | real names heard | false wakes repeated |
| --- | --- | --- |
| The network of 2026-12-12, live (both channels) | all (they are how the clips came to be) | all 191 |
| The network of 2026-12-12, replayed on the processed channel | 63 / 63 | 97 / 191 |
| Trained with the 13th, replayed on the 14th | 21 / 21 | 11 / 108 |
| Trained with the 14th, replayed on the 13th | 41 / 42 | 11 / 83 |

So on a day it has never heard, about one false wake in eight is left, and the names stay
but for one. The shipped
file is trained with both days, so it has no day left to be tested on: replayed on its own
training clips it hears 63 of 63 and repeats none, which says only that it learned them.

The older tests, for the shipped file against the network of 2026-12-12 (two looks in a
row at 3.0, as live). Share of the family's 50 recorded names heard:

| | quiet | household 15 / 10 / 5 / 0 dB | music 15 / 10 / 5 / 0 dB | other speech 15 / 10 / 5 / 0 dB |
| --- | --- | --- | --- | --- |
| 2026-12-12 | 98 % | 98 / 94 / 88 / 72 | 98 / 98 / 92 / 70 | 96 / 80 / 70 / 30 |
| 2026-12-15 | 98 % | 94 / 94 / 86 / 68 | 98 / 96 / 94 / 68 | 96 / 78 / 64 / 36 |

False wakes on the long no-name audio: none in 57 minutes of speech, 60 of household
sounds and 12 of music, as before; one in the 13 minutes of sound-alike words said back to
back, against none. None of the 1,180 no-name trials fired. So it gives up two to six
points of the names said under noise, and what it buys is in the table above this one.
Three more networks trained the same way with other seeds measured within a few points of
it on the names and fired 0 to 3 times on the two hours of no-name audio (`ear_e`, `ear_g`,
`ear_h` in the training folder); this one (`ear_f`) fired least. A mining round with the
new network (`mine.py`, 17 hours) found 30 windows over -1 and one over the bar.

**Read these with care.**

- Two days, one room, one family, mid-December (a TV with Christmas films, school at the
  table). Sounds it has not met will still set it off; the held-out rows say about how
  often. Every further day in the record is more to train on: run the recipe again.
- The replay can't show what the raw channel would do with the new network: that channel
  is not recorded. It is why the channel was switched off rather than measured.
- A run's recording opens 1.6 s before the name was heard, so the two looks that fired are
  0.4 s short at the front. `room_feats.py` borrows that much from the end of the same clip.
  The old network firing for 63 of 63 real names on such windows says the patch is fair.
- The labels come from speech to text. A real "Penelope" it could not write would be
  trained on as "not her name". Clips where that is likely (she answered anyway, or a real
  name followed within 30 s) are left out, and `room_clips.py --show` prints every label
  with its words to read through before training.

**To retrain with more days** (from `~/hearth-wake-training/ear`, scripts copied from
`train-ear/`; about 20 minutes):

1. `room_clips.py ~/.local/share/hearth-ember/usage room` (bridge venv, graphics card)
   transcribes every clip the detector started and labels it; read `--show room`.
2. `room_feats.py room` (bridge venv) cuts the windows and runs Whisper's encoder.
3. `train_room.py data base.en ear_x.npz room <days|all> 12 3 10` (venv-mww). First with
   the older days only, then `room_replay.py room ear_x.npz` (bridge venv) to see what it
   does on the newest day; then with `all` for the file to ship.
4. `fa_ear.py`, `eval_ear.py ... twice` as before; `mine.py` and one more `train_room.py`
   when the long no-name audio fires more than the last network did.
5. `save_ear.py ear_x.npz penelope-ear.npz 3.0 2 "<note>"`, the bridge's tests, ship, and
   restart the bridge.

The room set (`room/clips.json`, `room/windows.npz`) is made of the family's recordings and
stays in the training folder, like the record itself.

### When the recording ends, with talk in the room

`train-ear/endpoint_noise.py`: twelve commands ("Penelope, add milk to the shopping list.",
made with the voice worker, twelve voices) over continuous speech, the real detector
starting the run, then the bridge's own end-of-speech rule. "Late" is how long after the
person's last sound the recording ended. 2026-12-12:

| The talk in the room is | Name heard | Ends, median | Ends, worst |
|---|---|---|---|
| 20 dB under the person | 12 of 12 | 0.5 s late | 1.6 s |
| 15 dB under | 12 of 12 | 0.5 s | 1.6 s |
| 10 dB under | 12 of 12 | 1.1 s | 6.4 s |
| 5 dB under | 12 of 12 | 1.1 s | 3.7 s |
| as loud as the person | 11 of 12 | 2.5 s | 10.1 s |

One request in two sentences ("I have a problem to report. The clock on the wall is an
hour behind.") ended at the pause after its first sentence when the room was quiet enough
to hear the pause: she then asks what the problem is. Tried and not kept: a floor raised
from the room's level before the name (median 0.2 to 0.6 s better at 10 and 5 dB, but
early ends and worse worst cases), and asking the end-of-turn model every quarter second
without waiting for a pause (no better; early ends at 5 and 0 dB).

## What is not verified

Read this before trusting the numbers.

- **No real voices.** Every wake-phrase clip the model was trained and tested
  on was made by a speech synthesizer. Nobody has said "Penelope" to it.
- **No children's voices.** The synthesizers' voices are adult readers. A
  child's higher, less steady voice is outside everything it has heard.
- **Not run on the device.** The model was run on a PC through TensorFlow Lite
  and TensorFlow Lite Micro. It has not been compiled into a firmware, loaded
  on an ESP32-S3, or heard through the Voice PE's microphones and its XMOS
  audio processing. The tensor arena size in the manifest is an estimate (see
  [Checks on the model file](#checks-on-the-model-file)).
- **The YAML below has not been compiled with this model.** It follows
  ESPHome's documentation and source.
- **Wake word verification.** The Voice PE firmware's `dev` branch (read on
  2026-12-08) sets `wake_word_audio`: when the voice assistant on the other
  end asks for it, the puck sends the audio around each detection to be
  checked, switches its VAD model off and lowers the cutoffs of the three
  stock wake words. That is a Home Assistant feature. Whether the Ember
  bridge ever asks for it, and what a checker does with a phrase it was not
  built for, was not looked into here. If nothing asks, none of it applies.
- **About 20 hours of ambient audio**, all of it adults talking or reading.
  Nothing here measures a television, music with singing, children playing,
  or a week in this house.
- **The numbers are a little kinder than a blind test.** The cutoff was chosen
  looking at the same sets the numbers come from; CHiME-6 is also the data
  the checkpoints were chosen on; and the LibriSpeech test set is what showed
  the first model's stage-1 weakness, so the second stage was designed after
  seeing it (its readers and books were never trained on).
- **British voices do worse.** Two of 16 Piper voices (both British) and one
  of 28 Kokoro voices (British) wake it only about half the time in a quiet
  room (see [Waking](#waking-somebody-says-penelope)). Every training voice
  comes from an American audiobook corpus, so the model leans on how those
  readers say the word. A real person can land on either side.
- **A single word.** "Penelope" has no "hey" in front of it, so the model
  fires on the name wherever it is said ("ask Penelope", "Penelope's right").
  That is by design (the bridge listens for the name, not a phrase), but
  expect a wake each time someone talks about her within earshot.

Expect to adjust `probability_cutoff` after a few days of real use, and expect
that a second model trained with recordings of the family will be better.

## Use it on a Voice PE

A model is compiled into the firmware; it cannot be added to a running puck.
`micro_wake_word` takes the manifest as a local file or as a URL, and reads
`penelope.tflite` from beside it
([docs](https://esphome.io/components/micro_wake_word/); in
`esphome/components/micro_wake_word/__init__.py` a local model's file is
`manifest folder / model` and a URL model's is `urljoin(manifest URL, model)`).

The whole firmware overlay for a puck (name, Wi-Fi, API key, pinning the
package) is in [`docs/ember-satellite.md`](../../docs/ember-satellite.md),
section 6.4. The wake word part of it:

```yaml
packages:
  voice_pe: github://esphome/home-assistant-voice-pe/home-assistant-voice.yaml

micro_wake_word:
  models:
    # Local file: a path relative to this YAML. Copy penelope.json and
    # penelope.tflite into a "wake-word" folder beside it.
    - model: wake-word/penelope.json
      id: penelope
    # Or a URL that serves both files from the same folder. The machine that
    # compiles must be able to read it without signing in, so a private
    # repository's address will not do.
    # - model: https://example.invalid/wake-word/penelope.json
    #   id: penelope
```

How that combines with the package
([packages docs](https://esphome.io/components/packages/): "Lists of components
are merged by component ID (if specified). Other lists are merged by
concatenation"): the firmware's own list (Okay Nabu, Hey Jarvis, Hey Mycroft
and the internal "stop" model, in
[home-assistant-voice.yaml](https://github.com/esphome/home-assistant-voice-pe/blob/dev/home-assistant-voice.yaml))
keeps its entries and Penelope is added to the end. Keep the id `penelope`:
it is the name the wake word is chosen by.

Then:

- **Choosing it.** "Only the first model is enabled by default on the first
  boot" (docs), and that is Okay Nabu. The voice assistant on the other end
  picks the active wake word and the puck keeps the choice in flash. Here that
  is the bridge: set the satellite's `wake_word` to `penelope` in the bridge
  config (`docs/ember-satellite.md`, section 3.4). With Home Assistant it is a
  setting on the device's page.
- **Sensitivity.** The firmware's "Wake word sensitivity" setting does not
  reach this model. Its script (`apply_wake_word_sensitivity`) sets cutoffs
  for `okay_nabu`, `hey_jarvis` and `hey_mycroft` by id. Penelope uses the
  manifest's cutoff unless the YAML overrides it, and a change means a new
  build:

  ```yaml
      - model: wake-word/penelope.json
        id: penelope
        probability_cutoff: 90%   # lower = easier to wake, more false wakes (see the table)
        sliding_window_size: 5
  ```
- **VAD.** The firmware turns on `vad:`, a second small model that has to hear
  speech before any wake word counts. The numbers below do not include it. It
  can only take wakes away, and only on sound that is not speech; the ambient
  sets here are all speech, so expect little change to those numbers.
- **Size.** 62 KB more firmware, and a tensor arena of about 26 to 31 KB of
  RAM while the model is enabled. Not measured on the device.

The manifest:

```json
{
  "type": "micro",
  "wake_word": "Penelope",
  "author": "Hearth",
  "model": "penelope.tflite",
  "trained_languages": [
    "en"
  ],
  "version": 2,
  "micro": {
    "probability_cutoff": 0.97,
    "feature_step_size": 10,
    "sliding_window_size": 5,
    "tensor_arena_size": 30600,
    "minimum_esphome_version": "2024.7.0"
  }
}
```

`author` is "Hearth". ESPHome stores the cutoff as `int(0.97 * 255)` = 247,
the same number the firmware uses for Hey Jarvis. `tensor_arena_size` is where
the firmware starts: current ESPHome tries that size, then 1.5 and 2 times it,
and shrinks to what the model uses (`streaming_model.cpp`,
`probe_arena_size_`).

## How Penelope was trained

The Hey Ember recipe ([below](#how-hey-ember-was-trained)) run again with
`WAKE_ID=penelope`: same code and versions, same model, same augmentation,
same negative sets, same two stages and the same checkpoint scoring. Only the
word-specific parts changed.

**Wake-word clips.** 22,000 from the Piper LibriTTS-R generator, five
spellings of the word, 4,400 clips each: "penelope", "penelope!",
"penelope?", "penelope.", "penelope,". The phonemes are the same; the
punctuation changes the generator's prosody. Split 17,600 / 2,200 / 2,200.

**Near-miss clips.** 21,000: 500 each of the 18 primary phrases (penny, hey
penny, antelope, envelope, cantaloupe, telescope, calliope, develop, elope,
penalty, pinocchio, nelly, hello, lincoln, ollie, maryann, mitchell, miller)
and 200 each of 60 more (pen, penne, panel, penguin, peninsula, envelopes,
developer, jalopy, isotope, horoscope, ellie, melody, hello there, hey mom,
hey dad, "dinner's ready", "time for bed", hey alexa, okay nabu and others;
`train/phrases-penelope.json`). Neither list has the name or a spelling of
it. Each training wake clip was augmented six ways, each near-miss four.

**Which checkpoint.** Stage 1's best was its last step, 10,000. In stage 2,
`06c_pick_checkpoint.py` picked step 9,000 (score 0.80; Hey Ember's winner
scored 0.73). The next best were 13,000 (0.76), 19,000 (0.76) and 5,000
(0.75). The framework's own pick is kept as
`best_weights.framework.weights.h5` in the working folder.

**Resources.** About three hours on 2026-12-09, CPU only: clips 20 minutes,
features 3, stage 1 one hour, stage 2 1.5 hours, scoring and evaluation 10
minutes. The checkpoint scoring failed the first time: the conversions it
runs three at a time shared one filled-in config file and overwrote each
other's. `06_train.sh` now gives each run its own copy, and the scoring was
run again from scratch.

## Evaluation of Penelope

The same harness and sets as for Hey Ember ([the sets](#evaluation-of-hey-ember)),
with Penelope's own clips: 2,200 wake and 2,100 near-miss test clips, 640
wake and 2,304 near-miss clips from 16 unseen Piper voices, 420 and 1,512 from
28 Kokoro voices.

### The setting chosen: `sliding_window_size` 5, `probability_cutoff` 0.97

Chosen the way Hey Ember's was. Window 5 is what every stock model uses. With
it, 0.97 is the lowest cutoff in the grid at which no ambient set is above
about one false wake in two hours: 1 on DiPCo, 2 in 9.7 hours on CHiME-6, 3 in
5.4 hours of read speech. One step lower (0.95) wakes on 3 points more of the
test clips for 7 false wakes instead of 6, but read speech goes to 0.74 an
hour. One step higher (0.98) loses 2 points for 4 false wakes instead of 6.
Window 3 at 0.98 measured slightly better than window 5 at 0.97 (15.9 %
missed, 5 false wakes, about the same on the held-out voices). That
difference is a handful of events, so the stock window stayed.

Window 5, false wakes as count (per hour):

| Cutoff | Test clips that woke it | Missed | Near-miss test clips that woke it | DiPCo | CHiME-6 | LibriSpeech | All three | Unseen Piper voices, quiet / noisy | Kokoro voices, quiet / noisy |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.8 | 2,000 of 2,200 | 9.1 % | 24 (1.1 %) | 6 (1.13/h) | 14 (1.45/h) | 7 (1.30/h) | 27 (1.32/h) | 96.7 % / 85.9 % | 98.8 % / 93.3 % |
| 0.85 | 1,965 of 2,200 | 10.7 % | 17 (0.8 %) | 4 (0.75/h) | 9 (0.93/h) | 6 (1.11/h) | 19 (0.93/h) | 95.5 % / 84.5 % | 98.8 % / 92.4 % |
| 0.9 | 1,915 of 2,200 | 13.0 % | 11 (0.5 %) | 3 (0.56/h) | 6 (0.62/h) | 5 (0.93/h) | 14 (0.69/h) | 94.8 % / 82.7 % | 98.8 % / 91.2 % |
| 0.93 | 1,873 of 2,200 | 14.9 % | 7 (0.3 %) | 1 (0.19/h) | 3 (0.31/h) | 5 (0.93/h) | 9 (0.44/h) | 94.4 % / 80.6 % | 98.8 % / 90.0 % |
| 0.95 | 1,840 of 2,200 | 16.4 % | 7 (0.3 %) | 1 (0.19/h) | 2 (0.21/h) | 4 (0.74/h) | 7 (0.34/h) | 93.6 % / 78.4 % | 98.8 % / 88.6 % |
| **0.97** | 1,778 of 2,200 | 19.2 % | 5 (0.2 %) | 1 (0.19/h) | 2 (0.21/h) | 3 (0.56/h) | 6 (0.29/h) | 91.7 % / 75.8 % | 98.1 % / 86.7 % |
| 0.98 | 1,737 of 2,200 | 21.0 % | 5 (0.2 %) | 1 (0.19/h) | 1 (0.10/h) | 2 (0.37/h) | 4 (0.20/h) | 91.4 % / 74.5 % | 98.1 % / 85.2 % |
| 0.99 | 1,648 of 2,200 | 25.1 % | 3 (0.1 %) | 0 (0.00/h) | 1 (0.10/h) | 0 (0.00/h) | 1 (0.05/h) | 89.7 % / 70.5 % | 96.0 % / 82.4 % |

Windows 7 and 10 lose wakes much faster than they lose false wakes, as with
Hey Ember.

### False wakes (nobody says the word)

At the chosen setting: DiPCo 1 in 5.33 h, CHiME-6 2 in 9.67 h, LibriSpeech
test-clean 3 in 5.40 h, so 6 in 20.4 hours (0.29 an hour). Hey Ember: 0, 3, 3.
Stock Hey Jarvis in the same harness: 1, 1, 1.

What was being said at the three LibriSpeech false wakes
(`train/07b_false_accept_words.py`): "...be and it would be wise when you
do...", "...then I will get me a farm and...", "...their plunder and he lay at
Innerlochy...". None is within four words of a sound-alike.

### Waking (somebody says "Penelope")

Window 5, cutoff 0.97.

| Clips | Condition | Woke it | Missed |
| --- | --- | --- | --- |
| Test split, training generator's speakers | noisy | 1,778 of 2,200 | 19.2 % |
| 16 unseen Piper voices | quiet | 587 of 640 | 8.3 % |
| 16 unseen Piper voices | noisy | 485 of 640 | 24.2 % |
| 28 Kokoro voices | quiet | 412 of 420 | 1.9 % |
| 28 Kokoro voices | noisy | 364 of 420 | 13.3 % |

By voice, in quiet:

- Piper, clips of 40 that woke it: 40: amy, bryce, hfc_female, hfc_male,
  jenny_dioco, joe, john, kusal, lessac, ljspeech; 39: cori, ryan; 35: norman;
  33: kristin; 21: alba; 20: northern_english_male.
- Kokoro, clips of 15: all 15 for 26 of the 28 voices; 14: bf_emma; 8:
  bf_alice.

The three voices under 60 % are all British (alba and northern_english_male
in Piper, bf_alice in Kokoro); the generator's 800 speakers are American
audiobook readers. Hey Ember's weak voices were mostly American men, and
those (ryan, norman, am_onyx, am_liam, am_santa) wake Penelope nearly every
time.

### Near-misses

Clips that woke it, window 5, cutoff 0.97. The first two columns are 128 clips
a phrase, the last two 84.

| Phrase | Piper voices, quiet | Piper voices, noisy | Kokoro voices, quiet | Kokoro voices, noisy |
| --- | --- | --- | --- | --- |
| penny | 0 | 0 | 0 | 0 |
| hey penny | 0 | 0 | 0 | 0 |
| antelope | 0 | 0 | 0 | 0 |
| envelope | 0 | 0 | 0 | 0 |
| cantaloupe | 0 | 0 | 0 | 0 |
| telescope | 0 | 0 | 0 | 0 |
| calliope | 3 | 1 | 0 | 1 |
| develop | 2 | 1 | 5 | 0 |
| elope | 0 | 0 | 0 | 0 |
| penalty | 0 | 0 | 1 | 1 |
| pinocchio | 0 | 1 | 0 | 0 |
| nelly | 0 | 0 | 1 | 0 |
| hello | 1 | 1 | 0 | 0 |
| lincoln | 0 | 0 | 0 | 0 |
| ollie | 0 | 0 | 0 | 0 |
| maryann | 0 | 1 | 0 | 0 |
| mitchell | 0 | 0 | 0 | 0 |
| miller | 0 | 1 | 2 | 0 |
| All eighteen | 6 of 2,304 (0.3 %) | 6 of 2,304 (0.3 %) | 9 of 1,512 (0.6 %) | 2 of 1,512 (0.1 %) |

On the test split, which also has the 60 wider phrases, 5 of 2,100 near-miss
clips woke it (0.2 %).

### Sanity check

`train/10_sanity_check.py` on the exported `penelope.json` (window 5, cutoff
0.97) gives the same counts as above: Piper voices 587 / 640 quiet and 485 /
640 noisy, with 6 of 2,304 near-misses each; Kokoro 412 / 420 and 364 / 420,
with 9 and 2 of 1,512 near-misses. The exported file is byte for byte the
evaluated one (SHA-256
`df175089d5049d51d52064b01f673311a06066d110b3bf61955d5303c3f44ba3`).

### Checks on the model file

- Input `[1, 3, 40]` int8, output `[1, 1]` uint8, the same thirteen operators
  as Hey Ember (all registered by ESPHome).
- TensorFlow Lite Micro (PC build) loads and runs it. The smallest arena that
  works there is 25,767 bytes. The manifest says 30,600: that plus the same
  margin as before (the stock `okay_computer` model's).
- TensorFlow Lite Micro against the desktop interpreter, 1,740,033
  inferences: 1.29 % of outputs differ, by at most 21 of 255. At the chosen
  setting, 1,781 against 1,778 test clips woke it, 5 and 5 near-misses, 1 and
  1 false wakes on DiPCo, 3 and 3 on LibriSpeech.

## Retrain

Everything is in `train/`, numbered in the order it runs. The scripts write
only under `$WORK` (default `~/hearth-wake-training`, about 40 GB when done)
and never use the GPU. They need `uv`, `git` and `wget`. `uv` also keeps its
own package cache outside `$WORK` (about 4 GB for these environments).

```bash
cd ember-bridge/wake-word/train
bash run_all.sh                 # every stage for WAKE_ID (default penelope): about 3 hours
# or one stage at a time:
bash run_all.sh setup           # source checkouts and four Python environments
bash run_all.sh download        # public data, about 28 GB kept on disk
bash run_all.sh audio           # background audio to 16 kHz WAV
bash run_all.sh generate        # wake-phrase, near-miss and held-out clips
bash run_all.sh features        # augmentation and spectrograms, clean-speech set
bash run_all.sh train           # stage 1, stage 2, then the checkpoint scoring
bash run_all.sh evaluate        # the tables above
bash run_all.sh check           # TensorFlow Lite Micro: load, arena, operators, runtime comparison
CUTOFF=0.97 WINDOW=5 ARENA=30600 bash run_all.sh export   # writes ../penelope.tflite and ../penelope.json
bash run_all.sh sanity          # the sanity check, on the exported files
```

`LOCKED=1 bash run_all.sh setup` installs the exact package versions of this
run. Training restarts its step count when run again but continues from the
saved weights; delete `$WORK/models` to start clean. Sample generation and
training are not seeded end to end, so a retrain gives a similar model, not
the same bytes, and a different checkpoint may win.

**Which word.** `WAKE_ID` (default `penelope`) picks everything that depends
on the word: the phrase lists `train/phrases-<WAKE_ID>.json` (spellings of the
word, near-misses, the sound-alike substrings `07b` looks for), the model
folders `$WORK/models/<WAKE_ID>` and `<WAKE_ID>_stage2` (the YAML files say
`models/WAKE_ID` and `06_train.sh` fills the id in), and the exported
`<WAKE_ID>.tflite` / `.json`, whose `wake_word` comes from the phrase file.
`train/wakeword.py` holds that for the Python scripts. For a new word: write
its phrase file, move the old word's `samples/`, `features/positive_*`,
`features/hardneg_*` and `models/` aside, and run `generate` onwards. The
reference "hey jarvis" sets and the ambient, LibriSpeech and clean-speech
feature sets are kept and skipped when present. The Hey Ember run's clips,
features and checkpoints are in `$WORK/archive/hey_ember/`
(`WAKE_ID=hey_ember` uses `phrases-hey_ember.json`).

The most useful next steps, in order:

1. Record the family saying "Penelope" at the puck (a few dozen clips each,
   children included), keep some aside as the test set and add the rest to
   the wake-word training clips.
2. Note what falsely wakes it in the house and add those words, or recordings
   of them, to the near-miss set. "Develop" and "calliope" are the ones to
   watch on today's numbers.
3. Only then spend time on settings.

## The first model: Hey Ember (2026-12-08)

The first model, for the name the assistant had until 2026-12-09. Its files
(`hey_ember.tflite`, `hey_ember.json`) stay in this folder for history; build
with Penelope. Everything in this section is about Hey Ember.

### In short

- The manifest's setting: `sliding_window_size` 5, `probability_cutoff` 0.97.
- **Waking** (synthetic voices only). 77 % of 2,200 noisy test clips from the
  generator it was trained on. On voices it never heard: 81 % in quiet and
  61 % in noise for 16 Piper voices, 89 % and 69 % for 28 Kokoro voices. It is
  close to all or nothing by voice: most voices wake it nearly every time and
  a few almost never do.
- **False wakes.** 6 in 20.4 hours of recorded speech in which nobody says the
  phrase: none in 5.3 hours of dinner-party recordings (DiPCo), 0.31 an hour
  on a second dinner-party set (CHiME-6), 0.56 an hour on audiobook reading
  (LibriSpeech).
- **Sound-alikes.** "Hey Amber" wakes it about one time in three and "Hey
  Emma" about one in eight. "Remember", "December", "September", "November",
  "timber" and "hey there" practically never do (3 wakes in 2,544 tries).
- **Yardstick.** The stock Hey Jarvis model, scored the same way on "hey
  jarvis" clips at its shipped setting, wakes on 85 % and 71 % (Piper), 74 %
  and 55 % (Kokoro), with 3 false wakes in the same 20.4 hours. On synthetic
  tests this model is in a stock model's range. How it does with real people
  is not known.

### How Hey Ember was trained

**Recipe.** The upstream microWakeWord training notebook
(`notebooks/basic_training_notebook.ipynb`), turned into scripts, with the
changes listed under [Differences from the notebook](#differences-from-the-notebook).
It is the path the framework's README and ESPHome's docs point to. The
repository ESPHome's docs link, `kahrendt/microWakeWord`, is now a fork of
[OHF-Voice/micro-wake-word](https://github.com/OHF-Voice/micro-wake-word),
which is what was used. A community Docker "trainer" exists
(TaterTotterson/microWakeWord-Trainer); it was not used because it expects the
whole GPU and host networking, which this shared machine cannot give it, and
it is a third-party wrapper around the same code.

| | |
| --- | --- |
| microWakeWord | `OHF-Voice/micro-wake-word` @ `4665173cd35f1cff9a61e06fc427f124766c488e` (2026-07-06) |
| Sample generator | `rhasspy/piper-sample-generator` @ `2971426a55072f7d22fec416ca7800df8bd23207` (3.2.0), model `en_US-libritts_r-medium.pt` |
| Python / TensorFlow | 3.11.13 / 2.22.0 (CPU build), Keras 3.16.0. Every package version: `train/requirements-*.lock.txt` |
| Hardware | CPU only (24 threads). The GPU was never used. |

**Model.** The notebook's MixedNet: first convolution 32 filters, kernel 5,
stride 3; four MixConv blocks of 64 filters with kernels [5], [7, 11], [9, 15],
[23]; no residual connections. It reads 40 spectrogram features every 10 ms and
answers every 30 ms. Same family and size as the stock Voice PE wake words.

**Wake-phrase clips.** 22,000, from the Piper LibriTTS-R generator: for each
clip two of its first 800 speakers are picked at random and blended (five blend
weights), with six speaking rates (length scale 0.75 to 1.4) and a spread of
its noise settings. Five spellings of the phrase, 4,400 clips each: "hey
ember", "hey, ember", "hey ember!", "hey ember?", "hey ember.". Split 80/10/10
by clip: 17,600 train, 2,200 validation, 2,200 test.

**Near-miss clips (label: not the wake word).** 15,100, same generator and
settings. 500 each of the eleven primary phrases: hey amber, hey member,
remember, december, september, november, timber, hey emma, hey everyone, hey
there, and "hey, remember". 200 each of 48 more (do you remember, a member,
number, lumber, chamber, amber, hey emily, hey mom, hey dad, hey, hey alexa,
okay nabu, ...; the full list is `train/phrases-hey_ember.json`). Split 12,078 / 1,510 /
1,512. A bare "ember" is in neither list on purpose.

**Augmentation.** The notebook's settings, applied to each clip in a 3.2 second
window: background noise 75 % of the time at -5 to 10 dB signal-to-noise,
room reverb 50 %, random gain always, and EQ, distortion, pitch shift,
band-stop and colored noise 10 % each. Backgrounds: 4,681 AudioSet clips
(12.9 h) and 210 FMA music clips (1.75 h); reverb: 270 MIT room impulse
responses. Each training wake-phrase clip was augmented six different ways
(105,600 spectrograms) and each near-miss four ways (48,312).

**Other negatives.** The pre-generated spectrogram sets published for
microWakeWord (<https://huggingface.co/datasets/kahrendt/microwakeword>):
`speech` (VOiCES, 487 h), `dinner_party` (CHiME-6 train, 81 h), `no_speech`
(FMA, FSD50K, WHAM!, 331 h), and from `dinner_party_eval` the validation
(CHiME-6 dev/eval, 9.7 h) and test (DiPCo, 5.3 h) recordings. Added here:
50.5 hours of clean read speech from LibriSpeech (dev-other 5.1 h, test-other
5.3 h and the first 40.1 h of train-clean-100; 167 readers), see stage 2.

**Training, in two stages**, batch size 128, class weights 1 (wake) to 20
(not), light SpecAugment (two time masks and two frequency masks of up to 5).

1. *Stage 1: 10,000 steps at learning rate 0.001* (the notebook's schedule).
   Each batch drawn by weight: wake phrase 3, near-misses 4 (at half penalty),
   speech 10, dinner party 10, no speech 5. Best checkpoint: step 10,000.
   Evaluated as it stood, this model woke 3.9 times an hour on clean read
   speech (21 times in 5.4 hours) against 0 and 0.5 an hour on the two
   dinner-party sets (window 5, cutoff 0.95), and not on words that sound like
   the phrase: on ordinary sentences ("I am a very unpleasant pupil", "I have
   not asked him", "where thee and thy family are known"). The stock negative
   sets are room recordings (speech replayed through a loudspeaker, dinner
   parties) and sounds that are not speech, so the only close, clean speech
   the model had heard was the generator's own.
2. *Stage 2: 20,000 more steps* from that checkpoint, at 0.001 (5,000 steps),
   0.0005 (8,000) and 0.00025 (7,000), with the clean read speech added as a
   negative set (weights: wake phrase 4, near-misses 4, speech 10, dinner
   party 10, no speech 5, clean speech 8) and an hour of LibriSpeech
   dev-clean added to the 3 hours of CHiME-6 the framework validates on.
   **`hey_ember.tflite` is stage 2's step 11,000.**

**Which checkpoint.** A checkpoint was saved every 1,000 steps and they differ
a lot: the framework's own score (average viable recall on its validation
audio) went from 0.67 to 0.89 and back from one to the next. So
`train/06c_pick_checkpoint.py` scores all twenty the way the device runs
them, on validation data only (the 9.7 hours of CHiME-6 dev/eval, 5.3 hours of
LibriSpeech dev-clean, 4,400 validation wake-phrase spectrograms): the share of
wake-phrase clips that fire at the lowest cutoff that keeps false wakes under
0.25, 0.5, 1 and 2 an hour, averaged. Step 11,000 won (0.73; next, step 15,000
with 0.71; the last step, 20,000, scored 0.49), and it is also the one the
framework had kept. The later steps at lower learning rates did not improve on
it. Converting the same weights twice gives slightly different files (the
quantizer's calibration clips are drawn at random); the scoring used its own
conversions, and every number under Evaluation is from the exported file.

**Resources.** CPU only: the loader, not the network, takes the time, and the
GPU is shared. Wall time on 2026-12-08 was about 1 hour 50 minutes from the
first command to the exported model, with stages overlapped: environments and
downloads done after 10 minutes, clips generated and features made after 24,
stage 1 from 20:30 to 21:08 (the clean-speech features were built beside it),
stage 2 from 21:08 to 21:50, then scoring the checkpoints, evaluation, checks
and export. Every heavy step ran in a systemd scope capped at 10 GB
(`MemoryHigh` 8 GB). Training sat at that mark (peak 8.6 GB) and, during stage
2's validation rounds, pushed up to 5.7 GB into swap; nothing was killed. Clip
generation peaked at 4.6 GB. The working folder ended at 39.5 GB, 26 GB of it
the pre-generated negative sets.

#### Differences from the notebook

- 22,000 wake-phrase clips (notebook: 1,000) and a near-miss set (notebook: none).
- A second stage with clean speech, and the checkpoint scoring above. The
  notebook stops at 10,000 steps and takes the framework's best.
- Stage 1 was started with a longer schedule (30,000 steps) and stopped by hand
  just before step 11,000, when the clean-speech problem showed; its best
  checkpoint was step 10,000. `train/training_parameters.yaml` has the 10,000
  steps that were used.
- SpecAugment on (notebook: off; these are the framework's defaults).
- In-training validation uses 3 hours of the 9.7-hour CHiME-6 set (plus the
  hour of clean speech in stage 2): the framework holds the whole set in RAM
  and training ran under a 10 GB cap. The numbers below use the full sets.
- Features are stored as 16-bit integers, and each training clip is stored
  once rather than ten times, each shifted by a frame; the loader picks one of
  the same ten windows at random. Both are storage changes only (disk budget).
- `datasets` is held at 3.6.0 and `tensorboard` installed by hand
  (`train/00_setup_env.sh` says why).

### Evaluation of Hey Ember

All of it is offline, with `train/07_evaluate.py`: the exported `.tflite` is run
through microWakeWord's own streaming class (`microwakeword.inference.Model`),
three feature frames per step as on the device, and a wake is counted the way
ESPHome counts it (the sum of the last `sliding_window_size` outputs above
`int(probability_cutoff * 255)` times the window).

| Set | What it is | Size |
| --- | --- | --- |
| Test split | Wake-phrase and near-miss clips from the training generator (same 800 speakers, clips the training never saw), with the training augmentation: noise three times in four, reverb half the time | 2,200 and 1,512 clips |
| Unseen Piper voices | 16 single-speaker Piper voices (12 US, 4 British), none of them the training generator's model | 640 wake-phrase clips (40 a voice), 1,408 near-miss clips (the 11 primary phrases) |
| Kokoro voices | A different speech engine, Kokoro-82M, 28 English voices, three speeds | 420 wake-phrase clips (15 a voice), 924 near-miss clips |
| DiPCo | Dinner-party conversation recorded across a room. Used for nothing but testing | 5.33 h |
| CHiME-6 dev/eval | Dinner-party conversation. Also the validation data: checkpoints were chosen on it | 9.67 h |
| LibriSpeech test-clean | 40 people reading books, close to the microphone | 5.40 h |

The two held-out voice sets are scored twice: "quiet" is the clip alone after
two seconds of near-silence, "noisy" is the training augmentation (background
noise at -5 to 10 dB three times in four, reverb half the time), which is a
hard room. The noise is drawn at random; a different draw moved one count by 4
clips in 640.

#### The setting chosen: `sliding_window_size` 5, `probability_cutoff` 0.97

Window 5 is what every stock model uses. With it, 0.97 is the lowest cutoff in
the grid at which no ambient set is above about one false wake in two hours:
none on DiPCo, 3 in 9.7 hours on CHiME-6, 3 in 5.4 hours of read speech. One
step lower (0.95) wakes on 4 points more of the test clips for 10 false wakes
instead of 6; one step higher (0.98) loses 2 points for 4 instead of 6. With counts
this small the choice between neighbours is within chance, so treat 0.97 as
where to start. It is also the cutoff Hey Jarvis ships with.

Window 5, false wakes as count (per hour):

| Cutoff | Test clips that woke it | Missed | Near-miss test clips that woke it | DiPCo | CHiME-6 | LibriSpeech | All three | Unseen Piper voices, quiet / noisy | Kokoro voices, quiet / noisy |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.80 | 1,986 of 2,200 | 9.7 % | 151 (10.0 %) | 9 (1.69/h) | 15 (1.55/h) | 19 (3.52/h) | 43 (2.11/h) | 88.6 % / 80.3 % | 93.6 % / 84.5 % |
| 0.85 | 1,957 of 2,200 | 11.0 % | 136 (9.0 %) | 6 (1.12/h) | 9 (0.93/h) | 14 (2.59/h) | 29 (1.42/h) | 88.1 % / 78.4 % | 92.9 % / 82.1 % |
| 0.90 | 1,892 of 2,200 | 14.0 % | 101 (6.7 %) | 3 (0.56/h) | 8 (0.83/h) | 7 (1.30/h) | 18 (0.88/h) | 86.4 % / 73.6 % | 91.9 % / 76.7 % |
| 0.93 | 1,844 of 2,200 | 16.2 % | 79 (5.2 %) | 2 (0.38/h) | 6 (0.62/h) | 5 (0.93/h) | 13 (0.64/h) | 84.8 % / 70.3 % | 91.2 % / 75.0 % |
| 0.95 | 1,784 of 2,200 | 18.9 % | 61 (4.0 %) | 1 (0.19/h) | 5 (0.52/h) | 4 (0.74/h) | 10 (0.49/h) | 83.3 % / 67.0 % | 90.0 % / 73.6 % |
| **0.97** | 1,693 of 2,200 | 23.0 % | 45 (3.0 %) | 0 (0.00/h) | 3 (0.31/h) | 3 (0.56/h) | 6 (0.29/h) | 81.4 % / 60.9 % | 88.8 % / 69.3 % |
| 0.98 | 1,646 of 2,200 | 25.2 % | 30 (2.0 %) | 0 (0.00/h) | 2 (0.21/h) | 2 (0.37/h) | 4 (0.20/h) | 78.9 % / 57.5 % | 88.3 % / 66.9 % |
| 0.99 | 1,517 of 2,200 | 31.0 % | 14 (0.9 %) | 0 (0.00/h) | 1 (0.10/h) | 1 (0.18/h) | 2 (0.10/h) | 75.0 % / 51.7 % | 86.2 % / 60.7 % |

Other windows were measured and are no better. Window 3 at 0.98 comes out
about the same as window 5 at 0.97 (21.0 % missed, 5 false wakes). Windows 7
and 10 lose wakes faster than false wakes: the model's output does not stay
high for that long.

#### False wakes (nobody says the phrase)

Window 5, cutoff 0.97. Stage 1 is the model before the clean-speech stage; Hey
Jarvis is the stock model at its shipped setting (also 0.97 and 5), in the
same harness.

| Set | Hours | Hey Ember | Stage 1 | Hey Jarvis (stock) |
| --- | --- | --- | --- | --- |
| DiPCo | 5.33 | 0 (0.00/h) | 0 (0.00/h) | 1 (0.19/h) |
| CHiME-6 dev/eval | 9.67 | 3 (0.31/h) | 3 (0.31/h) | 1 (0.10/h) |
| LibriSpeech test-clean | 5.40 | 3 (0.56/h) | 10 (1.85/h) | 1 (0.18/h) |
| All three | 20.4 | 6 (0.29/h) | 13 (0.64/h) | 3 (0.15/h) |

What was being said at the three LibriSpeech false wakes
(`train/07b_false_accept_words.py`): "...fifteenth amendment had been not only
a notable bit...", "...I am a very unpleasant pupil...", "...we are of course
in fact able...". None is within four words of a word that sounds like the
phrase, and none of the 33 words containing "ember" in that set (remember,
members, December, embers) woke it.

Do not read the absolute numbers as the device's. The firmware's own comments
quote 0.563 false accepts an hour for Hey Jarvis at this cutoff "against all
units and channels from the Dinner Party Corpus"; this harness, on the DiPCo
set published for microWakeWord, counts 0.19. Compare models inside one
harness.

#### Waking (somebody says the phrase)

Window 5, cutoff 0.97.

| Clips | Condition | Woke it | Missed |
| --- | --- | --- | --- |
| Test split, training generator's speakers | noisy | 1,693 of 2,200 | 23.0 % |
| 16 unseen Piper voices | quiet | 521 of 640 | 18.6 % |
| 16 unseen Piper voices | noisy | 390 of 640 | 39.1 % |
| 28 Kokoro voices | quiet | 373 of 420 | 11.2 % |
| 28 Kokoro voices | noisy | 291 of 420 | 30.7 % |

The misses are not spread evenly. In quiet, by voice:

- Piper, clips of 40 that woke it: 40: amy, bryce, hfc_male, kusal, ljspeech; 39: jenny_dioco; 37: lessac; 36: alba, cori, kristin; 33: john; 32: northern_english_male, joe; 23: hfc_female; 11: ryan; 6: norman.
- Kokoro, clips of 15: all 15 for 21 of the 28 voices; 14: bm_fable; 11: am_onyx; 10: bm_george; 7: am_liam, bf_lily; 6: am_santa; 3: bf_alice.

So for most voices it works nearly every time, and for a few it mostly does
not: two of the 16 Piper voices (both American men) and four of the 28 Kokoro
voices (two British women, two American men) are under half. The cause was not
investigated. Speaking slowly hurt with Kokoro (111 of 140 at its slowest
speed against 131 of 140 at each of the other two) and made no clear
difference with Piper.

**The yardstick.** The stock Hey Jarvis model at its shipped setting, on "hey
jarvis" clips made the same way from the same voices: 542 of 640 quiet (84.7 %)
and 457 of 640 noisy (71.4 %) on the Piper voices, 309 of 420 (73.6 %) and
233 of 420 (55.5 %) on Kokoro. On the two Piper voices this model nearly
always misses, Hey Jarvis woke on 28 of 40 each. So Hey Ember is in the range
of a model that ships (a little under it on the Piper voices, over it on
Kokoro), and the noisy condition is hard for a shipped model too; the
per-voice gap is this model's own.

Stage 2 against stage 1 at this setting: 23.0 % missed against 28.3 % on the
test split, 81 % / 61 % against 76 % / 55 % on the Piper voices, with 3
false wakes on read speech against 10.

#### Near-misses

Clips that woke it, window 5, cutoff 0.97. The first two columns are 128 clips
a phrase, the last two 84.

| Phrase | Piper voices, quiet | Piper voices, noisy | Kokoro voices, quiet | Kokoro voices, noisy |
| --- | --- | --- | --- | --- |
| hey amber | 47 | 32 | 29 | 21 |
| hey emma | 17 | 11 | 12 | 15 |
| hey member | 7 | 5 | 1 | 7 |
| hey everyone | 3 | 3 | 0 | 0 |
| remember | 0 | 0 | 0 | 1 |
| december | 0 | 1 | 0 | 0 |
| timber | 0 | 1 | 0 | 0 |
| hey, remember | 0 | 0 | 0 | 1 |
| september | 0 | 0 | 0 | 0 |
| november | 0 | 0 | 0 | 0 |
| hey there | 0 | 0 | 0 | 0 |
| All eleven | 74 of 1,408 (5.3 %) | 53 of 1,408 (3.8 %) | 42 of 924 (4.5 %) | 45 of 924 (4.9 %) |

On the test split, which also has the 48 wider phrases, 45 of 1,512 near-miss
clips woke it (3.0 %).

"Hey Amber" is one vowel away and the model does not reliably tell them apart;
"Hey Emma" shares the opening. Anyone called by those names near a puck will
set it off some of the time. Longer words that merely contain "-ember" are not
a problem.

#### Sanity check

`train/10_sanity_check.py` reads the exported manifest, loads the `.tflite`
named in it from this folder and runs the held-out clips through the
framework's streaming inference at the manifest's own window and cutoff:

| Held-out set | Condition | Woke on "hey ember" | Woke on a near-miss |
| --- | --- | --- | --- |
| 16 unseen Piper voices | quiet | 521 of 640 | 74 of 1,408 (47 of them "hey amber", 17 "hey emma") |
| 16 unseen Piper voices | noisy | 390 of 640 | 53 of 1,408 |
| 28 Kokoro voices | quiet | 373 of 420 | 42 of 924 (29 "hey amber", 12 "hey emma") |
| 28 Kokoro voices | noisy | 291 of 420 | 45 of 924 |

The exported file is byte for byte the evaluated one (SHA-256
`f38bab64424297282ac540ef97f8c0c36139dbd81930e1dd9462beec8333d266`).
microWakeWord's own test at the end of training (DiPCo, its ROC table) agrees
with the tables above: 20.8 % false rejects and no false accepts at cutoff
0.96, 17.6 % and 0.19 an hour at 0.94.

#### Checks on the model file

- Input `[1, 3, 40]` int8 (scale 0.10196078, zero point -128), output `[1, 1]`
  uint8 (scale 1/256): identical to the stock `okay_nabu` and `hey_jarvis`
  files.
- Operators: ASSIGN_VARIABLE, CALL_ONCE, CONCATENATION, CONV_2D,
  DEPTHWISE_CONV_2D, FULLY_CONNECTED, LOGISTIC, QUANTIZE, READ_VARIABLE,
  RESHAPE, SPLIT_V, STRIDED_SLICE, VAR_HANDLE. All thirteen are among the
  twenty ESPHome registers (`streaming_model.cpp`).
- TensorFlow Lite Micro (the PC build, `tflite-micro` from PyPI) loads and
  runs it (`train/08_check_tflm.py`). The smallest arena that works there is
  25,607 bytes. The manifest says 30,400: the PC minimum plus the same margin
  the stock `okay_computer` model has (30,000 in its manifest, 25,224 on this
  PC; it is the stock model with the same architecture). An ESP32-S3 build
  can need a different amount, which is what ESPHome's probing is for.
- TensorFlow Lite Micro against the desktop interpreter the numbers were
  measured with (`train/08b_compare_runtimes.py`), same inputs, 1,678,293
  inferences: 1.76 % of outputs differ, by at most 27 of 255, because
  quantized kernels round differently from one implementation to the next.
  At the chosen setting that changes almost nothing: 1,694 against 1,693 test
  clips woke it, 47 against 45 near-miss clips, 0 and 0 false wakes on DiPCo,
  3 and 3 on LibriSpeech. The ESP32-S3's optimized kernels are a third
  implementation and were not run.

### Would a bare "Ember" work?

Not as an always-listening wake word, and no model was trained for it.

- It is two syllables. The stock wake words are three or four ("okay nabu",
  "hey jarvis", "hey mycroft", "alexa"); a shorter word gives the model less
  to tell apart from ordinary speech.
- "ember" is inside everyday words. In the 5.4 hours of LibriSpeech test-clean
  used here there are 33 of them (remember and its forms 25, member(s) 6,
  embers 1, december 1): about six an hour of plain speech, before counting
  "November", "September" and "timber", which are not in that count.
- "Hey Ember" stays quiet on those words because of the "hey". Where the
  "hey" is there too, it already has trouble: "hey member" woke it on up to
  8 % of clips and "hey amber" on a third. Without "hey" there is nothing else
  to lean on.

If a shorter phrase is wanted later, an unusual three-syllable one is the
better trade than dropping "hey".

Penelope is that trade taken one syllable further: four syllables, no common
word inside it, and on the same tests it beats "Hey Ember" without a "hey".

## Sources

- microWakeWord: <https://github.com/OHF-Voice/micro-wake-word> (README, `notebooks/basic_training_notebook.ipynb`, `microwakeword/`)
- ESPHome component: <https://esphome.io/components/micro_wake_word/>; source `esphome/components/micro_wake_word/` in <https://github.com/esphome/esphome> (`__init__.py`, `streaming_model.cpp`, `preprocessor_settings.h`), read on 2026-12-08 from the `dev` branch
- ESPHome packages: <https://esphome.io/components/packages/>
- ESPHome voice assistant, for wake word verification: <https://esphome.io/components/voice_assistant/> and the unreleased text in <https://github.com/esphome/esphome.io/blob/next/src/content/docs/components/voice_assistant.mdx> (2026-12-08)
- Voice PE firmware: <https://github.com/esphome/home-assistant-voice-pe> (`home-assistant-voice.yaml`, `dev` branch, 2026-12-08)
- Stock models and manifests: <https://github.com/esphome/micro-wake-word-models> @ `40ff33f`
- Piper sample generator: <https://github.com/rhasspy/piper-sample-generator>
- Negative feature sets: <https://huggingface.co/datasets/kahrendt/microwakeword>
- Background audio: <https://huggingface.co/datasets/agkphysics/AudioSet> (revision `6762f044`), <https://huggingface.co/datasets/mchl914/fma_xsmall>, <https://huggingface.co/datasets/davidscripka/MIT_environmental_impulse_responses>
- LibriSpeech: <https://www.openslr.org/12>
- Held-out voices: <https://huggingface.co/rhasspy/piper-voices>, <https://github.com/thewh1teagle/kokoro-onnx> (Kokoro-82M v1.0)

**Licences.** The pre-generated negative sets are CC BY-NC 4.0, and several of
the other sources (CHiME-6, parts of FMA and AudioSet, some Piper voices) are
for non-commercial or research use. This model is for this household's own
use. Check those terms before publishing or selling it.
