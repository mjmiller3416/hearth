#!/usr/bin/env python3
"""Sanity check of the EXPORTED files: does it wake on the wake word and stay quiet otherwise?

Reads the manifest that will be given to ESPHome, loads the .tflite named in
it from the same folder, and runs the held-out clips (voices and speech
engines the training never used) through microWakeWord's own streaming class
(microwakeword.inference.Model: audio -> the C feature frontend -> the model,
three feature frames at a time). A clip counts as a wake by the firmware's
rule with the manifest's own sliding_window_size and probability_cutoff.

Two conditions per clip, the same as 07_evaluate.py: "clean" (the clip alone
after two seconds of near-silence) and "augmented" (the training augmentation:
background noise most of the time, room reverb half the time).

  venv-mww/bin/python 10_sanity_check.py [--manifest <folder>/<WAKE_ID>.json]
"""

import argparse
import collections
import importlib.util
import json
import os
from pathlib import Path

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
HERE = Path(__file__).resolve().parent
import wakeword  # noqa: E402  (beside this script)

HELDOUT = (WORK / "samples/heldout", WORK / "samples/heldout_kokoro")


def load_evaluate():
    """Imports 07_evaluate.py (its name is not a valid module name)."""
    spec = importlib.util.spec_from_file_location("evaluate", HERE / "07_evaluate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=HERE.parent / f"{wakeword.WAKE_ID}.json")
    args = parser.parse_args()

    with open(args.manifest, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    model_path = args.manifest.parent / manifest["model"]
    window = int(manifest["micro"]["sliding_window_size"])
    cutoff = float(manifest["micro"]["probability_cutoff"])
    print(f"{model_path.name} ({model_path.stat().st_size} bytes), window {window}, cutoff {cutoff}", flush=True)

    evaluate = load_evaluate()
    evaluate.WINDOWS = (window,)
    streamer = evaluate.Streamer(model_path)

    for directory in HELDOUT:
        rows = evaluate.evaluate_heldout(streamer, directory)["rows"]
        for condition in ("clean", "augmented"):
            groups = collections.defaultdict(lambda: [0, 0])
            phrases = collections.defaultdict(lambda: [0, 0])
            for row in rows:
                fired = row[condition][window] > evaluate.firmware_cutoff(cutoff)
                groups[row["group"]][0] += fired
                groups[row["group"]][1] += 1
                if row["group"] != "positive":
                    phrases[row["phrase"]][0] += fired
                    phrases[row["phrase"]][1] += 1
            woke, said = groups["positive"]
            false_wakes, others = groups["hard_negative"]
            print(f"  {directory.name:<16} {condition:<10} woke on {woke}/{said} \"{manifest['wake_word']}\" clips; " f"woke on {false_wakes}/{others} near-miss clips")
            print("      near-misses that woke it: " + ", ".join(f"{phrase} {fired}/{total}" for phrase, (fired, total) in phrases.items() if fired))


if __name__ == "__main__":
    main()
