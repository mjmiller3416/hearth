#!/usr/bin/env python3
"""Copies the trained model out and writes its ESPHome manifest.

  python 09_export.py --cutoff 0.97 --window 5 --arena 30400 [--dest <folder>]

Writes <dest>/hey_ember.tflite (the quantized streaming model) and
<dest>/hey_ember.json (micro_wake_word model manifest, schema version 2:
https://esphome.io/components/micro_wake_word/#model-json). The default
destination is the folder above this script (ember-bridge/wake-word once the
scripts are copied there); the model is read from $WORK/models/hey_ember_stage2.
Needs only the standard library.
"""

import argparse
import json
import os
import shutil
from pathlib import Path

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
SOURCE = WORK / "models" / "hey_ember_stage2" / "tflite_stream_state_internal_quant" / "stream_state_internal_quant.tflite"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cutoff", type=float, required=True, help="probability_cutoff chosen from 07_evaluate.py")
    parser.add_argument("--window", type=int, required=True, help="sliding_window_size chosen from 07_evaluate.py")
    parser.add_argument("--arena", type=int, default=30400, help="tensor_arena_size in bytes (see 08_check_tflm.py)")
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--dest", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args()

    args.dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(args.source, args.dest / "hey_ember.tflite")

    manifest = {
        "type": "micro",
        "wake_word": "Hey Ember",
        "author": "Hearth",
        "model": "hey_ember.tflite",
        "trained_languages": ["en"],
        "version": 2,
        "micro": {
            "probability_cutoff": args.cutoff,
            "feature_step_size": 10,
            "sliding_window_size": args.window,
            "tensor_arena_size": args.arena,
            "minimum_esphome_version": "2024.7.0",
        },
    }
    with open(args.dest / "hey_ember.json", "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, indent=2)
        handle.write("\n")
    size = (args.dest / "hey_ember.tflite").stat().st_size
    print(f"wrote {args.dest / 'hey_ember.tflite'} ({size} bytes) and hey_ember.json")


if __name__ == "__main__":
    main()
