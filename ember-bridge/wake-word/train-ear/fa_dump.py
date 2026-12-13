"""Long stretches with nobody saying the name, as int16 arrays: held-out speakers, household clips, music."""
import sys, numpy as np
sys.argv = ["x"]; sys.path.insert(0, ".")
import mk_train as m
def cat(files, cap_seconds):
    out, total = [], 0
    for f in files:
        a = m.read(f)
        peak = np.abs(a).max()
        if peak < 1e-4: continue
        out.append((a / max(peak, 0.05) * 0.5 * 32767).astype("<i2")); total += len(a)
        if total > cap_seconds * 16000: break
    return np.concatenate(out)
np.save("data/fa_speech.npy", cat(m.SPEECH_VA, 3600)); np.save("data/fa_house.npy", cat(m.split(m.HOUSE, True), 3600)); np.save("data/fa_music.npy", cat(m.split(m.MUSIC, True), 1800))
import soundfile as sf, glob
# The near-miss words back to back, held-out voices: the hardest stretch there is.
np.save("data/fa_nearmiss.npy", cat(m.NEG_VA[::4], 1200))
for k in ("speech", "house", "music", "nearmiss"): print(k, round(len(np.load(f"data/fa_{k}.npy", mmap_mode="r")) / 16000 / 60, 1), "min")
