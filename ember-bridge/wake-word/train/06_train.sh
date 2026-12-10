#!/usr/bin/env bash
# Trains the wake word model (WAKE_ID, default penelope), converts it to the quantized streaming TFLite
# model and runs microWakeWord's own streaming test (DiPCo ambient set).
#
#   bash 06_train.sh                 # train, convert, test
#   TRAIN=0 bash 06_train.sh         # only convert + test the best weights
#
# CPU only by design: the GPU on this machine is shared with a voice service
# that must not lose memory, and TensorFlow takes the whole card by default.
# The training venv has no CUDA libraries, and CUDA_VISIBLE_DEVICES=-1 is the
# value microwakeword itself checks to hide GPUs.
#
# Memory: everything runs in a systemd scope capped at 10 GB (WSL is capped
# near 30 GB for everybody). The negative feature sets are memory-mapped, so
# the cap costs disk reads, not correctness.
#
# The model arguments are the notebook's (a MixedNet, ~60 kB quantized: the
# size the Voice PE's stock wake words use).
set -euo pipefail
WORK="${WORK:-$HOME/hearth-wake-training}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${CONFIG:-$HERE/training_parameters.yaml}"
TRAIN="${TRAIN:-1}"
WAKE_ID="${WAKE_ID:-penelope}"
cd "$WORK"

# The YAML files say "train_dir: models/WAKE_ID..."; such a config is copied
# with the real id filled in. A uniquely named copy: 06c_pick_checkpoint.py runs
# several conversions at once, each with its own config.yaml.
if grep -q "models/WAKE_ID" "$CONFIG"; then
  mkdir -p "$WORK/logs/configs"
  RENDERED="$(mktemp "$WORK/logs/configs/${WAKE_ID}_$(basename "$CONFIG" .yaml)_XXXXXX.yaml")"
  sed "s#models/WAKE_ID#models/${WAKE_ID}#" "$CONFIG" > "$RENDERED"
  CONFIG="$RENDERED"
fi

AVAILABLE_GB=$(free -g | awk '/^Mem:/ {print $7}')
if [ "$AVAILABLE_GB" -lt 12 ]; then
  echo "Only ${AVAILABLE_GB} GB of RAM available (need 12). Not starting." >&2
  exit 1
fi

export CUDA_VISIBLE_DEVICES="-1"
export TF_CPP_MIN_LOG_LEVEL=1
export TF_NUM_INTRAOP_THREADS="${TF_NUM_INTRAOP_THREADS:-12}"
export TF_NUM_INTEROP_THREADS="${TF_NUM_INTEROP_THREADS:-2}"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-12}"

exec systemd-run --user --scope -q -p MemoryMax=10G -p MemoryHigh=8G \
  "$WORK/venv-mww/bin/python" -u -m microwakeword.model_train_eval \
  --training_config="$CONFIG" \
  --train "$TRAIN" \
  --restore_checkpoint 1 \
  --test_tf_nonstreaming 0 \
  --test_tflite_nonstreaming 0 \
  --test_tflite_nonstreaming_quantized 0 \
  --test_tflite_streaming 0 \
  --test_tflite_streaming_quantized 1 \
  --use_weights "best_weights" \
  mixednet \
  --pointwise_filters "64,64,64,64" \
  --repeat_in_block "1, 1, 1, 1" \
  --mixconv_kernel_sizes '[5], [7,11], [9,15], [23]' \
  --residual_connection "0,0,0,0" \
  --first_conv_filters 32 \
  --first_conv_kernel_size 5 \
  --stride 3
