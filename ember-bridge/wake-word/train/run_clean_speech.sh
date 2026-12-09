#!/usr/bin/env bash
# Builds the clean-speech sets from LibriSpeech, streaming each archive so no
# audio lands on disk: features/clean_speech (negatives for training: dev-other,
# test-other and 40 h of train-clean-100, 50 hours in all) and
# features/clean_speech_validation (dev-clean, for the validation set).
# About 1.6 GB of features. test-clean is left out on purpose: it is the test set.
#
#   systemd-run --user --scope -q -p MemoryMax=4G -p MemoryHigh=3G bash run_clean_speech.sh
set -euo pipefail
WORK="${WORK:-$HOME/hearth-wake-training}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="https://www.openslr.org/resources/12"
export CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 OMP_NUM_THREADS=2 TF_NUM_INTRAOP_THREADS=2
cd "$WORK"

make_set() { # make_set <archive> <name> [extra arguments]
  local archive="$1" name="$2"; shift 2
  # wget is cut off on purpose when --max-hours is reached, hence "|| true".
  wget -q --tries=5 -O - "$ROOT/$archive.tar.gz" \
    | venv-mww/bin/python "$HERE/05c_make_clean_speech_negatives.py" --name "$name" "$@" || true
  ls -d features/clean_speech*/**/"${name}_mmap" features/clean_speech*/"${name}_mmap" >/dev/null 2>&1 \
    || { echo "FAILED $name" >&2; exit 1; }
}
make_set dev-clean       dev_clean --validation
make_set dev-other       dev_other
make_set test-other      test_other
make_set train-clean-100 train_clean_100 --max-hours 40
venv-mww/bin/python "$HERE/05d_make_mixed_validation.py"
du -sh features/clean_speech features/clean_speech_validation features/ambient_mixed
echo "CLEAN_SPEECH_ALL_DONE"
