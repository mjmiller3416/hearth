"""Train the name detector's small network on Whisper encoder features. Writes <out>.npz
(plain arrays; the bridge runs it with numpy). Usage: train.py <data> <feat> <out> [fam]"""
import os, sys
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"
import numpy as np, tensorflow as tf
root, feat, out = sys.argv[1], sys.argv[2], sys.argv[3]
with_family = len(sys.argv) > 4 and sys.argv[4] == "fam"
tf.config.threading.set_intra_op_parallelism_threads(6); tf.config.threading.set_inter_op_parallelism_threads(2)
tf.keras.utils.set_random_seed(7)
X = np.load(f"{root}/train_{feat}.npy", mmap_mode="r"); y = np.load(f"{root}/train_y.npy").astype("float32")
parts, labels = [np.asarray(X)], [y]
if with_family:
    F = np.asarray(np.load(f"{root}/fam_{feat}.npy")); fy = np.load(f"{root}/fam_y.npy").astype("float32")
    parts += [F, F]; labels += [fy, fy]          # the family's real voices count double
import glob
for f in sorted(glob.glob(f"{root}/mined_*.npy")) if len(sys.argv) > 5 else []:
    M = np.asarray(np.load(f))
    if len(M):
        reps = int(sys.argv[5])
        parts += [M] * reps; labels += [np.zeros(len(M), dtype="float32")] * reps
        print("mined", f.split("/")[-1], len(M), "x", reps, flush=True)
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
model.fit(ds(X, y, True), validation_data=ds(Xv, yv, False), epochs=14, verbose=2)
w = {"mean": mean, "std": std}
for name in ("proj", "c1", "c2", "c3", "d1", "d2"):
    k, b = model.get_layer(name).get_weights(); w[name + "_w"] = k.astype("float32"); w[name + "_b"] = b.astype("float32")
np.savez(out, **w)
pv = model.predict(ds(Xv, yv, False), verbose=0).reshape(-1)
meta = [l.split("\t") for l in open(f"{root}/val_meta.tsv").read().splitlines()]
for thr in (0.0, 1.0, 2.0, 3.0):
    fire = pv > thr
    print(f"logit>{thr}: recall {fire[yv==1].mean():.3f}  false {fire[yv==0].mean():.4f}  " +
          " ".join(f"{k}:{np.mean([f for f, m in zip(fire, meta) if m[0]==k]):.3f}" for k in ("hard", "part", "speech", "noise")) + "  pos by bg " +
          " ".join(f"{b}:{np.mean([f for f, m in zip(fire, meta) if m[0]=='pos' and m[1]==b]):.2f}" for b in ("none", "house", "music", "speech", "babble")))
