#!/usr/bin/env python3
"""Makes a false-accept test set from LibriSpeech test-clean (5.4 h, 40 readers).

Runs in the training venv (venv-mww). Each reader's utterances are joined into
one long track and run through the same microfrontend the device uses (10 ms
step). The result is stored like the other ambient sets, so 07_evaluate.py can
stream the model over it.

This audio is in none of the training data (the "speech" negatives are VOiCES,
i.e. other LibriSpeech readers replayed in rooms). It is clean, close-miked
read speech: a different condition from the far-field dinner-party sets.

Output: $WORK/features/librispeech_test_clean/testing_ambient/test_clean_mmap
"""

import os
import shutil
from pathlib import Path

import numpy as np
import soundfile as sf
from mmap_ninja.ragged import RaggedMmap

from microwakeword.audio.audio_utils import generate_features_for_clip

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
SOURCE = WORK / "data" / "librispeech" / "LibriSpeech" / "test-clean"
DEST = WORK / "features" / "librispeech_test_clean" / "testing_ambient" / "test_clean_mmap"
FEATURE_SCALE = 0.0390625


def tracks():
    """Yields one uint16 spectrogram per reader."""
    for speaker_dir in sorted(p for p in SOURCE.iterdir() if p.is_dir()):
        pieces = []
        for flac in sorted(speaker_dir.glob("**/*.flac")):
            audio, rate = sf.read(str(flac), dtype="int16")
            assert rate == 16000 and audio.ndim == 1
            pieces.append(audio)
        audio = np.concatenate(pieces)
        spectrogram = generate_features_for_clip(audio, step_ms=10)
        print(f"reader {speaker_dir.name}: {audio.shape[0] / 16000 / 60:.1f} min", flush=True)
        yield np.round(spectrogram / FEATURE_SCALE).astype(np.uint16)


def main() -> None:
    if DEST.exists():
        shutil.rmtree(DEST)
    DEST.parent.mkdir(parents=True, exist_ok=True)
    RaggedMmap.from_generator(out_dir=str(DEST), sample_generator=tracks(), batch_size=1, verbose=False)
    stored = RaggedMmap(str(DEST))
    hours = sum(stored[i].shape[0] for i in range(len(stored))) * 0.01 / 3600
    print(f"LIBRISPEECH_FEATURES_DONE {len(stored)} tracks, {hours:.2f} h")


if __name__ == "__main__":
    main()
