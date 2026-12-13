"""Score the puck's own wake word model (penelope.tflite) on the real-voice test set."""
import collections, importlib.util, os, sys
from multiprocessing import Pool
from pathlib import Path
import numpy as np, soundfile as sf

TRAIN = Path.home() / "hearth-wake-training/train"
MODEL = Path("/mnt/d/Dev/hearth/ember-bridge/wake-word/penelope.tflite")
WINDOW = 5

def peak(path):
    spec = importlib.util.spec_from_file_location("evaluate", TRAIN / "07_evaluate.py")
    ev = importlib.util.module_from_spec(spec); spec.loader.exec_module(ev)
    a, sr = sf.read(path, dtype="int16")
    probs = ev.Streamer(MODEL).clip_probabilities(a)
    if len(probs) < WINDOW: return 0.0
    return float(np.convolve(probs, np.ones(WINDOW) / WINDOW, mode="valid").max())

if __name__ == "__main__":
    rows = [l.split("\t") for l in open(sys.argv[1] + "/manifest.tsv").read().splitlines()]
    with Pool(16) as pool:
        peaks = pool.map(peak, [r[2] for r in rows], chunksize=8)
    np.save(sys.argv[1] + "/mww_peaks.npy", np.array(peaks))
    for cutoff in (0.97, 0.93, 0.85, 0.7, 0.5):
        cut = int(cutoff * 255) / 255.0
        by = collections.defaultdict(lambda: [0, 0])
        for r, p in zip(rows, peaks):
            by[(r[0], r[1])][0] += p > cut; by[(r[0], r[1])][1] += 1
        print(f"cutoff {cutoff}")
        for key in sorted(by):
            f, n = by[key]
            print(f"   {key[0]} {key[1]:<18} fired {f:>3}/{n}  ({100*f/n:.0f}%)")
