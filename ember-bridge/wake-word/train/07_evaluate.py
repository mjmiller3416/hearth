#!/usr/bin/env python3
"""Offline evaluation of the exported streaming TFLite model.

Runs in the training venv (venv-mww), CPU only. Everything goes through
microWakeWord's own streaming inference class (microwakeword.inference.Model):
the quantized model is fed three 10 ms feature frames at a time, exactly as
the firmware feeds it, and a detection is "the mean of the last N
probabilities is above the cutoff" (N = sliding_window_size), which is the
rule ESPHome's micro_wake_word applies, with the cutoff quantized the way
ESPHome quantizes it (firmware_cutoff below).

What it measures:
  ambient   false accepts per hour on long recordings that contain no wake
            word: DiPCo (5.3 h, dinner-party speech, never seen in training),
            CHiME-6 dev/eval (9.7 h; 3.0 h of it chose the checkpoint) and
            LibriSpeech test-clean (5.4 h read speech, never seen).
  positive  false rejects on the held-out 10 % of generated "Hey Ember" clips
            (same generator as training, augmented with noise/reverb).
  hardneg   how many held-out near-miss clips fire (same generator, augmented).
  heldout   the sanity check: voices that were never trained on (stock Piper
            voices in samples/heldout, and a different engine, Kokoro, in
            samples/heldout_kokoro), saying the wake phrase and the primary
            near-misses, both clean and with the training augmentation.
            Reported per phrase and per voice.

  python 07_evaluate.py                       # tables for a grid of settings
  python 07_evaluate.py --window 5 --cutoff 0.9   # plus a summary at one setting

Per-track probabilities are cached next to the model, so re-running with
other settings is quick. Results land in <model dir>/evaluation.json.
"""

import argparse
import csv
import json
import os
import random
from pathlib import Path

import numpy as np

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
# The second training stage is the model that ships; pass --model for another.
DEFAULT_MODEL = (
    WORK / "models" / "hey_ember_stage2" / "tflite_stream_state_internal_quant" / "stream_state_internal_quant.tflite"
)

STRIDE = 3  # feature frames per inference (the model's first-layer stride)
STEP_S = 0.010  # feature step
SKIP_PROBABILITIES = 25  # warm-up ignored at the start of a clip (microWakeWord's test does the same)
COOLDOWN_PROBABILITIES = 25  # after a false accept, as in microWakeWord's tflite_streaming_model_roc
WINDOWS = (3, 5, 7, 10)
CUTOFFS = tuple(round(c, 2) for c in (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97, 0.98, 0.99))

AMBIENT_SETS = (
    ("dipco", WORK / "data/negative_datasets/dinner_party_eval/testing_ambient",
     "DiPCo dinner-party speech, far-field; not used in training or checkpoint selection"),
    ("chime6_dev_eval", WORK / "data/negative_datasets/dinner_party_eval/validation_ambient",
     "CHiME-6 dev/eval dinner-party speech; the first 45 min of each track chose the checkpoint"),
    ("librispeech_test_clean", WORK / "features/librispeech_test_clean/testing_ambient",
     "LibriSpeech test-clean, close-miked read speech; not used anywhere else"),
)


def moving_average(probabilities: np.ndarray, window: int) -> np.ndarray:
    """Mean of each run of `window` consecutive probabilities.

    Worked out on the model's raw uint8 outputs (probability * 255), as the
    firmware does, so a comparison with firmware_cutoff() is exact.
    """
    if probabilities.shape[0] < window:
        return np.zeros(0, dtype=np.float64)
    raw = np.rint(np.asarray(probabilities, dtype=np.float64) * 255.0).astype(np.int64)
    sums = np.convolve(raw, np.ones(window, dtype=np.int64), mode="valid")
    return sums / (window * 255.0)


def firmware_cutoff(cutoff: float) -> float:
    """The cutoff as ESPHome applies it.

    esphome/components/micro_wake_word/__init__.py stores int(cutoff * 255) and
    streaming_model.cpp detects when the sum of the last N uint8 outputs is
    greater than that value times N. 0.97 therefore means "mean above 247/255".
    """
    return int(cutoff * 255) / 255.0


