"""Scan long no-name audio with a trained detector and keep the windows it likes too much
(their features), to train the next one on. Usage: mine.py <weights.npz> <keep_above> <name>..."""
import sys, time
import numpy as np
from faster_whisper import WhisperModel
sys.path.insert(0, "/home/mitchell-local/hearth-wake-training/ear")
from ear_np import logit
W = dict(np.load(sys.argv[1])); W.pop("meta", None); keep_above = float(sys.argv[2])
m = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=5)
N, HOP = 32000, 8000
import os
rng = np.random.default_rng(int(os.environ.get("SEED", "3"))); TAG = os.environ.get("TAG", "")
for name in sys.argv[3:]:
    a = np.load(f"data/mine_{name}.npy", mmap_mode="r")
    ends = np.arange(N, len(a), HOP) + rng.integers(0, HOP, 1)[0]; ends = ends[ends <= len(a)]
    kept, kept_scores, t0 = [], [], time.time(); allscores = np.zeros(len(ends), dtype=np.float32)
    for i in range(0, len(ends), 64):
        wins = [a[e - N : e].astype(np.float32) / 32768.0 for e in ends[i : i + 64]]
        enc = np.asarray(m.encode(np.stack([m.feature_extractor(x)[:, :200] for x in wins])))
        f = enc.reshape(enc.shape[0], 50, 2, enc.shape[2]).mean(2)
        s = np.array([logit(W, x) for x in f]); allscores[i : i + len(s)] = s
        for j in np.nonzero(s > keep_above)[0]: kept.append(f[j].astype(np.float16)); kept_scores.append(s[j])
    np.save(f"data/mined_{TAG}{name}.npy", np.stack(kept) if kept else np.zeros((0, 50, 512), dtype=np.float16))
    print(f"{name}: {len(ends)} looks in {time.time()-t0:.0f}s, kept {len(kept)} above {keep_above}; above 2: {(allscores>2).sum()}, above 3: {(allscores>3).sum()}", flush=True)
