"""Training windows for the home server's own "Penelope" detector.

Each example is 2 seconds of 16 kHz audio as the puck might send it: a name (or a near-miss
word, or part of the name, or none) somewhere in it, in a room, under household noise, music
or other people talking. Label 1 = the whole name is in the window and ended in its last second.
Usage: mk_train.py <out_dir> <set> <count>   (sets: see SETS)
"""
import glob, hashlib, os, sys
from multiprocessing import Pool
import numpy as np, soundfile as sf
from scipy.signal import fftconvolve, resample_poly
from math import gcd

SR, N = 16000, 32000
WORK = os.path.expanduser("~/hearth-wake-training")
DATA = f"{WORK}/data"
VOICES = os.path.expanduser("~/.local/share/hearth-ember/voices")

def h(s): return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)
def listing(pattern, rec=False): return sorted(glob.glob(pattern, recursive=rec))

LIBRI = listing(f"{DATA}/librispeech/**/*.flac", True)
def spk(p): return p.split("/")[-3]
HELD_SPK = {s for s in {spk(p) for p in LIBRI} if h(s) % 5 == 0}          # never trained on
SPEECH_TR = [p for p in LIBRI if spk(p) not in HELD_SPK]
SPEECH_VA = [p for p in LIBRI if spk(p) in HELD_SPK]
HOUSE = listing(f"{DATA}/audioset_16k/*.wav"); MUSIC = listing(f"{DATA}/fma_16k/*.wav")
split = lambda files, val: [p for p in files if (h(p) % 10 == 0) == val]
RIRS = listing(f"{DATA}/mit_rirs/*.wav")
POS_TR = listing(f"{WORK}/samples/positive/shard_*/*.wav"); NEG_TR = listing(f"{WORK}/samples/hard_negative/shard_*/*.wav")
POS_VA = listing(f"{WORK}/samples/heldout/positive/**/*.wav", True) + listing(f"{WORK}/samples/heldout_kokoro/positive/**/*.wav", True)
NEG_VA = listing(f"{WORK}/samples/heldout/hard_negative/**/*.wav", True) + listing(f"{WORK}/samples/heldout_kokoro/hard_negative/**/*.wav", True)
FAM_POS = listing(f"{VOICES}/*/wake-*.wav"); FAM_NEG = [p for p in listing(f"{VOICES}/*/*.wav") if "/wake-" not in p]

