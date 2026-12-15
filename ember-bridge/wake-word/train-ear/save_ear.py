"""Write the trained network as the bridge's model file, with the settings it was measured at.
Usage: save_ear.py <weights.npz> <out.npz> <threshold> <looks> <note>"""
import datetime, json, sys
import numpy as np
w = dict(np.load(sys.argv[1])); w.pop("meta", None)
meta = {"name": "penelope", "whisper": "base.en", "threshold": float(sys.argv[3]), "looks": int(sys.argv[4]),
        "window_seconds": 2.0, "trained": datetime.date.today().isoformat(), "note": sys.argv[5]}
np.savez_compressed(sys.argv[2], meta=np.array(json.dumps(meta)), **{k: v.astype(np.float16) for k, v in w.items()})
print(sys.argv[2], meta)
