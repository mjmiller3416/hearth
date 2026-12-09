#!/usr/bin/env python3
"""Builds the validation_ambient set for the second training stage.

Runs in the training venv (venv-mww).

microWakeWord keeps the checkpoint with the best recall at a low false-accept
rate on validation_ambient. In the first stage that set was 3 hours of
far-field dinner-party speech only, so a checkpoint that fired on clean, close
speech looked as good as one that did not. This set adds about an hour of
LibriSpeech dev-clean (every fifth 5-second piece, all 40 readers), which is
in neither the training data nor the test sets.

RAM is why it is not bigger: the whole set is held as float32 windows during
every validation round (see 05_make_validation_subset.py).

Output: $WORK/features/ambient_mixed/validation_ambient/{chime6_dev_eval_45min,librispeech_dev_clean_1h}_mmap
        $WORK/features/ambient_mixed/testing_ambient -> the untouched DiPCo set
"""

import os
import shutil
from pathlib import Path

from mmap_ninja.ragged import RaggedMmap

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
CHIME = WORK / "features" / "ambient_small" / "validation_ambient" / "chime6_dev_eval_45min_mmap"
DEV_CLEAN = WORK / "features" / "clean_speech_validation" / "dev_clean_mmap"
DIPCO = WORK / "data" / "negative_datasets" / "dinner_party_eval" / "testing_ambient"
DEST = WORK / "features" / "ambient_mixed"
EVERY = 5


def main() -> None:
    validation = DEST / "validation_ambient"
    if validation.exists():
        shutil.rmtree(validation)
    validation.mkdir(parents=True)
    shutil.copytree(CHIME, validation / CHIME.name)

    source = RaggedMmap(str(DEV_CLEAN))
    out_dir = validation / "librispeech_dev_clean_1h_mmap"

    def pieces():
        for index in range(0, len(source), EVERY):
            yield source[index].copy()

    RaggedMmap.from_generator(out_dir=str(out_dir), sample_generator=pieces(), batch_size=256, verbose=False)

    for mmap_dir in sorted(validation.glob("*_mmap")):
        stored = RaggedMmap(str(mmap_dir))
        hours = sum(stored[i].shape[0] for i in range(len(stored))) * 0.01 / 3600
        print(f"{mmap_dir.name}: {len(stored)} spectrograms, {hours:.2f} h")

    link = DEST / "testing_ambient"
    if not link.exists():
        link.symlink_to(DIPCO, target_is_directory=True)
    print("MIXED_VALIDATION_DONE")


if __name__ == "__main__":
    main()
