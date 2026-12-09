#!/usr/bin/env python3
"""Augments generated clips and stores their spectrogram features.

Runs in the training venv (venv-mww), one process per shard folder so several
can run side by side:

  python 04_make_features.py positive      --shard 0 --reps 4
  python 04_make_features.py hard_negative --shard 0 --reps 3

It is the microWakeWord notebook's augmentation cell (same Clips split, same
Augmentation settings, same 3.2 s clip with the phrase 0.2 s before the end,
10 ms feature step), with two storage changes that do not change what the
model is trained on:

  * Features are stored as uint16 (value / 0.0390625), the same unscaled form
    as the pre-generated negative sets; microWakeWord rescales uint16 on load.
    The frontend's output is an exact multiple of that step, so it is lossless.
  * The notebook writes every training clip 10 times, each shifted one frame
    ("slide_frames=10"), which is ~16 kB x 10 per clip. Here the TRAINING set
    keeps one copy holding the last SPECTROGRAM_LENGTH + 9 frames and the
    training config reads it with truncation_strategy "fixed_right_cutoff" and
    fixed_right_cutoffs 0..9, which picks one of the same ten windows at
    random. The validation set still stores the ten shifted copies (trimmed to
    the frames the model reads) and the testing set the whole spectrogram.

Output (under $WORK/features):
  <kind>_train/training/shard_XX_mmap
  <kind>_eval/validation/shard_XX_mmap
  <kind>_eval/testing/shard_XX_mmap
"""

import argparse
import os
import random
import shutil
from pathlib import Path

import numpy as np

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
DATA = WORK / "data"

# Frames the mixednet model reads for clip_duration_ms=1500, stride 3 and the
# kernel sizes in 06_train.sh (printed by microwakeword as spectrogram_length).
SPECTROGRAM_LENGTH = 204
SLIDE_FRAMES = 10
FEATURE_SCALE = 0.0390625  # microWakeWord's uint16 -> float factor

KIND_PREFIX = {"positive": "positive", "hard_negative": "hardneg"}


def to_uint16(spectrogram: np.ndarray) -> np.ndarray:
    """Converts scaled float features back to the frontend's integer output."""
    return np.round(spectrogram / FEATURE_SCALE).astype(np.uint16)


def build_augmenter():
    """The notebook's augmentation settings, unchanged."""
    from microwakeword.audio.augmentation import Augmentation

    return Augmentation(
        augmentation_duration_s=3.2,
        augmentation_probabilities={
            "SevenBandParametricEQ": 0.1,
            "TanhDistortion": 0.1,
            "PitchShift": 0.1,
            "BandStopFilter": 0.1,
            "AddColorNoise": 0.1,
            "AddBackgroundNoise": 0.75,
            "Gain": 1.0,
            "RIR": 0.5,
        },
        impulse_paths=[str(DATA / "mit_rirs")],
        background_paths=[str(DATA / "fma_16k"), str(DATA / "audioset_16k")],
        background_min_snr_db=-5,
        background_max_snr_db=10,
        min_jitter_s=0.195,
        max_jitter_s=0.205,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", choices=tuple(KIND_PREFIX))
    parser.add_argument("--shard", type=int, required=True)
    parser.add_argument("--reps", type=int, default=2, help="augmented copies of every training clip")
    parser.add_argument("--samples", type=Path, default=None, help="default: $WORK/samples/<kind>")
    parser.add_argument("--features", type=Path, default=WORK / "features")
    parser.add_argument("--limit", type=int, default=None, help="only this many clips (for a quick test)")
    args = parser.parse_args()

    from mmap_ninja.ragged import RaggedMmap
    from microwakeword.audio.clips import Clips
    from microwakeword.audio.spectrograms import SpectrogramGeneration

    random.seed(1000 + args.shard)
    np.random.seed(1000 + args.shard)

    shard_name = f"shard_{args.shard:02d}"
    samples_dir = (args.samples or (WORK / "samples" / args.kind)) / shard_name
    prefix = KIND_PREFIX[args.kind]

    clips = Clips(
        input_directory=str(samples_dir),
        file_pattern="*.wav",
        max_clip_duration_s=None,
        remove_silence=False,
        random_split_seed=10,
        split_count=0.1,
    )
    if args.limit:
        for split in ("train", "validation", "test"):
            subset = clips.split_clips[split]
            clips.split_clips[split] = subset.select(range(min(args.limit, len(subset))))
    print({split: len(clips.split_clips[split]) for split in ("train", "validation", "test")}, flush=True)

    augmenter = build_augmenter()
    full = SpectrogramGeneration(clips=clips, augmenter=augmenter, slide_frames=None, step_ms=10)
    slid = SpectrogramGeneration(clips=clips, augmenter=augmenter, slide_frames=SLIDE_FRAMES, step_ms=10)

    def training_features():
        """One spectrogram per augmented clip: its last LENGTH + 9 frames."""
        keep = SPECTROGRAM_LENGTH + SLIDE_FRAMES - 1
        for spectrogram in full.spectrogram_generator(split="train", repeat=args.reps):
            yield to_uint16(spectrogram[-keep:])

    def validation_features():
        """Ten one-frame-shifted copies per clip, trimmed to what the model reads."""
        for spectrogram in slid.spectrogram_generator(split="validation", repeat=1):
            yield to_uint16(spectrogram[-SPECTROGRAM_LENGTH:])

    def testing_features():
        """The whole 3.2 s spectrogram, for the streaming test."""
        for spectrogram in full.spectrogram_generator(split="test", repeat=1):
            yield to_uint16(spectrogram)

    jobs = (
        (args.features / f"{prefix}_train" / "training", training_features),
        (args.features / f"{prefix}_eval" / "validation", validation_features),
        (args.features / f"{prefix}_eval" / "testing", testing_features),
    )
    for parent, generator in jobs:
        parent.mkdir(parents=True, exist_ok=True)
        out_dir = parent / f"{shard_name}_mmap"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        RaggedMmap.from_generator(
            out_dir=str(out_dir),
            sample_generator=generator(),
            batch_size=100,
            verbose=False,
        )
        print(f"wrote {out_dir} ({len(RaggedMmap(str(out_dir)))} spectrograms)", flush=True)
    print(f"FEATURES_DONE {args.kind} {shard_name}", flush=True)


if __name__ == "__main__":
    main()
