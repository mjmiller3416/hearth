"""Per-trial score series for the real-family set, saved for trying firing rules."""
import sys, wave, pickle
import numpy as np
from faster_whisper import WhisperModel
sys.path.insert(0, "/home/mitchell-local/hearth-wake-training/ear")
from ear_np import logit
W = dict(np.load(sys.argv[1])); W.pop("meta", None)
SR, N, HOP = 16000, 32000, 0.25
m = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=4)
rng = np.random.default_rng(5)
def load(p):
    w = wave.open(p); return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
def scores(a, nows):
    wins = []
    for now in nows:
        e = int(now * SR); s = e - N
        w = np.zeros(N, dtype=np.float32); seg = a[max(0, s):e]; w[N - len(seg):] = seg; wins.append(w)
    out = []
    for i in range(0, len(wins), 32):
        enc = np.asarray(m.encode(np.stack([m.feature_extractor(x)[:, :200] for x in wins[i:i+32]])))
        f = enc.reshape(enc.shape[0], 50, 2, enc.shape[2]).mean(2)
        out += [logit(W, x) for x in f]
    return np.array(out)
root = "/home/mitchell-local/hearth-wake-training/ear/wk"
rows = [l.split("\t") for l in open(root + "/manifest.tsv").read().splitlines()]
series = []
for r in rows:
    a = load(r[2]); total = len(a) / SR
    phase = rng.uniform(0, HOP); nows = np.arange(0.5 + phase, total + 1e-6, HOP)
    if r[0] == "pos":
        end = total - 0.6
        # every look from just before the name's end until 1.25 s after it (what a rule may use)
        nows = [t for t in nows if end - 0.1 <= t <= end + 1.25]
    series.append((r[0], r[1], np.array(nows), scores(a, nows), total))
pickle.dump(series, open(sys.argv[1].replace(".npz", "_series.pkl"), "wb"))
print("done", len(series))
