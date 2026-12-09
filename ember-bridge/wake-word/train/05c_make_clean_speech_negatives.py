#!/usr/bin/env python3
"""Makes an extra NEGATIVE training set from clean, close-miked read speech.

Why: the pre-generated negatives are far-field (VOiCES, CHiME-6) or not speech
at all. The first evaluation showed the model firing far more often on clean
read speech (LibriSpeech test-clean) than on the far-field sets, and not on
sound-alike words (07b_false_accept_words.py). A podcast or an audiobook
playing near the puck is that condition, so the model needs to have heard it.

Reads a LibriSpeech .tar.gz from standard input and never stores the audio:
each chapter is decoded, run through the device's microfrontend (10 ms step)
and cut into 5-second spectrograms, the layout of the stock negative sets.

  wget -q -O - https://www.openslr.org/resources/12/dev-other.tar.gz \
    | python 05c_make_clean_speech_negatives.py --name dev_other
  wget -q -O - https://www.openslr.org/resources/12/train-clean-100.tar.gz \
    | python 05c_make_clean_speech_negatives.py --name train_clean_100 --max-hours 40

  wget -q -O - https://www.openslr.org/resources/12/dev-clean.tar.gz \
    | python 05c_make_clean_speech_negatives.py --name dev_clean --validation

LibriSpeech test-clean is NOT used here: it stays the unseen test set.
dev-clean is made with --validation: it is kept out of training and part of
it joins the validation set (05d_make_mixed_validation.py).

Output: $WORK/features/clean_speech/training/<name>_mmap
        $WORK/features/clean_speech_validation/<name>_mmap   (--validation)
"""

import argparse
import io
import os
import shutil
import sys
import tarfile
from pathlib import Path

import numpy as np
import soundfile as sf
from mmap_ninja.ragged import RaggedMmap

from microwakeword.audio.audio_utils import generate_features_for_clip

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
DEST = WORK / "features" / "clean_speech" / "training"
VALIDATION_DEST = WORK / "features" / "clean_speech_validation"
FEATURE_SCALE = 0.0390625
CHUNK_FRAMES = 500  # 5 s, the same as the stock negative sets


def chapters(stream, max_hours: float):
    """Yields (chapter key, int16 audio) for each reader/chapter folder in the tar stream."""
    seconds = 0.0
    key, pieces = None, []
    with tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith(".flac"):
                continue
            # LibriSpeech/<subset>/<reader>/<chapter>/<reader>-<chapter>-<n>.flac
            member_key = "/".join(member.name.split("/")[-3:-1])
            if key is not None and member_key != key:
                yield key, np.concatenate(pieces)
                pieces = []
                if seconds / 3600.0 >= max_hours:
                    return
            key = member_key
            audio, rate = sf.read(io.BytesIO(archive.extractfile(member).read()), dtype="int16")
            assert rate == 16000 and audio.ndim == 1
            pieces.append(audio)
            seconds += audio.shape[0] / 16000.0
    if pieces:
        yield key, np.concatenate(pieces)


def chunks(stream, max_hours: float, totals: dict):
    """Yields uint16 spectrograms of CHUNK_FRAMES frames."""
    for key, audio in chapters(stream, max_hours):
        spectrogram = np.round(generate_features_for_clip(audio, step_ms=10) / FEATURE_SCALE).astype(np.uint16)
        whole = spectrogram.shape[0] // CHUNK_FRAMES
        for index in range(whole):
            yield spectrogram[index * CHUNK_FRAMES : (index + 1) * CHUNK_FRAMES]
        totals["chapters"] += 1
        totals["readers"].add(key.split("/")[0])
        totals["chunks"] += whole
        if totals["chapters"] % 25 == 0:
            hours = totals["chunks"] * CHUNK_FRAMES * 0.01 / 3600
            print(f"{totals['chapters']} chapters, {len(totals['readers'])} readers, {hours:.1f} h", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, help="name of the set, e.g. dev_clean")
    parser.add_argument("--max-hours", type=float, default=1e9, help="stop after about this much audio")
    parser.add_argument("--validation", action="store_true", help="store outside the training set")
    args = parser.parse_args()

    dest = VALIDATION_DEST if args.validation else DEST
    out_dir = dest / f"{args.name}_mmap"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    totals = {"chapters": 0, "readers": set(), "chunks": 0}
    RaggedMmap.from_generator(
        out_dir=str(out_dir),
        sample_generator=chunks(sys.stdin.buffer, args.max_hours, totals),
        batch_size=512,
        verbose=False,
    )
    hours = totals["chunks"] * CHUNK_FRAMES * 0.01 / 3600
    print(
        f"CLEAN_SPEECH_DONE {args.name}: {totals['chunks']} spectrograms, {hours:.2f} h, "
        f"{len(totals['readers'])} readers, {totals['chapters']} chapters",
        flush=True,
    )


if __name__ == "__main__":
    main()
