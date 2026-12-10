#!/usr/bin/env python3
"""Generates a second held-out set with a DIFFERENT speech engine (Kokoro).

Everything the model is trained on comes from Piper (VITS). The microWakeWord
notebook warns that testing on clips "generated the same way can make the
model benchmark better than it performs" and suggests another TTS engine.
Kokoro-82M (StyleTTS2 family, ONNX, CPU) is that other engine here: every
English voice it ships says the wake phrase and the primary near-misses at
three speeds.

Runs in its own venv (venv-kokoro: `kokoro-onnx` + soundfile), CPU only:

  uv venv --python 3.11 venv-kokoro && uv pip install --python venv-kokoro/bin/python kokoro-onnx soundfile
  wget -P data/kokoro https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
  wget -P data/kokoro https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
  python 03b_generate_kokoro.py            # every English voice
  python 03b_generate_kokoro.py --voices af_heart,bm_george --out /tmp/try
  python 03b_generate_kokoro.py --reference   # "hey jarvis", to score the stock model the same way

Output: $WORK/samples/heldout_kokoro/{positive,hard_negative}/*.wav and
manifest.tsv, the same layout 07_evaluate.py reads for the Piper held-out set.
These clips are never used for training.
"""

import argparse
import json
import os
from pathlib import Path

import onnxruntime
import soundfile as sf
from kokoro_onnx import Kokoro

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
HERE = Path(__file__).resolve().parent
MODEL_DIR = WORK / "data" / "kokoro"
OUT = WORK / "samples" / "heldout_kokoro"
SPEEDS = (0.85, 1.0, 1.15)
THREADS = int(os.environ.get("KOKORO_THREADS", "4"))
# American and British English voices: a(merican)/b(ritish) + f(emale)/m(ale).
ENGLISH_PREFIXES = {"af_": "en-us", "am_": "en-us", "bf_": "en-gb", "bm_": "en-gb"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--voices", default=None, help="comma-separated voice names (default: all English voices)")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--reference", action="store_true",
                        help="say the stock model's phrase (phrases-<WAKE_ID>.json reference_positive) instead: the yardstick set")
    args = parser.parse_args()
    out = args.out or (WORK / "samples" / "heldout_kokoro_reference" if args.reference else OUT)

    import wakeword  # beside this script: phrases-<WAKE_ID>.json

    phrases = wakeword.phrases()
    # onnxruntime takes every core and pins its own threads (taskset does not
    # hold it back), so the thread count is set here. The machine is shared.
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    options.inter_op_num_threads = 1
    session = onnxruntime.InferenceSession(
        str(MODEL_DIR / "kokoro-v1.0.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
    )
    kokoro = Kokoro.from_session(session, str(MODEL_DIR / "voices-v1.0.bin"))
    voices = [v for v in sorted(kokoro.get_voices()) if v[:3] in ENGLISH_PREFIXES]
    if args.voices:
        voices = [v for v in voices if v in args.voices.split(",")]

    (out / "positive").mkdir(parents=True, exist_ok=True)
    (out / "hard_negative").mkdir(parents=True, exist_ok=True)
    count = 0
    with open(out / "manifest.tsv", "w", encoding="utf-8") as manifest:
        manifest.write("file\tvoice\tphrase\tlength_scale\tnoise_scale\n")
        for voice in voices:
            language = ENGLISH_PREFIXES[voice[:3]]
            if args.reference:
                groups = (("positive", phrases["reference_positive"]),)
            else:
                groups = (("positive", phrases["positive"]), ("hard_negative", phrases["hard_negative_primary"]))
            for group, texts in groups:
                for text_index, text in enumerate(texts):
                    for speed_index, speed in enumerate(SPEEDS):
                        samples, sample_rate = kokoro.create(text, voice=voice, speed=speed, lang=language)
                        if samples.shape[0] < sample_rate // 10:
                            continue  # nothing audible came out
                        name = f"{group}/kokoro_{voice}__p{text_index:02d}__s{speed_index}.wav"
                        sf.write(str(out / name), samples, sample_rate, subtype="PCM_16")
                        # "length_scale" column holds 1/speed so the manifest reads like the Piper one
                        manifest.write(f"{name}\tkokoro_{voice}\t{text}\t{1 / speed:.2f}\t-\n")
                        count += 1
            print(f"{voice}: {count} clips so far", flush=True)
    print(f"GENERATION_DONE {count} Kokoro clips from {len(voices)} voices in {out}", flush=True)


if __name__ == "__main__":
    main()
