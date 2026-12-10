#!/usr/bin/env python3
"""Chooses which saved checkpoint of the second stage to ship. VALIDATION data only.

microWakeWord saves the weights at every validation round and keeps as "best"
the round with the highest recall at a low false-accept rate, estimated on the
non-streaming model over a few hours of audio. That estimate jumped around
from round to round in this run (0.67 to 0.89), so the checkpoints are scored
again here the way the device will run them: converted to the quantized
streaming model and streamed over

  * validation ambient audio: CHiME-6 dev/eval (9.7 h) and LibriSpeech
    dev-clean (5.3 h), with ESPHome's detection rule at sliding window 5;
  * the validation split of the generated wake-phrase clips.

Score of a checkpoint = the share of validation wake-phrase clips that fire at
the lowest cutoff where it stays within a false-accept limit on the validation
ambient audio (both sets together), averaged over the limits in
FALSE_ACCEPT_LIMITS (0.25, 0.5, 1 and 2 per hour). One limit alone turns on
three or four events in 15 hours; the average is steadier. The highest score
wins.

None of the test data is touched: not DiPCo, not LibriSpeech test-clean, not
the test split, not the held-out voices. Their numbers are for the winner only.

Runs in the training venv (venv-mww), CPU only:

  python 06c_pick_checkpoint.py                # score, print the table
  python 06c_pick_checkpoint.py --apply        # also make the winner best_weights.weights.h5
  TRAIN=0 bash 06b_train_stage2.sh             # then convert it

On 2026-12-08 (Hey Ember) the winner was step 11000 of the second stage, the same
checkpoint microWakeWord had kept, so nothing had to be replaced.

Each conversion is microWakeWord's own (06_train.sh with TRAIN=0) in a scratch
folder under $WORK/models/_pick.
"""

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np
import yaml

import wakeword  # beside this script

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
HERE = Path(__file__).resolve().parent
STAGE2 = wakeword.STAGE2
SCRATCH = WORK / "models" / "_pick"
WINDOW = 5
FALSE_ACCEPT_LIMITS = (0.25, 0.5, 1.0, 2.0)  # false accepts per hour
CUTOFFS = tuple(round(0.50 + 0.01 * i, 2) for i in range(50))  # 0.50 .. 0.99
TFLITE = Path("tflite_stream_state_internal_quant") / "stream_state_internal_quant.tflite"


