"""The real room, step 2: 2-second windows from the labelled clips, and their Whisper features.

A run's recording opens 1.6 s before the name was heard, so the looks that fired ended at
about 1.35 and 1.6 s into it and are 0.4 s short at the front. That much is borrowed from the
clip's own last seconds (the same room, a little later), so the windows the detector really
saw can be trained on and replayed. Windows are cut at the stream's own looks (1.35 ... 2.5 s,
tag "trig") and, for a clip without her name, every half second of the rest ("rest": the
room as the puck's microphone hears it, with nothing to find in it).

Usage (the bridge's venv): room_feats.py <room_dir>
Reads clips.json, writes windows.npz: feats [N, 50, 512] float16, and for each window its
clip's index, where it ends, its tag and whether its front was borrowed.
"""
import json, re, sys, wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

room = Path(sys.argv[1])
rows = json.load(open(room / "clips.json"))
SR, N = 16000, 32000
LOOKS = (1.35, 1.6, 1.85, 2.0, 2.1, 2.25, 2.35, 2.5)
NAME = re.compile(r"\bpen[aeo]l+op", re.I)
m = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=6)


def load(path: str) -> np.ndarray:
    with wave.open(path) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0


def window(a: np.ndarray, end: float) -> tuple[np.ndarray | None, bool]:
    """The 2 s ending `end` seconds into the clip; (None, False) when the clip is too short to lend a front."""
    e = int(end * SR); s = e - N
    if s >= 0:
        return a[s:e].copy(), False
    need = -s
    if len(a) < e + need + SR // 2:
        return None, False
    w = np.concatenate([a[len(a) - need:], a[:e]])
    ramp = np.linspace(0, 1, 320, dtype=np.float32)       # 20 ms out and in at the join
    w[need - 320:need] *= ramp[::-1]; w[need:need + 320] *= ramp
    return w, True


wins, meta = [], []
for i, r in enumerate(rows):
    a = load(r["clip"]); total = len(a) / SR
    if r["weak"]:
        ends = [(total, "trig")]                           # exactly the window that scored
    else:
        ends = [(t, "trig") for t in LOOKS if t <= total]
        if r["label"] == "neg" and not NAME.search(r["full"] + " " + r["logged"]):
            ends += [(float(t), "rest") for t in np.arange(3.0, total + 1e-6, 0.5)]
    for end, tag in ends:
        w, borrowed = window(a, end)
        if w is not None and len(w) == N:
            wins.append(w); meta.append((i, round(end, 3), tag, borrowed))
print(len(wins), "windows", flush=True)
feats = np.zeros((len(wins), 50, 512), dtype=np.float16)
for s in range(0, len(wins), 32):
    enc = np.asarray(m.encode(np.stack([m.feature_extractor(x)[:, :200] for x in wins[s:s + 32]])))
    feats[s:s + len(enc)] = enc.reshape(enc.shape[0], 50, 2, enc.shape[2]).mean(2)
np.savez(room / "windows.npz", feats=feats, clip=np.array([x[0] for x in meta]), end=np.array([x[1] for x in meta]),
         tag=np.array([x[2] for x in meta]), borrowed=np.array([x[3] for x in meta]))
print("done", feats.shape)
