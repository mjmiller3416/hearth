#!/usr/bin/env bash
# Creates the working folder, the source checkouts and the four Python
# environments. No sudo, nothing system-wide; everything under $WORK.
#
#   bash 00_setup_env.sh
#
# Needs: uv (~/.local/bin/uv), git, wget. WSL's own python3 has no venv
# module, which is why uv makes the environments (and fetches Python 3.11).
#
# The exact package versions of the run that produced hey_ember.tflite (and
# penelope.tflite, 2026-12-09) are in
# requirements-{mww,piper,tflm,kokoro}.lock.txt.
# Set LOCKED=1 to install those instead of the newest versions.
set -euo pipefail
WORK="${WORK:-$HOME/hearth-wake-training}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UV="${UV:-$HOME/.local/bin/uv}"
LOCKED="${LOCKED:-0}"
export UV_LINK_MODE=copy

MWW_COMMIT="4665173cd35f1cff9a61e06fc427f124766c488e"        # OHF-Voice/micro-wake-word, 2026-07-06
GENERATOR_COMMIT="2971426a55072f7d22fec416ca7800df8bd23207"  # rhasspy/piper-sample-generator 3.2.0

mkdir -p "$WORK"/{src,data,samples,features,models,logs}
cd "$WORK"

clone_at() { # clone_at <url> <dir> <commit>
  if [ ! -d "$2/.git" ]; then git clone --quiet "$1" "$2"; fi
  git -C "$2" checkout --quiet "$3"
}
# github.com/kahrendt/microWakeWord (the URL ESPHome's docs give) is now a
# fork of this repository; this is the upstream.
clone_at https://github.com/OHF-Voice/micro-wake-word.git      src/micro-wake-word      "$MWW_COMMIT"
clone_at https://github.com/rhasspy/piper-sample-generator.git src/piper-sample-generator "$GENERATOR_COMMIT"

# --- training environment (TensorFlow, CPU only: no CUDA libraries) ----------
[ -d venv-mww ] || "$UV" venv --python 3.11 venv-mww -q
if [ "$LOCKED" = 1 ]; then
  "$UV" pip install -q --python venv-mww/bin/python -r "$HERE/requirements-mww.lock.txt"
  "$UV" pip install -q --python venv-mww/bin/python --no-deps -e src/micro-wake-word
else
  # audio-metadata from the fork the upstream notebook uses (unpinned attrs)
  "$UV" pip install -q --python venv-mww/bin/python \
    "git+https://github.com/whatsnowplaying/audio-metadata@d4ebb238e6a401bb1a5aaaac60c9e2b3cb30929f"
  # datasets is held at 3.6.0: from 4.x it decodes audio through torchcodec,
  # which this environment does not have. tensorboard is needed by
  # tf.summary in microwakeword/train.py and is not pulled in by TF 2.22.
  "$UV" pip install -q --python venv-mww/bin/python -e src/micro-wake-word \
    "datasets==3.6.0" tensorboard scipy tqdm soundfile librosa
fi

# --- sample generation environment (Piper, PyTorch CPU build) ----------------
[ -d venv-piper ] || "$UV" venv --python 3.11 venv-piper -q
if [ "$LOCKED" = 1 ]; then
  "$UV" pip install -q --python venv-piper/bin/python -r "$HERE/requirements-piper.lock.txt" \
    --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
  "$UV" pip install -q --python venv-piper/bin/python --no-deps -e src/piper-sample-generator
else
  "$UV" pip install -q --python venv-piper/bin/python torch torchaudio --index-url https://download.pytorch.org/whl/cpu
  "$UV" pip install -q --python venv-piper/bin/python -e src/piper-sample-generator
fi

# --- TFLite Micro check environment (08_check_tflm.py) -----------------------
[ -d venv-tflm ] || "$UV" venv --python 3.11 venv-tflm -q
if [ "$LOCKED" = 1 ]; then
  "$UV" pip install -q --python venv-tflm/bin/python -r "$HERE/requirements-tflm.lock.txt"
else
  "$UV" pip install -q --python venv-tflm/bin/python tflite-micro numpy
fi

# --- second speech engine for an independent held-out set (03b_generate_kokoro.py)
[ -d venv-kokoro ] || "$UV" venv --python 3.11 venv-kokoro -q
if [ "$LOCKED" = 1 ]; then
  "$UV" pip install -q --python venv-kokoro/bin/python -r "$HERE/requirements-kokoro.lock.txt"
else
  "$UV" pip install -q --python venv-kokoro/bin/python kokoro-onnx soundfile
fi

echo "SETUP_DONE"
