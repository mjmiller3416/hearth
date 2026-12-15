"""The real room, step 4: what a detector would have done with the record's clips.

Each clip is read as the stream was: the looks at 1.35, 1.6, 1.85, 2.1 and 2.35 s into it,
the name counting when two in a row are at or over the bar (a "not her name" clip is one
window, so one look). Only the processed microphone channel is in the record: a clip that
the raw channel set off can't fire here whatever the model (the live detector of 2026-12-12
fires for about half of its own false wakes when replayed).

Usage (the bridge's venv): room_replay.py <room_dir> <weights.npz>...
Prints, per day and bar: real names heard (pos) and false wakes repeated (neg), "two" for
runs and "one" for the weak detections' single windows.
"""
import json, sys

import numpy as np

sys.path.insert(0, "/home/mitchell-local/hearth-wake-training/ear")
from ear_np import logit

room = sys.argv[1]
rows = json.load(open(room + "/clips.json")); d = np.load(room + "/windows.npz")
STREAM = (1.35, 1.6, 1.85, 2.1, 2.35)


def replay(path: str) -> tuple[np.ndarray, dict[int, tuple[str, float]]]:
    """Every window's score, and per clip ("two", the best pair of looks in a row) or ("one", the look)."""
    W = dict(np.load(path)); W.pop("meta", None); W = {k: v.astype(np.float32) for k, v in W.items()}
    s = np.array([logit(W, f) for f in d["feats"]])
    res = {}
    for i, r in enumerate(rows):
        idx = np.nonzero((d["clip"] == i) & (d["tag"] == "trig"))[0]
        ends, sc = d["end"][idx], s[idx]
        if r["weak"]:
            res[i] = ("one", float(sc.max()) if len(sc) else -99.0)
        else:
            look = [sc[np.argmin(abs(ends - t))] for t in STREAM if len(ends) and abs(ends - t).min() < 0.01]
            res[i] = ("two", float(max((min(a, b) for a, b in zip(look, look[1:])), default=-99.0)))
    return s, res


if __name__ == "__main__":
    days = sorted({r["day"] for r in rows})
    for path in sys.argv[2:]:
        _, res = replay(path)
        print(path)
        for bar in (2.0, 3.0, 3.5, 4.0):
            cells = []
            for day in days:
                for label in ("pos", "neg"):
                    for kind in ("two", "one"):
                        fired = [res[i][1] >= bar for i, r in enumerate(rows) if r["day"] == day and r["label"] == label and res[i][0] == kind]
                        if fired:
                            cells.append(f"{day[5:]} {label}/{kind} {sum(fired)}/{len(fired)}")
            print(f"  bar {bar}: " + "   ".join(cells))