def count_accepts(probabilities: np.ndarray, window: int, cutoff: float) -> int:
    """Counts detections in one track, ignoring COOLDOWN_PROBABILITIES after each."""
    above = np.flatnonzero(moving_average(probabilities, window) > firmware_cutoff(cutoff))
    accepts = 0
    next_allowed = COOLDOWN_PROBABILITIES  # same start-up cooldown as the framework's test
    for index in above:
        if index >= next_allowed:
            accepts += 1
            next_allowed = index + COOLDOWN_PROBABILITIES
    return accepts


def clip_peaks(probabilities: np.ndarray) -> dict:
    """Highest moving average per window size for one clip."""
    usable = probabilities[SKIP_PROBABILITIES:]
    return {w: (float(moving_average(usable, w).max()) if usable.shape[0] >= w else 0.0) for w in WINDOWS}


class Streamer:
    """Runs the streaming model with fresh internal state for every track."""

    def __init__(self, model_path: Path):
        self.model_path = str(model_path)

    def probabilities(self, spectrogram: np.ndarray) -> np.ndarray:
        """Probability after every STRIDE feature frames of one spectrogram."""
        from microwakeword.inference import Model

        model = Model(self.model_path, stride=STRIDE)
        return np.asarray(model.predict_spectrogram(spectrogram), dtype=np.float32)

    def clip_probabilities(self, audio_int16: np.ndarray) -> np.ndarray:
        """Same, from 16 kHz int16 audio (features made with the C microfrontend)."""
        from microwakeword.inference import Model

        model = Model(self.model_path, stride=STRIDE)
        return np.asarray(model.predict_clip(audio_int16, step_ms=10), dtype=np.float32)


def load_mmaps(directory: Path):
    """Yields (name, spectrogram) for every spectrogram under directory/**/*_mmap."""
    from mmap_ninja.ragged import RaggedMmap

    for mmap_dir in sorted(Path(os.path.abspath(directory)).glob("**/*_mmap")):
        ragged = RaggedMmap(str(mmap_dir))
        for index in range(len(ragged)):
            yield f"{mmap_dir.name}_{index}", ragged[index]


def evaluate_ambient(streamer: Streamer, cache_dir: Path) -> dict:
    """False accepts per hour on every ambient set, for the settings grid."""
    results = {}
    for name, directory, note in AMBIENT_SETS:
        if not directory.exists():
            print(f"ambient set {name}: missing, skipped")
            continue
        tracks = []
        for track_name, spectrogram in load_mmaps(directory):
            cache = cache_dir / f"{name}__{track_name}.npy"
            if cache.exists():
                probabilities = np.load(cache)
            else:
                probabilities = streamer.probabilities(spectrogram)
                np.save(cache, probabilities)
            tracks.append(probabilities)
        hours = sum(t.shape[0] for t in tracks) * STRIDE * STEP_S / 3600.0
        table = {}
        for window in WINDOWS:
            for cutoff in CUTOFFS:
                accepts = sum(count_accepts(t, window, cutoff) for t in tracks)
                table[f"w{window}_c{cutoff}"] = {"accepts": accepts, "per_hour": round(accepts / hours, 3)}
        results[name] = {"note": note, "hours": round(hours, 2), "tracks": len(tracks), "table": table}
        print(f"ambient set {name}: {len(tracks)} tracks, {hours:.2f} h", flush=True)
    return results


def evaluate_feature_clips(streamer: Streamer, directory: Path, label: str) -> dict:
    """Peak moving averages for every stored test spectrogram; fire counts per setting."""
    peaks = [clip_peaks(streamer.probabilities(spectrogram)) for _, spectrogram in load_mmaps(directory)]
    table = {}
    for window in WINDOWS:
        values = np.array([p[window] for p in peaks])
        for cutoff in CUTOFFS:
            table[f"w{window}_c{cutoff}"] = {"fired": int((values > firmware_cutoff(cutoff)).sum())}
    print(f"{label}: {len(peaks)} clips", flush=True)
    return {"clips": len(peaks), "table": table}


