"""The detector's small network, run with numpy (the same arithmetic the bridge uses)."""
import numpy as np

def conv_same(x, w, b, dilation=1):
    """x [T, C_in], w [K, C_in, C_out] -> [T, C_out], zero padded, as Keras Conv1D(padding="same")."""
    k = w.shape[0]; half = (k - 1) // 2 * dilation
    pad = np.zeros((half, x.shape[1]), dtype=x.dtype)
    xp = np.concatenate([pad, x, pad])
    out = b.copy()[None, :].repeat(x.shape[0], 0)
    for i in range(k):
        out += xp[i * dilation : i * dilation + x.shape[0]] @ w[i]
    return out

def logit(w, f):
    """f: [50, D] features of one 2 s window -> the name's score (a logit)."""
    x = (f.astype(np.float32) - w["mean"]) / w["std"]
    x = np.maximum(x @ w["proj_w"] + w["proj_b"], 0)
    x = np.maximum(conv_same(x, w["c1_w"], w["c1_b"]), 0)
    x = np.maximum(conv_same(x, w["c2_w"], w["c2_b"], 2), 0)
    x = np.maximum(conv_same(x, w["c3_w"], w["c3_b"], 4), 0)
    x = x.max(0)
    x = np.maximum(x @ w["d1_w"] + w["d1_b"], 0)
    return float((x @ w["d2_w"] + w["d2_b"])[0])
