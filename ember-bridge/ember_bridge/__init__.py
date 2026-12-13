"""Ember's bridge: the half of Hearth's voice assistant that runs on the home server.

It long-polls the hub (Hearth) for a turn, turns speech into text, asks Claude with a closed
set of tools, turns the answer into speech and posts the pieces back. The contract with the
hub is docs/ember.md in the Hearth repo.
"""

__version__ = "0.1.0"

import os as _os

# numpy's OpenBLAS starts a thread for every core, and they spin for a while after each small
# matrix product. The name detector (ear.py) does a few of those four times a second, which
# kept three cores busy doing nothing (seen 2026-12-12). One thread is faster for matrices
# this small. Set before anything imports numpy; speech to text and the voice fingerprints
# have their own thread pools and don't use this one.
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
# The same for the OpenMP pool under speech to text and the detector's Whisper: sleep
# between calls instead of spinning.
_os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
