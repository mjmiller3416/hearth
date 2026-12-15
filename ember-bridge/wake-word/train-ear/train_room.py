"""The real room, step 3: train.py's network on train.py's data, plus the record of real use.

Three more sets, from `room_feats.py`: the windows around each false wake (label 0), the rest
of those clips (0), and the windows around each real "Penelope" the family said to the puck
(1; only those the detector of the day scored over 1, so the whole name is inside). Each is
repeated, because a few hundred windows would vanish among 54,000 made by program.

Usage (venv-mww, from ~/hearth-wake-training/ear):
  train_room.py <data> <feat> <out.npz> <room_dir> <days|all> <false_reps> <rest_reps> <name_reps> [mined_reps]
`days`: the record's days to train on, with commas ("2026-12-13"), to keep the others for
`room_replay.py` as a test the network has not seen. OLD=<weights> names the detector whose
scores pick the name windows (default: the one in the repo). SEED as in train.py.
"""
import os, sys, json, glob
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"
import numpy as np, tensorflow as tf
sys.path.insert(0, "/home/mitchell-local/hearth-wake-training/ear")
from ear_np import logit
root, feat, out, room, days = sys.argv[1:6]
neg_reps, rest_reps, pos_reps = (int(x) for x in sys.argv[6:9]); mined_reps = int(sys.argv[9]) if len(sys.argv) > 9 else 4
tf.config.threading.set_intra_op_parallelism_threads(6); tf.config.threading.set_inter_op_parallelism_threads(2)
tf.keras.utils.set_random_seed(int(os.environ.get("SEED", "7")))
X = np.load(f"{root}/train_{feat}.npy", mmap_mode="r"); y = np.load(f"{root}/train_y.npy").astype("float32")
parts, labels = [np.asarray(X)], [y]
F = np.asarray(np.load(f"{root}/fam_{feat}.npy")); fy = np.load(f"{root}/fam_y.npy").astype("float32")
parts += [F, F]; labels += [fy, fy]
for f in sorted(glob.glob(f"{root}/mined_*.npy")):
    M = np.asarray(np.load(f))
    if len(M): parts += [M] * mined_reps; labels += [np.zeros(len(M), dtype="float32")] * mined_reps
# ---- the real room ----
rows = json.load(open(room + "/clips.json")); d = np.load(room + "/windows.npz")
old = dict(np.load(os.environ.get("OLD", "/mnt/d/Dev/hearth/ember-bridge/wake-word/penelope-ear.npz"))); old.pop("meta", None)  # the live checkout's
old = {k: v.astype(np.float32) for k, v in old.items()}
use_day = lambda r: days == "all" or r["day"] in days.split(",")
lab = np.array([r["label"] if use_day(r) else "skip" for r in rows])[d["clip"]]
neg_trig = (lab == "neg") & (d["tag"] == "trig"); neg_rest = (lab == "neg") & (d["tag"] == "rest")
pos = (lab == "pos") & (d["tag"] == "trig") & (d["end"] >= 1.55) & (d["end"] <= 2.3)
olds = np.array([logit(old, f) if p else -9.0 for f, p in zip(d["feats"], pos)])
pos &= olds > 1.0     # the name is wholly inside the window
for mask, reps, val in ((neg_trig, neg_reps, 0.0), (neg_rest, rest_reps, 0.0), (pos, pos_reps, 1.0)):
    if reps and mask.any():
        parts += [d["feats"][mask]] * reps; labels += [np.full(int(mask.sum()), val, dtype="float32")] * reps
print(f"room: false-wake windows {int(neg_trig.sum())} x{neg_reps}, other room windows {int(neg_rest.sum())} x{rest_reps}, name windows {int(pos.sum())} x{pos_reps}", flush=True)
X = np.concatenate(parts); y = np.concatenate(labels)
Xv = np.asarray(np.load(f"{root}/val_{feat}.npy")); yv = np.load(f"{root}/val_y.npy").astype("float32")
pick = np.random.default_rng(1).choice(len(X), 4000, replace=False)
mean = X[pick].astype("float32").reshape(-1, X.shape[2]).mean(0); std = X[pick].astype("float32").reshape(-1, X.shape[2]).std(0) + 1e-3
print("train", X.shape, "pos", int(y.sum()), "val", Xv.shape, flush=True)
def ds(X, y, train):
    d = tf.data.Dataset.from_tensor_slices((X, y))
    if train: d = d.shuffle(len(X), reshuffle_each_iteration=True)
    return d.batch(128).map(lambda a, b: ((tf.cast(a, tf.float32) - mean) / std, b)).prefetch(4)
L = tf.keras.layers
inp = L.Input((50, X.shape[2]))
x = L.SpatialDropout1D(0.15)(inp)
x = L.Dense(128, activation="relu", name="proj")(x)
x = L.Conv1D(128, 5, padding="same", activation="relu", name="c1")(x)
x = L.Conv1D(128, 5, padding="same", dilation_rate=2, activation="relu", name="c2")(x)
x = L.Conv1D(96, 3, padding="same", dilation_rate=4, activation="relu", name="c3")(x)
x = L.GlobalMaxPooling1D()(x)
x = L.Dropout(0.3)(x)
x = L.Dense(64, activation="relu", name="d1")(x)
outp = L.Dense(1, name="d2")(x)
model = tf.keras.Model(inp, outp)
steps = (len(X) // 128 + 1) * 14
model.compile(tf.keras.optimizers.AdamW(tf.keras.optimizers.schedules.CosineDecay(1.5e-3, steps), weight_decay=1e-4),
              loss=tf.keras.losses.BinaryCrossentropy(from_logits=True, label_smoothing=0.02),
              metrics=[tf.keras.metrics.AUC(from_logits=True, name="auc")])
model.fit(ds(X, y, True), validation_data=ds(Xv, yv, False), epochs=14, verbose=0)
w = {"mean": mean, "std": std}
for name in ("proj", "c1", "c2", "c3", "d1", "d2"):
    k, b = model.get_layer(name).get_weights(); w[name + "_w"] = k.astype("float32"); w[name + "_b"] = b.astype("float32")
np.savez(out, **w)
pv = model.predict(ds(Xv, yv, False), verbose=0).reshape(-1)
meta = [l.split("\t") for l in open(f"{root}/val_meta.tsv").read().splitlines()]
for thr in (2.0, 3.0):
    fire = pv > thr
    print(f"logit>{thr}: recall {fire[yv==1].mean():.3f}  false {fire[yv==0].mean():.4f}  " +
          " ".join(f"{k}:{np.mean([f for f, m in zip(fire, meta) if m[0]==k]):.3f}" for k in ("hard", "part", "speech", "noise")) + "  pos by bg " +
          " ".join(f"{b}:{np.mean([f for f, m in zip(fire, meta) if m[0]=='pos' and m[1]==b]):.2f}" for b in ("none", "house", "music", "speech", "babble")))
