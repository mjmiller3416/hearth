"""Build a wake-word test set from the family's REAL "Penelope" recordings.

Positives: each real clip alone, and in a simulated room (echo) under household noise, music
and other people's speech at several loudness ratios. Negatives: the same noises with nobody
saying the name, the family's own practice sentences, and synthetic near-miss words.
Everything is written as 16 kHz mono WAV plus manifest.tsv.
"""
import glob, os, sys
import numpy as np, soundfile as sf
from scipy.signal import fftconvolve

SR = 16000
OUT = sys.argv[1]
DATA = os.path.expanduser("~/hearth-wake-training/data")
VOICES = os.path.expanduser("~/.local/share/hearth-ember/voices")
rng = np.random.default_rng(20261212)

def read(p):
    a, sr = sf.read(p, dtype="float32", always_2d=False)
    if a.ndim > 1: a = a.mean(1)
    if sr != SR:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(SR, sr); a = resample_poly(a, SR // g, sr // g).astype("float32")
    return a

def rms(x): return float(np.sqrt(np.mean(x ** 2) + 1e-12))

def active_rms(x):
    fr = x[: len(x) // 320 * 320].reshape(-1, 320); e = np.sqrt((fr ** 2).mean(1))
    keep = e >= np.percentile(e, 50)
    return float(np.sqrt((fr[keep] ** 2).mean() + 1e-12))

SOURCES = {
    "household": sorted(glob.glob(f"{DATA}/audioset_16k/*.wav")),
    "music": sorted(glob.glob(f"{DATA}/fma_16k/*.wav")),
    "speech": sorted(glob.glob(f"{DATA}/librispeech/**/*.flac", recursive=True)),
}
RIRS = sorted(glob.glob(f"{DATA}/mit_rirs/*.wav"))
print({k: len(v) for k, v in SOURCES.items()}, "rirs", len(RIRS))

def noise_seg(kind, n):
    for _ in range(20):
        a = read(SOURCES[kind][rng.integers(len(SOURCES[kind]))])
        if len(a) >= n and rms(a) > 1e-3:
            s = rng.integers(0, len(a) - n + 1); seg = a[s : s + n]
            if rms(seg) > 1e-3: return seg.copy()
    return np.tile(a, n // max(1, len(a)) + 1)[:n]

def room(x):
    rir = read(RIRS[rng.integers(len(RIRS))]); rir = rir / (np.abs(rir).max() + 1e-9)
    y = fftconvolve(x, rir)[: len(x) + SR // 3]
    return y

rows = []
def save(group, cond, name, audio, **meta):
    peak = np.abs(audio).max()
    if peak > 0.98: audio = audio * 0.98 / peak
    d = f"{OUT}/{group}/{cond}"; os.makedirs(d, exist_ok=True)
    p = f"{d}/{name}.wav"; sf.write(p, audio, SR, subtype="PCM_16")
    rows.append("\t".join([group, cond, p, *(f"{k}={v}" for k, v in meta.items())]))

LEAD, TAIL = int(1.5 * SR), int(0.6 * SR)
def place(speech, noise_kind=None, snr=None):
    total = LEAD + len(speech) + TAIL
    out = rng.normal(0, 10 ** (-70 / 20), total).astype(np.float32)
    if noise_kind:
        n = noise_seg(noise_kind, total)
        n = n * (active_rms(speech) / rms(n)) / (10 ** (snr / 20))
        out = out + n
    out[LEAD : LEAD + len(speech)] += speech
    return out

wakes = sorted(glob.glob(f"{VOICES}/*/wake-*.wav"))
for i, p in enumerate(wakes):
    who = p.split("/")[-2]; clip = read(p)
    clip = clip * (10 ** (-26 / 20) / active_rms(clip))
    save("pos", "clean", f"{who}_{i:03d}", place(clip), who=who)
    for kind in SOURCES:
        for snr in (15, 10, 5, 0):
            save("pos", f"{kind}_snr{snr}", f"{who}_{i:03d}", place(room(clip), kind, snr), who=who)

# negatives: noise alone, at the level it had under a voice
for kind in SOURCES:
    for j in range(250):
        n = noise_seg(kind, LEAD + SR + TAIL); n = n * (10 ** (-26 / 20) / rms(n)) / (10 ** (rng.choice([15, 10, 5, 0]) / 20))
        save("neg", f"{kind}_only", f"{j:03d}", n)
for i, p in enumerate(sorted(glob.glob(f"{VOICES}/*/sentence-*.wav"))):
    clip = read(p); clip = clip * (10 ** (-26 / 20) / active_rms(clip))
    save("neg", "family_sentences", f"{p.split('/')[-2]}_{i:03d}", place(clip))
hard = []
for m in sorted(glob.glob(os.path.expanduser("~/hearth-wake-training/samples/hard_negative/manifest_seed*.tsv"))):
    for line in open(m).read().splitlines()[1:]:
        f, phrase = line.split("\t")[:2]; hard.append((os.path.dirname(m) + "/" + f, phrase))
for i in rng.choice(len(hard), 400, replace=False):
    p, phrase = hard[i]
    if not os.path.exists(p): continue
    clip = read(p); clip = clip * (10 ** (-26 / 20) / active_rms(clip))
    save("neg", "near_miss_words", f"{i:05d}", place(clip), phrase=phrase.replace(" ", "_"))
open(f"{OUT}/manifest.tsv", "w").write("\n".join(rows) + "\n")
print("trials", len(rows))