def load_evaluate():
    """Imports 07_evaluate.py (its name is not a valid module name)."""
    spec = importlib.util.spec_from_file_location("evaluate", HERE / "07_evaluate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def saved_steps() -> dict:
    """{step: weights file} for every checkpoint the second stage saved."""
    steps = {}
    for path in (STAGE2 / "train").glob("*_weights_*.weights.h5"):
        steps[int(re.search(r"_weights_(\d+)\.weights\.h5$", path.name).group(1))] = path
    return steps


def convert(step: int, weights: Path) -> Path:
    """Converts one checkpoint with microWakeWord itself; returns the .tflite path."""
    folder = SCRATCH / f"step_{step}"
    tflite = folder / TFLITE
    if tflite.exists():
        return tflite
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(weights, folder / "best_weights.weights.h5")
    with open(HERE / "training_parameters_stage2.yaml", "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    config["train_dir"] = str(folder.relative_to(WORK))
    config_path = folder / "config.yaml"
    with open(config_path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle)
    environment = dict(os.environ, CONFIG=str(config_path), TRAIN="0", TF_NUM_INTRAOP_THREADS="4", OMP_NUM_THREADS="4")
    with open(folder / "convert.log", "w", encoding="utf-8") as log:
        subprocess.run(["bash", str(HERE / "06_train.sh")], env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
    return tflite


def validation_tracks(evaluate) -> list:
    """Spectrograms of the validation ambient audio, as long tracks."""
    tracks = [s for _, s in evaluate.load_mmaps(WORK / "data/negative_datasets/dinner_party_eval/validation_ambient")]
    # dev-clean was stored in consecutive 5-second pieces; joined they are the
    # chapters again (minus a few seconds at each chapter end)
    pieces = [s for _, s in evaluate.load_mmaps(WORK / "features/clean_speech_validation")]
    tracks.append(np.concatenate(pieces))
    return tracks


def stream_validation(job) -> str:
    """Streams one converted checkpoint over the validation data (runs in a worker process).

    Writes the raw probabilities beside the model, so scoring rules can change
    without running the model again. Returns the file's path.
    """
    tflite, positives_wanted = job
    cache = Path(tflite).parent / "validation_probabilities.npz"
    if cache.exists():
        return str(cache)
    evaluate = load_evaluate()
    streamer = evaluate.Streamer(Path(tflite))
    ambient = [streamer.probabilities(track) for track in validation_tracks(evaluate)]
    # the validation split stores ten one-frame-shifted copies of each clip in
    # a row; an even spread over the set is enough to rank checkpoints
    everything = [s for _, s in evaluate.load_mmaps(WORK / "features/positive_eval/validation")]
    positives = everything[:: max(len(everything) // positives_wanted, 1)]
    wake = np.stack([streamer.probabilities(s) for s in positives])
    np.savez(cache, wake=wake, **{f"ambient_{i}": p for i, p in enumerate(ambient)})
    return str(cache)


def score(evaluate, cache: str) -> dict:
    """Mean recall on validation wake-phrase clips over the false-accept limits."""
    data = np.load(cache)
    ambient = [data[key] for key in data.files if key.startswith("ambient_")]
    hours = sum(p.shape[0] for p in ambient) * evaluate.STRIDE * evaluate.STEP_S / 3600.0
    peaks = np.array([float(evaluate.moving_average(row[evaluate.SKIP_PROBABILITIES :], WINDOW).max()) for row in data["wake"]])
    per_hour = {cutoff: sum(evaluate.count_accepts(p, WINDOW, cutoff) for p in ambient) / hours for cutoff in CUTOFFS}
    at_limit = {}
    for limit in FALSE_ACCEPT_LIMITS:
        cutoff = next((c for c in CUTOFFS if per_hour[c] <= limit), None)
        recall = float((peaks > evaluate.firmware_cutoff(cutoff)).mean()) if cutoff is not None else 0.0
        at_limit[str(limit)] = {"cutoff": cutoff, "recall": round(recall, 4)}
    mean = sum(entry["recall"] for entry in at_limit.values()) / len(at_limit)
    return {"score": round(mean, 4), "at_limit": at_limit}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--steps", type=int, nargs="*", default=None, help="checkpoints to score (default: every saved one)")
    parser.add_argument("--jobs", type=int, default=3, help="conversions (and then streaming runs) at a time")
    parser.add_argument("--positives", type=int, default=4400, help="validation wake-phrase spectrograms to use")
    parser.add_argument("--apply", action="store_true", help="make the winner best_weights.weights.h5")
    args = parser.parse_args()

    evaluate = load_evaluate()
    available = saved_steps()
    steps = sorted(args.steps or available)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        tflites = dict(zip(steps, pool.map(lambda step: convert(step, available[step]), steps)))

    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        caches = dict(zip(steps, pool.map(stream_validation, [(str(tflites[step]), args.positives) for step in steps])))

    results = {}
    for step in steps:
        results[step] = score(evaluate, caches[step])
        recalls = "  ".join(f"<={limit}/h: {entry['recall']:.3f} @ {entry['cutoff']}" for limit, entry in results[step]["at_limit"].items())
        print(f"step {step:>6}: score {results[step]['score']:.4f}   {recalls}", flush=True)

    winner = max(steps, key=lambda step: (results[step]["score"], step))
    print(f"PICKED step {winner}: {results[winner]}")
    with open(STAGE2 / "picked_checkpoint.json", "w", encoding="utf-8") as handle:
        json.dump({"picked_step": winner, "window": WINDOW, "limits_per_hour": FALSE_ACCEPT_LIMITS,
                   "scores": {str(k): v for k, v in results.items()}}, handle, indent=1)
    if args.apply:
        framework_best = STAGE2 / "best_weights.framework.weights.h5"
        if not framework_best.exists():
            shutil.copyfile(STAGE2 / "best_weights.weights.h5", framework_best)
        shutil.copyfile(available[winner], STAGE2 / "best_weights.weights.h5")
        print(f"best_weights.weights.h5 is now step {winner} (the framework's own choice is kept as {framework_best.name})")


if __name__ == "__main__":
    main()
