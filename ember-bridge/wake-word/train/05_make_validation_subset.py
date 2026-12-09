#!/usr/bin/env python3
"""Builds a 3-hour validation_ambient set from the 9.7-hour CHiME-6 one.

Runs in the training venv (venv-mww).

Why: during training microWakeWord cuts the whole validation_ambient set into
overlapping windows and holds them in RAM as float32 (and copies them twice).
For the 9.7 hours in dinner_party_eval that peaks above 10 GB, which this
machine cannot spare (training runs under a 10 GB cap). The first 45 minutes
of each of the four CHiME-6 dev/eval tracks is ~1.2 GB as windows.

Only the in-training estimate uses this subset. The numbers in the README come
from streaming the finished model over the FULL sets (07_evaluate.py).

Output: $WORK/features/ambient_small/validation_ambient/chime6_dev_eval_45min_mmap
        $WORK/features/ambient_small/testing_ambient -> the untouched DiPCo set
"""

import os
import shutil
from pathlib import Path

from mmap_ninja.ragged import RaggedMmap

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
SOURCE = WORK / "data" / "negative_datasets" / "dinner_party_eval"
DEST = WORK / "features" / "ambient_small"
FRAMES_PER_TRACK = 45 * 60 * 100  # 45 minutes of 10 ms frames


def main() -> None:
    source = RaggedMmap(str(SOURCE / "validation_ambient" / "chime6_dev_eval_mmap"))
    out_dir = DEST / "validation_ambient" / "chime6_dev_eval_45min_mmap"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.parent.mkdir(parents=True, exist_ok=True)

    def tracks():
        for index in range(len(source)):
            yield source[index][:FRAMES_PER_TRACK].copy()

    RaggedMmap.from_generator(out_dir=str(out_dir), sample_generator=tracks(), batch_size=1, verbose=False)
    subset = RaggedMmap(str(out_dir))
    hours = sum(subset[i].shape[0] for i in range(len(subset))) * 0.01 / 3600
    print(f"validation_ambient subset: {len(subset)} tracks, {hours:.2f} h, dtype {subset[0].dtype}")

    link = DEST / "testing_ambient"
    if not link.exists():
        link.symlink_to(SOURCE / "testing_ambient", target_is_directory=True)
    print("VALIDATION_SUBSET_DONE")


if __name__ == "__main__":
    main()
