"""Which wake word this recipe is building, shared by every script in this folder.

WAKE_ID (environment, default "penelope") picks the phrase lists
(phrases-<WAKE_ID>.json beside this file), the model folders under $WORK/models
(<WAKE_ID> for the first training stage, <WAKE_ID>_stage2 for the second) and
the exported file names (<WAKE_ID>.tflite, <WAKE_ID>.json). Standard library
only: it is imported from every venv and from the system python.
"""

import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
WAKE_ID = os.environ.get("WAKE_ID", "penelope")
STAGE1 = WORK / "models" / WAKE_ID
STAGE2 = WORK / "models" / f"{WAKE_ID}_stage2"
STAGE2_TFLITE = STAGE2 / "tflite_stream_state_internal_quant" / "stream_state_internal_quant.tflite"


def phrases() -> dict:
    """The phrase lists for WAKE_ID (positive, hard negatives, reference, wake_word, sound_alikes)."""
    with open(HERE / f"phrases-{WAKE_ID}.json", "r", encoding="utf-8") as handle:
        return json.load(handle)


def display_name() -> str:
    """The wake word as people write it ("Penelope"), for the manifest and printouts."""
    return phrases()["wake_word"]