def read(p):
    a, sr = sf.read(p, dtype="float32", always_2d=False)
    if a.ndim > 1: a = a.mean(1)
    if sr != SR:
        g = gcd(SR, sr); a = resample_poly(a, SR // g, sr // g).astype("float32")
    return a

def rms(x): return float(np.sqrt(np.mean(x ** 2) + 1e-12))
def active_rms(x):
    if len(x) < 640: return rms(x)
    fr = x[: len(x) // 320 * 320].reshape(-1, 320); e = np.sqrt((fr ** 2).mean(1))
    return float(np.sqrt((fr[e >= np.percentile(e, 50)] ** 2).mean() + 1e-12))

def trim(x):
    """Cut the quiet off both ends of a word."""
    fr = x[: len(x) // 160 * 160].reshape(-1, 160); e = np.sqrt((fr ** 2).mean(1))
    on = np.nonzero(e > max(e.max() * 0.06, 1e-4))[0]
    if len(on) == 0: return x
    return x[max(0, on[0] * 160 - 320) : min(len(x), (on[-1] + 1) * 160 + 480)]

def repitch(x, r):
    """Faster and higher (r > 1) or slower and lower: children are not the voices the samples were made with."""
    n = max(160, int(len(x) / r))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype("float32")

def seg(rng, files, n):
    for _ in range(30):
        a = read(files[rng.integers(len(files))])
        if len(a) >= n and rms(a) > 1e-3:
            s = rng.integers(0, len(a) - n + 1); out = a[s : s + n]
            if rms(out) > 5e-4: return out.copy()
    return np.resize(a, n).copy()

def paste(canvas, clip, start):
    a, b = max(0, start), min(len(canvas), start + len(clip))
    if b > a: canvas[a:b] += clip[a - start : b - start]

def room(rng, x):
    rir = read(RIRS[rng.integers(len(RIRS))]); rir = rir[: SR] / (np.abs(rir).max() + 1e-9)
    return fftconvolve(x, rir)[: len(x)].astype("float32")

def background(rng, val, level):
    """What else is in the room. `level` is the talker's loudness (active RMS)."""
    kind = rng.choice(["none", "house", "music", "speech", "babble"], p=[0.12, 0.30, 0.18, 0.28, 0.12])
    out = rng.normal(0, 10 ** (rng.uniform(-78, -58) / 20), N).astype("float32")
    if kind == "none": return out, kind, 99.0
    speech = SPEECH_VA if val else SPEECH_TR
    if kind == "house": n = seg(rng, split(HOUSE, val), N)
    elif kind == "music": n = seg(rng, split(MUSIC, val), N)
    elif kind == "speech": n = seg(rng, speech, N)
    else: n = seg(rng, speech, N) + seg(rng, speech, N) * rng.uniform(0.5, 1.0) + seg(rng, speech, N) * rng.uniform(0.3, 0.8)
    if kind in ("speech", "babble") and rng.random() < 0.7: n = room(rng, n)
    snr = rng.uniform(-3, 20) if kind in ("house", "music") else rng.uniform(0, 20)
    return out + n * (level / (active_rms(n) + 1e-9)) / (10 ** (snr / 20)), kind, snr

def finish(rng, x):
    x = x * 10 ** (rng.uniform(-6, 6) / 20)
    peak = np.abs(x).max()
    if peak > 0.98: x = x * 0.98 / peak
    return (x * 32767).astype("<i2")

def word(rng, path, real=False):
    w = trim(read(path))
    w = repitch(w, rng.uniform(0.94, 1.08) if real else rng.uniform(0.88, 1.32))
    return w[: int(1.5 * SR)]

def spoken(rng, val, clip, end, before=True, after=True):
    """A word in a 2 s window ending at sample `end`, perhaps with other words around it, in a room."""
    fore = np.zeros(N + SR // 2, dtype="float32")
    start = end - len(clip)
    paste(fore, clip, start)
    level = active_rms(clip)
    speech = SPEECH_VA if val else SPEECH_TR
    if before and start > SR // 2 and rng.random() < 0.3:
        gap = int(rng.uniform(0.12, 0.6) * SR); n = start - gap
        if n > SR // 4:
            s = seg(rng, speech, n); paste(fore, s * (level / (active_rms(s) + 1e-9)) * rng.uniform(0.6, 1.3), 0)
    if after and rng.random() < 0.6:
        at = end + int(rng.uniform(0.02, 0.4) * SR); n = len(fore) - at
        if n > SR // 8:
            s = seg(rng, speech, n); paste(fore, s * (level / (active_rms(s) + 1e-9)) * rng.uniform(0.6, 1.3), at)
    if rng.random() < 0.7: fore = room(rng, fore)
    fore = fore[:N]
    target = 10 ** (rng.uniform(-40, -18) / 20)
    scale = target / (level + 1e-9)
    return fore * scale, target

def make(job):
    kind, i, val = job
    rng = np.random.default_rng([20261212, h(kind) % 100000, i, int(val)])
    meta = ""
    if kind in ("pos", "fam_pos"):
        src = FAM_POS if kind == "fam_pos" else (POS_VA if val else POS_TR)
        path = src[i % len(src)] if kind == "fam_pos" else src[rng.integers(len(src))]
        clip = word(rng, path, real=kind == "fam_pos")
        end = int(rng.uniform(max(1.0, len(clip) / SR + 0.03), 2.08) * SR)
        fore, level = spoken(rng, val, clip, end); label = 1; meta = path.split("/")[-2] if kind == "fam_pos" else ""
    elif kind in ("hard", "fam_neg"):
        src = FAM_NEG if kind == "fam_neg" else (NEG_VA if val else NEG_TR)
        path = src[i % len(src)] if kind == "fam_neg" else src[rng.integers(len(src))]
        clip = word(rng, path, real=kind == "fam_neg") if kind == "hard" else read(path)
        if kind == "fam_neg":
            n = min(len(clip), N); s = rng.integers(0, len(clip) - n + 1); clip = clip[s : s + n]
        end = int(rng.uniform(max(1.0, len(clip) / SR + 0.03), 2.08) * SR) if kind == "hard" else N
        fore, level = spoken(rng, val, clip, end, before=kind == "hard", after=kind == "hard"); label = 0
    elif kind == "part":
        src = POS_VA if val else POS_TR
        clip = word(rng, src[rng.integers(len(src))])
        clip = clip[: int(len(clip) * rng.uniform(0.25, 0.55))]          # only the start of the name is in yet
        fore, level = spoken(rng, val, clip, N, after=False); label = 0
    elif kind == "speech":
        s = seg(rng, SPEECH_VA if val else SPEECH_TR, N + SR // 2)
        if rng.random() < 0.7: s = room(rng, s)
        level = 10 ** (rng.uniform(-40, -18) / 20); fore = s[:N] * (level / (active_rms(s) + 1e-9)); label = 0
    else:  # "noise": nobody talking
        fore = np.zeros(N, dtype="float32"); level = 10 ** (rng.uniform(-45, -20) / 20); label = 0
    bg, bkind, snr = background(rng, val, level)
    if kind == "noise" and bkind == "none": bg = bg * rng.uniform(1, 30)
    return finish(rng, fore + bg), label, f"{kind}\t{bkind}\t{snr:.0f}\t{meta}"

SETS = {  # name -> [(kind, count)], validation?
    "train": ([("pos", 13000), ("hard", 9000), ("part", 2500), ("speech", 10000), ("noise", 4000)], False),
    "val": ([("pos", 1500), ("hard", 1000), ("part", 300), ("speech", 1000), ("noise", 500)], True),
    "fam": ([("fam_pos", 1500), ("fam_neg", 300)], False),
}
if __name__ == "__main__":
    out, name = sys.argv[1], sys.argv[2]
    plan, val = SETS[name]
    jobs = [(k, i, val) for k, c in plan for i in range(c)]
    print(name, len(jobs), "windows;", {k: len(v) for k, v in dict(pos=POS_VA if val else POS_TR, hard=NEG_VA if val else NEG_TR, speech=SPEECH_VA if val else SPEECH_TR, fam_pos=FAM_POS, fam_neg=FAM_NEG).items()}, flush=True)
    os.makedirs(out, exist_ok=True)
    X = np.lib.format.open_memmap(f"{out}/{name}_audio.npy", mode="w+", dtype="<i2", shape=(len(jobs), N))
    y = np.zeros(len(jobs), dtype="i1"); rows = []
    with Pool(int(os.environ.get("PROCS", "5"))) as pool:
        for j, (x, label, meta) in enumerate(pool.imap(make, jobs, chunksize=16)):
            X[j] = x; y[j] = label; rows.append(meta)
            if j % 4000 == 0: print(j, flush=True)
    X.flush(); np.save(f"{out}/{name}_y.npy", y); open(f"{out}/{name}_meta.tsv", "w").write("\n".join(rows))
    print("done", name, int(y.sum()), "positives")
