"""Run the detector over long audio with no name in it, as the bridge would (a look every HOP),
and count how often it would have fired. Usage: fa_ear.py <weights.npz> <name>..."""
import sys, time
import numpy as np
from faster_whisper import WhisperModel
sys.path.insert(0, "/home/mitchell-local/hearth-wake-training/ear")
from ear_np import logit
W = dict(np.load(sys.argv[1])); W.pop("meta", None)
m = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=4)
N, HOP = 32000, 4000
for name in sys.argv[2:]:
    a = np.load(f"data/fa_{name}.npy", mmap_mode="r")
    ends = np.arange(N, len(a), HOP); scores = np.zeros(len(ends), dtype=np.float32); t0 = time.time()
    for i in range(0, len(ends), 48):
        wins = [a[e - N : e].astype(np.float32) / 32768.0 for e in ends[i : i + 48]]
        enc = np.asarray(m.encode(np.stack([m.feature_extractor(x)[:, :200] for x in wins])))
        f = enc.reshape(enc.shape[0], 50, 2, enc.shape[2]).mean(2)
        scores[i : i + len(wins)] = [logit(W, x) for x in f]
    np.save(sys.argv[1].replace(".npz", f"_fa_{name}.npy"), scores)
    hours = len(a) / 16000 / 3600
    def events(mask):
        """Fires, counting one per 2 s (the bridge rests that long after hearing the name)."""
        n, last = 0, -99
        for i in np.nonzero(mask)[0]:
            if i - last >= 8: n += 1; last = i
        return n
    line = f"{name}: {hours*60:.0f} min, {len(ends)} looks, {1000*(time.time()-t0)/len(ends):.1f} ms each |"
    for thr in (2.0, 3.0, 4.0, 5.0):
        one = scores > thr; two = one[1:] & one[:-1]
        line += f"  >{thr:.0f}: {events(one)} ({events(one)/hours:.1f}/h), twice running {events(two)} ({events(two)/hours:.1f}/h)"
    print(line, flush=True)
