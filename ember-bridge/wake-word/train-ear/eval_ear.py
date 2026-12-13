"""Score the trained detector on the real-family test set (../wk), read as a live stream would be:
a 2 s window every HOP seconds. A positive trial counts when any window that ends from just
before the name's end to 0.75 s after it fires; a no-name trial is a false fire when ANY window
over it fires. Usage: eval_ear.py <weights.npz> <whisper> [hop]"""
import collections, sys, time, wave
import numpy as np
from faster_whisper import WhisperModel
sys.path.insert(0, "/home/mitchell-local/hearth-wake-training/ear")
from ear_np import logit
W = dict(np.load(sys.argv[1])); name = sys.argv[2]; HOP = float(sys.argv[3]) if len(sys.argv) > 3 else 0.25
SR, N = 16000, 32000
m = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=4)
rng = np.random.default_rng(5)
def load(p):
    w = wave.open(p); return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
def scores(a, nows):
    wins = []
    for now in nows:
        e = int(now * SR); s = e - N
        w = np.zeros(N, dtype=np.float32)
        seg = a[max(0, s):e]; w[N - len(seg):] = seg
        wins.append(w)
    out = []
    for i in range(0, len(wins), 32):
        mel = np.stack([m.feature_extractor(x)[:, :200] for x in wins[i:i+32]])
        enc = np.asarray(m.encode(mel))
        f = enc.reshape(enc.shape[0], 50, 2, enc.shape[2]).mean(2)
        out += [logit(W, x) for x in f]
    return np.array(out)
root = "/home/mitchell-local/hearth-wake-training/ear/wk"
rows = [l.split("\t") for l in open(root + "/manifest.tsv").read().splitlines()]
best, nwin, t0 = [], 0, time.time()
for r in rows:
    a = load(r[2]); total = len(a) / SR
    phase = rng.uniform(0, HOP); nows = np.arange(0.5 + phase, total + 1e-6, HOP)
    if r[0] == "pos":
        end = total - 0.6
        nows = [t for t in nows if end - 0.1 <= t <= end + 0.75]
    s = scores(a, nows); nwin += len(s)
    pair = np.minimum(s[1:], s[:-1]).max() if len(s) > 1 else -99.0
    best.append((s.max() if len(s) else -99.0, pair))
both = np.array(best); neg = np.array([r[0] == "neg" for r in rows])
RULE = sys.argv[4] if len(sys.argv) > 4 else "once"
best = both[:, 0] if RULE == "once" else both[:, 1]
print("rule:", "one look above the bar" if RULE == "once" else "two looks running above the bar")
np.save(sys.argv[1].replace(".npz", "_wk.npy"), both)
print(f"{nwin} windows, {1000*(time.time()-t0)/nwin:.1f} ms each (batched, 4 threads)")
def report(thr, note):
    by = collections.defaultdict(lambda: [0, 0])
    for r, s in zip(rows, best):
        by[(r[0], r[1])][0] += s > thr; by[(r[0], r[1])][1] += 1
    print(f"logit > {thr:.2f} ({note})")
    for kind in ("household", "music", "speech"):
        print("   " + kind.ljust(10) + "  ".join(f"snr{snr}={100*by[('pos', f'{kind}_snr{snr}')][0]/by[('pos', f'{kind}_snr{snr}')][1]:.0f}%" for snr in (15, 10, 5, 0)))
    print(f"   clean={100*by[('pos','clean')][0]/by[('pos','clean')][1]:.0f}%   false fires: " + "  ".join(f"{k[1]}={f}/{n}" for k, (f, n) in sorted(by.items()) if k[0] == "neg"))
for thr in (2.0, 3.0, 4.0, 5.0): report(thr, "fixed")
