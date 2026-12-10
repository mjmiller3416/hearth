#!/usr/bin/env python3
"""Says WHAT was being said when the model fired on LibriSpeech test-clean.

A false-accept rate alone does not say whether the model is fooled by words
that sound like the wake phrase ("antelope", "penny") or by speech in
general. LibriSpeech comes with transcripts, so each false accept can be
placed in its utterance. There is no word alignment: the words shown are the
ones around the same fraction of the way through the utterance, which is
close enough to see the pattern.

Runs in the training venv (venv-mww) AFTER 07_evaluate.py, whose cached
per-track probabilities it reads (<model dir>/eval_cache):

  python 07b_false_accept_words.py --window 5 --cutoff 0.97
"""

import argparse
import importlib.util
import os
from collections import Counter
from pathlib import Path

import numpy as np
import soundfile as sf

import wakeword  # beside this script

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
SOURCE = WORK / "data" / "librispeech" / "LibriSpeech" / "test-clean"
CONTEXT_WORDS = 4  # words shown on each side of the estimated position
# Substrings that make a word a likely sound-alike of the wake word (phrases-<WAKE_ID>.json).
SOUND_ALIKES = tuple(wakeword.phrases()["sound_alikes"])


def load_evaluate():
    """Imports 07_evaluate.py (its name is not a valid module name)."""
    spec = importlib.util.spec_from_file_location("evaluate", Path(__file__).with_name("07_evaluate.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reader_utterances(reader_dir: Path) -> list:
    """(start_s, end_s, words) for every utterance of one reader, in track order."""
    transcripts = {}
    for trans in reader_dir.glob("**/*.trans.txt"):
        with open(trans, "r", encoding="utf-8") as handle:
            for line in handle:
                utterance_id, _, text = line.strip().partition(" ")
                transcripts[utterance_id] = text.lower().split()
    utterances, start = [], 0.0
    # same order as 05b_make_librispeech_features.py joined them
    for flac in sorted(reader_dir.glob("**/*.flac")):
        duration = sf.info(str(flac)).frames / 16000.0
        utterances.append((start, start + duration, transcripts.get(flac.stem, [])))
        start += duration
    return utterances


def accept_times(evaluate, probabilities: np.ndarray, window: int, cutoff: float) -> list:
    """Seconds into the track of every detection, counted as 07_evaluate.py counts them."""
    above = np.flatnonzero(evaluate.moving_average(probabilities, window) > evaluate.firmware_cutoff(cutoff))
    times, next_allowed = [], evaluate.COOLDOWN_PROBABILITIES
    for index in above:
        if index >= next_allowed:
            times.append((index + window) * evaluate.STRIDE * evaluate.STEP_S)
            next_allowed = index + evaluate.COOLDOWN_PROBABILITIES
    return times


def main() -> None:
    evaluate = load_evaluate()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", type=Path, default=evaluate.DEFAULT_MODEL)
    parser.add_argument("--window", type=int, required=True)
    parser.add_argument("--cutoff", type=float, required=True)
    args = parser.parse_args()

    cache_dir = args.model.parent / "eval_cache"
    readers = sorted(p for p in SOURCE.iterdir() if p.is_dir())
    total, with_sound_alike, nearby = 0, 0, Counter()
    for index, reader_dir in enumerate(readers):
        cache = cache_dir / f"librispeech_test_clean__test_clean_mmap_{index}.npy"
        probabilities = np.load(cache)
        utterances = reader_utterances(reader_dir)
        for time_s in accept_times(evaluate, probabilities, args.window, args.cutoff):
            total += 1
            # the phrase ends at about the detection; look a little earlier
            spoken_at = max(time_s - 0.3, 0.0)
            start, end, words = next((u for u in utterances if u[0] <= spoken_at < u[1]), utterances[-1])
            if not words:
                continue
            position = int((spoken_at - start) / max(end - start, 0.01) * len(words))
            context = words[max(position - CONTEXT_WORDS, 0) : position + CONTEXT_WORDS + 1]
            hits = [w for w in context if any(s in w for s in SOUND_ALIKES)]
            with_sound_alike += bool(hits)
            nearby.update(hits)
            marker = "*" if hits else " "
            print(f"{marker} reader {reader_dir.name} at {time_s:7.1f} s: ... {' '.join(context)} ...")
    print(
        f"\n{total} false accepts at window {args.window}, cutoff {args.cutoff}; "
        f"{with_sound_alike} have a sound-alike word within {CONTEXT_WORDS} words: {dict(nearby)}"
    )


if __name__ == "__main__":
    main()
