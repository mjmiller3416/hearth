"""The training side's own long audio (never the validation or test split), for finding the
sounds the detector takes for the name."""
import sys, numpy as np
from multiprocessing import Pool
sys.argv = ["x"]; sys.path.insert(0, ".")
import mk_train as m
def load(f):
    a = m.read(f); peak = np.abs(a).max()
    if peak < 1e-4: return np.zeros(0, dtype="<i2")
    return (a / max(peak, 0.05) * 0.5 * 32767).astype("<i2")
if __name__ == "__main__":
    for name, files in (("house", m.split(m.HOUSE, False)), ("music", m.split(m.MUSIC, False)), ("speech", m.SPEECH_TR)):
        with Pool(5) as pool: parts = pool.map(load, files, chunksize=16)
        a = np.concatenate(parts); np.save(f"data/mine_{name}.npy", a); print(name, len(files), "files", round(len(a) / 16000 / 3600, 2), "h", flush=True)
