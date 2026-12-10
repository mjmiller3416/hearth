#!/usr/bin/env bash
# The whole wake word recipe, in the order it was run (Hey Ember 2026-12-08,
# Penelope 2026-12-09). Each heavy step runs in a memory-limited systemd
# scope; nothing uses the GPU.
#
#   bash run_all.sh            # everything, 2.5 to 3 hours on a 24-thread CPU
#   WAKE_ID=hey_ember bash run_all.sh   # another word: phrases-<WAKE_ID>.json
#   bash run_all.sh train      # one stage: setup | download | audio | generate |
#                              # features | train | evaluate | check | export |
#                              # sanity
#
# Before the export stage, read the tables that "evaluate" prints and set
# CUTOFF and WINDOW (defaults are the values chosen for the first model).
#
# Steps that do not depend on the phrase (the reference "hey jarvis" sets, the
# ambient, LibriSpeech and clean-speech features) are skipped when their
# output already exists, so a new word only regenerates its own clips,
# features and models. Move the old word's samples/, features/{positive,
# hardneg}_* and models/ out first (they are reused by name).
set -euo pipefail
export WORK="${WORK:-$HOME/hearth-wake-training}"
export WAKE_ID="${WAKE_ID:-penelope}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGE="${1:-all}"
CUTOFF="${CUTOFF:-0.97}"
WINDOW="${WINDOW:-5}"
ARENA="${ARENA:-30400}"
MODEL="$WORK/models/${WAKE_ID}_stage2/tflite_stream_state_internal_quant/stream_state_internal_quant.tflite"

scoped() { # scoped <MemoryMax> <MemoryHigh> <command...>
  local max="$1" high="$2"; shift 2
  systemd-run --user --scope -q -p MemoryMax="$max" -p MemoryHigh="$high" "$@"
}
want() { [ "$STAGE" = all ] || [ "$STAGE" = "$1" ]; }

AVAILABLE_GB=$(free -g | awk '/^Mem:/ {print $7}')
if [ "$AVAILABLE_GB" -lt 12 ]; then
  echo "Only ${AVAILABLE_GB} GB of RAM available (need 12). Not starting." >&2
  exit 1
fi
mkdir -p "$WORK/logs"
cd "$WORK"

if want setup; then
  scoped 6G 5G bash "$HERE/00_setup_env.sh"
fi
if want download; then
  scoped 4G 3G bash "$HERE/01_download_data.sh"
fi
if want audio; then
  scoped 6G 5G env CUDA_VISIBLE_DEVICES="-1" OMP_NUM_THREADS=1 \
    venv-mww/bin/python "$HERE/02_prepare_augmentation_audio.py" --workers 6
fi
if want generate; then
  scoped 10G 8G bash "$HERE/run_generation.sh"
  if [ ! -s samples/heldout_reference/manifest.tsv ]; then
    scoped 4G 3G env CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=4 \
      venv-piper/bin/python "$HERE/03_generate_samples.py" reference 2>&1 | grep -v DEBUG
  fi
  # A second engine for an independent held-out set. It limits its own threads.
  scoped 4G 3G env KOKORO_THREADS=4 venv-kokoro/bin/python "$HERE/03b_generate_kokoro.py"
  if [ ! -s samples/heldout_kokoro_reference/manifest.tsv ]; then
    scoped 4G 3G env KOKORO_THREADS=4 venv-kokoro/bin/python "$HERE/03b_generate_kokoro.py" --reference
  fi
fi
if want features; then
  scoped 10G 8G bash "$HERE/run_features.sh"
  # The rest does not depend on the phrase: made once, kept for every word.
  if [ ! -d features/ambient_small/validation_ambient ]; then
    scoped 4G 3G env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 \
      venv-mww/bin/python "$HERE/05_make_validation_subset.py"
  fi
  if [ ! -d features/librispeech_test_clean/testing_ambient ]; then
    scoped 4G 3G env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 \
      venv-mww/bin/python "$HERE/05b_make_librispeech_features.py"
  fi
  # Clean-speech negatives and the mixed validation set (second stage).
  if [ ! -d features/ambient_mixed/validation_ambient ]; then
    scoped 4G 3G bash "$HERE/run_clean_speech.sh"
  fi
fi
if want train; then
  # Both scripts open their own 10 GB scope. Training restarts its step count
  # when re-run, but picks up the last saved weights (--restore_checkpoint 1).
  bash "$HERE/06_train.sh" 2>&1 | tee "$WORK/logs/train_stage1.log"
  bash "$HERE/06b_train_stage2.sh" 2>&1 | tee "$WORK/logs/train_stage2.log"
  # Score every saved checkpoint on validation data the way the device runs
  # it, make the winner best_weights and convert that one.
  scoped 8G 6G env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 OMP_NUM_THREADS=1 TF_NUM_INTRAOP_THREADS=1 \
    venv-mww/bin/python "$HERE/06c_pick_checkpoint.py" --apply 2>&1 | tee "$WORK/logs/pick_checkpoint.log"
  TRAIN=0 bash "$HERE/06b_train_stage2.sh" 2>&1 | tee "$WORK/logs/convert_stage2.log"
fi
if want evaluate; then
  scoped 6G 5G env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 OMP_NUM_THREADS=2 TF_NUM_INTRAOP_THREADS=2 \
    venv-mww/bin/python "$HERE/07_evaluate.py" --model "$MODEL" --window "$WINDOW" --cutoff "$CUTOFF"
  env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 \
    venv-mww/bin/python "$HERE/07b_false_accept_words.py" --model "$MODEL" --window "$WINDOW" --cutoff "$CUTOFF"
fi
if want check; then
  venv-tflm/bin/python "$HERE/08_check_tflm.py" "$MODEL"
  scoped 6G 5G env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 \
    venv-mww/bin/python "$HERE/08b_compare_runtimes.py" --model "$MODEL" --window "$WINDOW" --cutoff "$CUTOFF"
fi
if want export; then
  python3 "$HERE/09_export.py" --cutoff "$CUTOFF" --window "$WINDOW" --arena "$ARENA"
fi
if want sanity; then
  # The exported files themselves, at the manifest's own window and cutoff.
  scoped 6G 5G env CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 OMP_NUM_THREADS=2 TF_NUM_INTRAOP_THREADS=2 \
    venv-mww/bin/python "$HERE/10_sanity_check.py"
fi
echo "RUN_ALL_DONE ($STAGE)"
