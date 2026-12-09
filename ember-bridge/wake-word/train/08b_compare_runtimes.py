#!/usr/bin/env python3
"""Checks that TensorFlow Lite Micro agrees with the desktop interpreter.

Every number in the README was measured with the desktop TensorFlow Lite
interpreter (LiteRT), which is what microWakeWord's streaming class uses. The
firmware runs TensorFlow Lite MICRO. This feeds both the same int8 feature
frames (the wake-phrase and near-miss test splits, DiPCo and LibriSpeech
test-clean) and compares

  * the uint8 outputs one by one. They are NOT all identical: quantized
    kernels round differently from one implementation to the next (the desktop
    interpreter with and without its XNNPACK delegate differs by as much);
  * what matters: how many clips fire and how many false accepts there are at
    the chosen sliding window and cutoff under each runtime.

It says nothing about the ESP32-S3's optimized kernels (esp-nn), which are a
third implementation; it shows how much a change of kernels moves the results.

Runs in the training venv and calls the venv-tflm Python for the Micro half:

  venv-mww/bin/python 08b_compare_runtimes.py --window 5 --cutoff 0.97 [--model path.tflite]
"""

import argparse
import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
HERE = Path(__file__).resolve().parent

MICRO = r"""
import sys
import numpy as np
from tflite_micro.python.tflite_micro import runtime
model_path, frames_path, out_path = sys.argv[1:4]
data = np.load(frames_path)
outputs = {}
for key in data.files:
    interpreter = runtime.Interpreter.from_file(model_path, arena_size=60000)  # fresh state per track
    frames = data[key]
    values = np.zeros(frames.shape[0], dtype=np.uint8)
    for index in range(frames.shape[0]):
        interpreter.set_input(frames[index : index + 1], 0)
        interpreter.invoke()
        values[index] = interpreter.get_output(0).flatten()[0]
    outputs[key] = values
np.savez(out_path, **outputs)
"""


def load_evaluate():
    """Imports 07_evaluate.py (its name is not a valid module name)."""
    spec = importlib.util.spec_from_file_location("evaluate", HERE / "07_evaluate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> None:
    evaluate = load_evaluate()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", type=Path, default=evaluate.DEFAULT_MODEL)
    parser.add_argument("--window", type=int, required=True)
    parser.add_argument("--cutoff", type=float, required=True)
    args = parser.parse_args()

    from ai_edge_litert.interpreter import Interpreter

    sources = (
        ("wake", WORK / "features/positive_eval/testing"),
        ("nearmiss", WORK / "features/hardneg_eval/testing"),
        ("dipco", WORK / "data/negative_datasets/dinner_party_eval/testing_ambient"),
        ("librispeech", WORK / "features/librispeech_test_clean/testing_ambient"),
    )
    spectrograms = {}
    for label, directory in sources:
        for index, (_, spectrogram) in enumerate(evaluate.load_mmaps(directory)):
            spectrograms[f"{label}_{index}"] = spectrogram

    probe = Interpreter(model_path=str(args.model))
    details = probe.get_input_details()[0]
    scale, zero_point = details["quantization"]
    stride = int(details["shape"][1])

    frames, desktop = {}, {}
    for key, spectrogram in spectrograms.items():
        # same quantization as microwakeword.inference.Model.quantize_input_data
        features = spectrogram.astype(np.float32) * 0.0390625
        quantized = (features / scale + zero_point).astype(np.int8)
        steps = quantized.shape[0] // stride
        chunks = quantized[: steps * stride].reshape(steps, stride, quantized.shape[1])
        frames[key] = chunks
        interpreter = Interpreter(model_path=str(args.model))  # fresh state per track
        interpreter.allocate_tensors()
        input_index = interpreter.get_input_details()[0]["index"]
        output_index = interpreter.get_output_details()[0]["index"]
        values = np.zeros(steps, dtype=np.uint8)
        for index in range(steps):
            interpreter.set_tensor(input_index, chunks[index : index + 1])
            interpreter.invoke()
            values[index] = interpreter.get_tensor(output_index).flatten()[0]
        desktop[key] = values

    with tempfile.TemporaryDirectory() as scratch:
        frames_path, out_path = Path(scratch) / "frames.npz", Path(scratch) / "micro.npz"
        np.savez(frames_path, **frames)
        subprocess.run(
            [str(WORK / "venv-tflm" / "bin" / "python"), "-I", "-c", MICRO, str(args.model), str(frames_path), str(out_path)],
            check=True,
        )
        micro = dict(np.load(out_path))

    total = sum(v.shape[0] for v in desktop.values())
    differences = np.concatenate([np.abs(desktop[k].astype(int) - micro[k].astype(int)) for k in desktop])
    print(
        f"{total} inferences: {int((differences > 0).sum())} outputs differ "
        f"({100 * (differences > 0).mean():.2f} %), largest difference {int(differences.max())} of 255"
    )

    def fired(outputs: dict, label: str) -> int:
        """Clips of one kind whose moving average crosses the cutoff."""
        count = 0
        for key, values in outputs.items():
            if key.startswith(label + "_"):
                usable = values[evaluate.SKIP_PROBABILITIES :] / 255.0
                average = evaluate.moving_average(usable, args.window)
                count += bool(average.shape[0]) and bool(average.max() > evaluate.firmware_cutoff(args.cutoff))
        return count

    def accepts(outputs: dict, label: str) -> int:
        """False accepts on the tracks of one ambient set."""
        return sum(
            evaluate.count_accepts(values / 255.0, args.window, args.cutoff)
            for key, values in outputs.items()
            if key.startswith(label + "_")
        )

    print(f"at sliding window {args.window}, cutoff {args.cutoff}:        desktop   micro")
    for label, kind in (("wake", "clips fired"), ("nearmiss", "clips fired")):
        clips = sum(key.startswith(label + "_") for key in desktop)
        print(f"  {label:<12} {kind} of {clips:<5}       {fired(desktop, label):>7} {fired(micro, label):>7}")
    for label in ("dipco", "librispeech"):
        print(f"  {label:<12} false accepts            {accepts(desktop, label):>7} {accepts(micro, label):>7}")


if __name__ == "__main__":
    main()