def load_wav_16k(path: Path) -> np.ndarray:
    """Reads a WAV as float32 mono at 16 kHz."""
    import librosa
    import soundfile as sf

    audio, rate = sf.read(str(path), dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if rate != 16000:
        audio = librosa.resample(audio, orig_sr=rate, target_sr=16000, res_type="soxr_hq")
    return audio


def evaluate_heldout(streamer: Streamer, heldout_dir: Path) -> dict:
    """The sanity check on stock Piper voices that training never saw.

    Two conditions per clip: "clean" (2 s of near-silence, the clip at -6 dBFS
    peak, 0.3 s tail, a -60 dBFS noise floor) and "augmented" (the training
    augmentation: random gain, background noise at -5..10 dB SNR 75 % of the
    time, room reverb half the time).
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("make_features", Path(__file__).with_name("04_make_features.py"))
    make_features = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_features)
    augmenter = make_features.build_augmenter()

    # Everything the loop below imports is imported BEFORE the seeds are set.
    # An import that draws random numbers after them shifts the noise every
    # later clip gets, so the "augmented" counts depended on what the caller
    # had already loaded (seen as 390 against 394 of 640 between two scripts).
    import librosa  # noqa: F401
    import soundfile  # noqa: F401
    from microwakeword.inference import Model  # noqa: F401

    random.seed(7)
    np.random.seed(7)
    rng = np.random.default_rng(7)

    rows = []
    with open(heldout_dir / "manifest.tsv", "r", encoding="utf-8") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            audio = load_wav_16k(heldout_dir / row["file"])
            peak = float(np.max(np.abs(audio))) or 1.0
            centered = audio / peak * 0.5
            clean = np.concatenate([np.zeros(32000, np.float32), centered, np.zeros(4800, np.float32)])
            clean = clean + rng.normal(0.0, 0.001, clean.shape[0]).astype(np.float32)
            augmented = augmenter.augment_clip(audio)
            entry = {"group": row["file"].split("/")[0], "voice": row["voice"], "phrase": row["phrase"]}
            for condition, samples in (("clean", clean), ("augmented", augmented)):
                samples_int16 = np.clip(samples * 32767, -32768, 32767).astype(np.int16)
                entry[condition] = clip_peaks(streamer.clip_probabilities(samples_int16))
            rows.append(entry)
    print(f"{heldout_dir.name}: {len(rows)} clips x 2 conditions", flush=True)
    return {"rows": rows}


def summarise_heldout(heldout: dict, window: int, cutoff: float) -> dict:
    """Fire counts per group, per phrase and per voice at one setting."""
    summary = {}
    for condition in ("clean", "augmented"):
        by_group, by_phrase, by_voice = {}, {}, {}
        for row in heldout["rows"]:
            peak = row[condition][window] if window in row[condition] else row[condition][str(window)]
            fired = peak > firmware_cutoff(cutoff)
            for table, key in ((by_group, row["group"]), (by_phrase, (row["group"], row["phrase"])), (by_voice, (row["group"], row["voice"]))):
                total, hits = table.get(key, (0, 0))
                table[key] = (total + 1, hits + int(fired))
        summary[condition] = {
            "by_group": {k: {"clips": v[0], "fired": v[1]} for k, v in by_group.items()},
            "by_phrase": {f"{k[0]}: {k[1]}": {"clips": v[0], "fired": v[1]} for k, v in by_phrase.items()},
            "by_voice": {f"{k[0]}: {k[1]}": {"clips": v[0], "fired": v[1]} for k, v in by_voice.items()},
        }
    return summary


def heldout_percent(heldout: dict, group: str, condition: str, window: int, cutoff: float) -> float:
    """Percentage of one group's held-out clips that fire at one setting."""
    peaks = [row[condition][window] for row in heldout["rows"] if row["group"] == group]
    if not peaks:
        return float("nan")
    return 100.0 * sum(peak > firmware_cutoff(cutoff) for peak in peaks) / len(peaks)


def main() -> None:
    global WINDOWS, CUTOFFS
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--window", type=int, default=None, help="summarise at this sliding_window_size")
    parser.add_argument("--cutoff", type=float, default=None, help="summarise at this probability_cutoff")
    parser.add_argument("--skip-heldout", action="store_true")
    parser.add_argument("--heldout-dir", type=Path, nargs="*",
                        default=[WORK / "samples" / "heldout", WORK / "samples" / "heldout_kokoro"],
                        help="folders of held-out clips with a manifest.tsv (missing ones are skipped)")
    args = parser.parse_args()
    # a setting asked for on the command line joins the grid
    if args.window:
        WINDOWS = tuple(sorted(set(WINDOWS) | {args.window}))
    if args.cutoff:
        CUTOFFS = tuple(sorted(set(CUTOFFS) | {args.cutoff}))

    model_dir = args.model.parent
    cache_dir = model_dir / "eval_cache"
    cache_dir.mkdir(exist_ok=True)
    streamer = Streamer(args.model)

    results_path = model_dir / "evaluation.json"
    results = {"model": str(args.model), "windows": WINDOWS, "cutoffs": CUTOFFS}
    results["ambient"] = evaluate_ambient(streamer, cache_dir)
    results["positive_test"] = evaluate_feature_clips(streamer, WORK / "features/positive_eval/testing", "positive test split")
    results["hardneg_test"] = evaluate_feature_clips(streamer, WORK / "features/hardneg_eval/testing", "hard-negative test split")
    results["heldout"] = {}
    for heldout_dir in ([] if args.skip_heldout else args.heldout_dir):
        if (heldout_dir / "manifest.tsv").exists():
            results["heldout"][heldout_dir.name] = evaluate_heldout(streamer, heldout_dir)

    # ---- tables -------------------------------------------------------------
    positives = results["positive_test"]["clips"]
    hardnegs = results["hardneg_test"]["clips"]
    for window in WINDOWS:
        print(f"\nsliding_window_size = {window}")
        header = "cutoff  false-reject%  hardneg-fired%  " + "  ".join(f"{name}-fa/h" for name in results["ambient"])
        print(header)
        for cutoff in CUTOFFS:
            key = f"w{window}_c{cutoff}"
            rejected = positives - results["positive_test"]["table"][key]["fired"]
            line = f"{cutoff:<6}  {100 * rejected / positives:>12.2f}  {100 * results['hardneg_test']['table'][key]['fired'] / hardnegs:>13.2f}  "
            line += "  ".join(f"{results['ambient'][name]['table'][key]['per_hour']:>{len(name) + 5}.3f}" for name in results["ambient"])
            print(line)
        # held-out voices: % of wake-phrase clips that fire, % of near-miss clips that fire
        for name, data in results["heldout"].items():
            print(f"{name}: wake phrase fired % (clean / augmented), near-misses fired % (clean / augmented)")
            for cutoff in CUTOFFS:
                cells = [heldout_percent(data, group, condition, window, cutoff)
                         for group in ("positive", "hard_negative") for condition in ("clean", "augmented")]
                print(f"{cutoff:<6}  {cells[0]:>6.1f} / {cells[1]:<6.1f}  {cells[2]:>6.1f} / {cells[3]:<6.1f}")

    if args.window and args.cutoff:
        key = f"w{args.window}_c{args.cutoff}"
        chosen = {"sliding_window_size": args.window, "probability_cutoff": args.cutoff}
        fired = results["positive_test"]["table"][key]["fired"]
        chosen["positive_test"] = {"clips": positives, "fired": fired, "false_reject_rate": round(1 - fired / positives, 4)}
        chosen["hardneg_test"] = {"clips": hardnegs, "fired": results["hardneg_test"]["table"][key]["fired"]}
        chosen["ambient"] = {name: {"hours": data["hours"], **data["table"][key]} for name, data in results["ambient"].items()}
        chosen["heldout"] = {
            name: summarise_heldout(data, args.window, args.cutoff) for name, data in results["heldout"].items()
        }
        results["chosen"] = chosen
        print("\nAt the chosen setting:")
        print(json.dumps(chosen, indent=2))

    with open(results_path, "w", encoding="utf-8") as handle:
        json.dump(results, handle, indent=1)
    print(f"\nEVALUATION_DONE -> {results_path}")


if __name__ == "__main__":
    main()
