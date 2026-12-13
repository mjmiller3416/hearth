"""Whisper encoder features for the detector's training windows: [N, 50, D] float16
(2 s of audio -> 100 encoder steps -> averaged in pairs)."""
import sys, time
import numpy as np
from faster_whisper import WhisperModel
root, name, model, threads = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
X = np.load(f"{root}/{name}_audio.npy", mmap_mode="r")
B = 32
out = None; t0 = time.time()
for s in range(0, len(X), B):
    batch = X[s : s + B].astype(np.float32) / 32768.0
    mel = np.stack([m.feature_extractor(a)[:, :200] for a in batch])
    enc = np.asarray(m.encode(mel))                      # [b, 100, D]
    f = enc.reshape(enc.shape[0], 50, 2, enc.shape[2]).mean(2).astype(np.float16)
    if out is None:
        out = np.lib.format.open_memmap(f"{root}/{name}_{model}.npy", mode="w+", dtype=np.float16, shape=(len(X), 50, f.shape[2]))
    out[s : s + len(f)] = f
    if (s // B) % 100 == 0: print(name, s, f"{(time.time()-t0)/(s+B)*1000:.1f} ms each", flush=True)
out.flush(); print("done", name, out.shape, f"{time.time()-t0:.0f}s")
