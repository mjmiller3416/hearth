# Hey Ember wake word

An on-device wake word model, "Hey Ember", for ESPHome's
[`micro_wake_word`](https://esphome.io/components/micro_wake_word/) component
(the [microWakeWord](https://github.com/OHF-Voice/micro-wake-word) framework),
made for a Home Assistant Voice Preview Edition puck. This is the first model,
trained on 2026-12-08 from synthetic speech only. It has never been on a
device.

| File | What it is |
| --- | --- |
| `hey_ember.tflite` | The quantized streaming model (int8 in, uint8 out), 62,400 bytes. |
| `hey_ember.json` | ESPHome model manifest, schema version 2. |
| `train/` | The scripts and configuration that produced both, numbered in the order they ran. No data, no checkpoints. |

## In short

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

## What is not verified

Read this before trusting the numbers.

- **No real voices.** Every wake-phrase clip the model was trained and tested
  on was made by a speech synthesizer. Nobody has said "Hey Ember" to it.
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
  the first stage's weakness, so the second stage was designed after seeing
  it (its readers and books were never trained on).
- **Per-voice gaps are unexplained.** Two of 16 Piper voices and four of 28
  Kokoro voices wake it less than half the time in a quiet room (see
  [Waking](#waking-somebody-says-the-phrase)). The stock yardstick model does
  not have that gap on the same voices. A real person can land on either side.

Expect to adjust `probability_cutoff` after a few days of real use, and expect
that a second model trained with recordings of the family will be better.

## Use it on a Voice PE

A model is compiled into the firmware; it cannot be added to a running puck.
`micro_wake_word` takes the manifest as a local file or as a URL, and reads
`hey_ember.tflite` from beside it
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
    # Local file: a path relative to this YAML. Copy hey_ember.json and
    # hey_ember.tflite into a "wake-word" folder beside it.
    - model: wake-word/hey_ember.json
      id: hey_ember
    # Or a URL that serves both files from the same folder. The machine that
    # compiles must be able to read it without signing in, so a private
    # repository's address will not do.
    # - model: https://example.invalid/wake-word/hey_ember.json
    #   id: hey_ember
```

How that combines with the package
([packages docs](https://esphome.io/components/packages/): "Lists of components
are merged by component ID (if specified). Other lists are merged by
concatenation"): the firmware's own list (Okay Nabu, Hey Jarvis, Hey Mycroft
and the internal "stop" model, in
[home-assistant-voice.yaml](https://github.com/esphome/home-assistant-voice-pe/blob/dev/home-assistant-voice.yaml))
keeps its entries and Hey Ember is added to the end. Keep the id `hey_ember`:
it is the name the wake word is chosen by.

Then:

- **Choosing it.** "Only the first model is enabled by default on the first
  boot" (docs), and that is Okay Nabu. The voice assistant on the other end
  picks the active wake word and the puck keeps the choice in flash. Here that
  is the bridge: set the satellite's `wake_word` to `hey_ember` in the bridge
  config (`docs/ember-satellite.md`, section 3.4). With Home Assistant it is a
  setting on the device's page.
- **Sensitivity.** The firmware's "Wake word sensitivity" setting does not
  reach this model. Its script (`apply_wake_word_sensitivity`) sets cutoffs
  for `okay_nabu`, `hey_jarvis` and `hey_mycroft` by id. Hey Ember uses the
  manifest's cutoff unless the YAML overrides it, and a change means a new
  build:

  ```yaml
      - model: wake-word/hey_ember.json
        id: hey_ember
        probability_cutoff: 90%   # lower = easier to wake, more false wakes (see the table)
        sliding_window_size: 5
  ```
- **VAD.** The firmware turns on `vad:`, a second small model that has to hear
  speech before any wake word counts. The numbers below do not include it. It
  can only take wakes away, and only on sound that is not speech; the ambient
  sets here are all speech, so expect little change to those numbers.
- **Size.** 62 KB more firmware, and a tensor arena of about 26 to 30 KB of
  RAM while the model is enabled. Not measured on the device.

The manifest:

```json
{
  "type": "micro",
  "wake_word": "Hey Ember",
  "author": "Hearth",
  "model": "hey_ember.tflite",
  "trained_languages": [
    "en"
  ],
  "version": 2,
  "micro": {
    "probability_cutoff": 0.97,
    "feature_step_size": 10,
    "sliding_window_size": 5,
    "tensor_arena_size": 30400,
    "minimum_esphome_version": "2024.7.0"
  }
}
```

`author` is "Hearth". ESPHome stores the cutoff as `int(0.97 * 255)` = 247,
the same number the firmware uses for Hey Jarvis. `tensor_arena_size` is where
the firmware starts: current ESPHome tries that size, then 1.5 and 2 times it,
and shrinks to what the model uses (`streaming_model.cpp`,
`probe_arena_size_`).

## How it was trained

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
okay nabu, ...; the full list is `train/phrases.json`). Split 12,078 / 1,510 /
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
   **The model in this folder is stage 2's step 11,000.**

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

### Differences from the notebook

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

## Evaluation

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

### The setting chosen: `sliding_window_size` 5, `probability_cutoff` 0.97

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

### False wakes (nobody says the phrase)

Window 5, cutoff 0.97. Stage 1 is the model before the clean-speech stage; Hey
Jarvis is the stock model at its shipped setting (also 0.97 and 5), in the
same harness.

| Set | Hours | Hey Ember (this model) | Stage 1 | Hey Jarvis (stock) |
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

### Waking (somebody says the phrase)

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

### Near-misses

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

### Sanity check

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

### Checks on the model file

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

## Retrain

Everything is in `train/`, numbered in the order it runs. The scripts write
only under `$WORK` (default `~/hearth-wake-training`, about 40 GB when done)
and never use the GPU. They need `uv`, `git` and `wget`. `uv` also keeps its
own package cache outside `$WORK` (about 4 GB for these environments).

```bash
cd ember-bridge/wake-word/train
bash run_all.sh                 # every stage, one after another: 2.5 to 3 hours
# or one stage at a time:
bash run_all.sh setup           # source checkouts and four Python environments
bash run_all.sh download        # public data, about 28 GB kept on disk
bash run_all.sh audio           # background audio to 16 kHz WAV
bash run_all.sh generate        # wake-phrase, near-miss and held-out clips
bash run_all.sh features        # augmentation and spectrograms, clean-speech set
bash run_all.sh train           # stage 1, stage 2, then the checkpoint scoring
bash run_all.sh evaluate        # the tables above
bash run_all.sh check           # TensorFlow Lite Micro: load, arena, operators, runtime comparison
CUTOFF=0.97 WINDOW=5 ARENA=30400 bash run_all.sh export   # writes ../hey_ember.tflite and ../hey_ember.json
bash run_all.sh sanity          # the sanity check, on the exported files
```

`LOCKED=1 bash run_all.sh setup` installs the exact package versions of this
run. Training restarts its step count when run again but continues from the
saved weights; delete `$WORK/models` to start clean. Sample generation and
training are not seeded end to end, so a retrain gives a similar model, not
the same bytes, and a different checkpoint may win.

The working folder of the 2026-12-08 run was left in place with its data,
features, checkpoints and logs. To stay inside its disk limit, two things that
`setup` and `download` put back were deleted from it: the clip generator's
Python environment (`venv-piper`) and the downloaded Piper voices.

To change the phrase lists edit `train/phrases.json`. The most useful next
steps, in order:

1. Record the family saying "Hey Ember" at the puck (a few dozen clips each,
   children included), keep some aside as the test set and add the rest to
   the wake-phrase training clips.
2. Note what falsely wakes it in the house and add those words, or recordings
   of them, to the near-miss set. More "hey amber" and "hey emma" clips from
   more voices is the obvious first addition.
3. Only then spend time on settings.

## Would a bare "Ember" work?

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
