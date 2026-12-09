#!/usr/bin/env python3
"""Checks a streaming model against TensorFlow Lite for Microcontrollers.

Runs in its own small venv (venv-tflm: `tflite-micro` + numpy), because the
firmware runs TFLite *Micro*, not the desktop interpreter the training
framework tests with. For every model path given it reports:

  * whether TFLM can load and run it at all (unsupported ops fail here);
  * the smallest tensor arena (bytes) TFLM on this PC accepts, found by
    bisection, each attempt in a child process because a too-small arena
    can abort the interpreter;
  * the input/output tensor details the firmware relies on;
  * the operators the model uses, checked against the list ESPHome's
    micro_wake_word registers (esphome/components/micro_wake_word/
    streaming_model.cpp, register_streaming_ops_). The Python TFLM runtime
    has every operator, the firmware only these twenty.

The arena an ESP32-S3 needs is not identical to a 64-bit PC's, so the number
is only useful next to the same measurement for the stock models, whose
manifests state what works on the device. Pass those as extra arguments:

  python 08_check_tflm.py hey_ember.tflite path/to/hey_jarvis.tflite ...
"""

import subprocess
import sys

# Operators registered by ESPHome's micro_wake_word (dev branch, 2026-12-08).
ESPHOME_OPS = {
    "CALL_ONCE", "VAR_HANDLE", "RESHAPE", "READ_VARIABLE", "STRIDED_SLICE",
    "CONCATENATION", "ASSIGN_VARIABLE", "CONV_2D", "MUL", "ADD", "MEAN",
    "FULLY_CONNECTED", "LOGISTIC", "QUANTIZE", "DEPTHWISE_CONV_2D",
    "AVERAGE_POOL_2D", "MAX_POOL_2D", "PAD", "PACK", "SPLIT_V",
}

CHILD = r"""
import sys
import numpy as np
from tflite_micro.python.tflite_micro import runtime
path, arena = sys.argv[1], int(sys.argv[2])
interpreter = runtime.Interpreter.from_file(path, arena_size=arena)
details = interpreter.get_input_details(0)
shape = details["shape"]
rng = np.random.default_rng(0)
outputs = []
for _ in range(40):
    interpreter.set_input(rng.integers(-128, 127, size=shape, dtype=np.int8), 0)
    interpreter.invoke()
    outputs.append(int(interpreter.get_output(0).flatten()[0]))
print("OK", list(shape), str(details["dtype"]), interpreter.get_output_details(0)["dtype"], outputs[-5:])
"""


def runs_with_arena(path: str, arena: int):
    """Loads the model with the given arena in a child process.

    Returns:
        (worked, first line of output).
    """
    result = subprocess.run(
        [sys.executable, "-I", "-c", CHILD, path, str(arena)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    line = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    return result.returncode == 0 and line.startswith("OK"), line


def smallest_arena(path: str) -> int:
    """Bisects the smallest arena size (to 16 bytes) that loads and runs."""
    low, high = 1024, 1 << 20
    worked, _ = runs_with_arena(path, high)
    if not worked:
        raise SystemExit(f"{path}: TFLM cannot run this model even with a {high}-byte arena")
    while high - low > 16:
        middle = (low + high) // 2
        if runs_with_arena(path, middle)[0]:
            high = middle
        else:
            low = middle
    return high


def operators(path: str) -> list:
    """Names of the builtin operators the model file uses."""
    from tflite_micro.tensorflow.lite.micro.python import schema_py_generated as schema

    with open(path, "rb") as handle:
        model = schema.ModelT.InitFromPackedBuf(handle.read(), 0)
    names = {value: name for name, value in vars(schema.BuiltinOperator).items() if not name.startswith("_")}
    used = set()
    for subgraph in model.subgraphs:
        for operator in subgraph.operators:
            code = model.operatorCodes[operator.opcodeIndex]
            used.add(names[max(code.builtinCode, code.deprecatedBuiltinCode)])
    return sorted(used)


def main() -> None:
    paths = sys.argv[1:]
    if not paths:
        raise SystemExit(__doc__)
    for path in paths:
        arena = smallest_arena(path)
        _, line = runs_with_arena(path, arena)
        used = operators(path)
        missing = sorted(set(used) - ESPHOME_OPS)
        verdict = "all registered by ESPHome" if not missing else f"NOT registered by ESPHome: {missing}"
        print(
            f"{path}\n  smallest arena on this PC: {arena} bytes\n  {line}\n  operators ({verdict}): {', '.join(used)}",
            flush=True,
        )


if __name__ == "__main__":
    main()
