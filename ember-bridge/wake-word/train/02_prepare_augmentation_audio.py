#!/usr/bin/env python3
"""Turns the downloaded augmentation audio into 16 kHz mono 16-bit WAV files.

Runs in the training venv (venv-mww). It does what the microWakeWord training
notebook does for the same three sources, with a worker pool and without
keeping the originals:

  data/audioset/audio/**/*.flac   -> data/audioset_16k/*.wav   (background noise)
  data/fma/**/*.mp3               -> data/fma_16k/*.wav        (background music)
  MIT environmental impulse responses (Hugging Face
  davidscripka/MIT_environmental_impulse_responses) -> data/mit_rirs/*.wav

  python 02_prepare_augmentation_audio.py [--keep-source] [--workers 6]

Originals are deleted once converted (unless --keep-source) because the
working folder has a disk budget. Re-runnable: converted files are skipped.
"""

import argparse
import os
from multiprocessing import Pool
from pathlib import Path

import numpy as np

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
DATA = WORK / "data"
TARGET_RATE = 16000


def convert_one(job) -> str:
    """Decodes one audio file, mixes to mono, resamples to 16 kHz and writes
    a 16-bit PCM WAV. Returns a one-word status.

    Args:
        job: (source path, destination path, delete source afterwards).
    """
    import librosa
    import soundfile as sf
    from scipy.io import wavfile

    source, dest, delete_source = job
    if not os.path.exists(dest):
        try:
            audio, rate = sf.read(source, dtype="float32", always_2d=True)
        except Exception:  # an unreadable/corrupt file: leave it out
            return "bad"
        audio = audio.mean(axis=1)
        if audio.shape[0] < rate:  # under one second: useless as background
            if delete_source:
                os.remove(source)
            return "short"
        if rate != TARGET_RATE:
            audio = librosa.resample(audio, orig_sr=rate, target_sr=TARGET_RATE, res_type="soxr_hq")
        tmp = dest + ".tmp"
        wavfile.write(tmp, TARGET_RATE, (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16))
        os.replace(tmp, dest)
    if delete_source and os.path.exists(source):
        os.remove(source)
    return "ok"


def convert_tree(source_dir: Path, pattern: str, dest_dir: Path, workers: int, delete_source: bool) -> None:
    """Converts every file matching pattern under source_dir into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    sources = sorted(source_dir.glob(pattern))
    jobs = [(str(s), str(dest_dir / (s.stem + ".wav")), delete_source) for s in sources]
    counts = {}
    with Pool(workers) as pool:
        for index, status in enumerate(pool.imap_unordered(convert_one, jobs, chunksize=16)):
            counts[status] = counts.get(status, 0) + 1
            if index % 500 == 0:
                print(f"{dest_dir.name}: {index}/{len(jobs)}", flush=True)
    print(f"{dest_dir.name}: {counts} -> {len(list(dest_dir.glob('*.wav')))} wav files", flush=True)


def fetch_rirs(dest_dir: Path) -> None:
    """Saves the MIT impulse responses as 16-bit WAVs (the notebook's code)."""
    if dest_dir.exists() and len(list(dest_dir.glob("*.wav"))) >= 270:
        print("mit_rirs: already present", flush=True)
        return
    import datasets
    from scipy.io import wavfile

    dest_dir.mkdir(parents=True, exist_ok=True)
    rir_dataset = datasets.load_dataset(
        "davidscripka/MIT_environmental_impulse_responses", split="train", streaming=True
    )
    count = 0
    for row in rir_dataset:
        name = row["audio"]["path"].split("/")[-1]
        wavfile.write(str(dest_dir / name), TARGET_RATE, (row["audio"]["array"] * 32767).astype(np.int16))
        count += 1
    print(f"mit_rirs: {count} impulse responses", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--keep-source", action="store_true")
    parser.add_argument("--only", choices=("audioset", "fma", "rirs"), default=None)
    args = parser.parse_args()
    delete_source = not args.keep_source

    if args.only in (None, "rirs"):
        fetch_rirs(DATA / "mit_rirs")
    if args.only in (None, "audioset"):
        convert_tree(DATA / "audioset", "**/*.flac", DATA / "audioset_16k", args.workers, delete_source)
    if args.only in (None, "fma"):
        convert_tree(DATA / "fma", "**/*.mp3", DATA / "fma_16k", args.workers, delete_source)
    print("AUGMENTATION_AUDIO_DONE", flush=True)


if __name__ == "__main__":
    main()
