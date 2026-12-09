#!/usr/bin/env bash
# Generates every clip set (CPU only). Two Piper processes at a time, 8 threads each.
set -euo pipefail
WORK="${WORK:-$HOME/hearth-wake-training}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$WORK/venv-piper/bin/python"
export CUDA_VISIBLE_DEVICES=""

"$PY" "$HERE/03_generate_samples.py" positive --count 11000 --seed 1 --shards 8 --threads 8 2>&1 | grep -v DEBUG &
"$PY" "$HERE/03_generate_samples.py" positive --count 11000 --seed 2 --shards 8 --threads 8 2>&1 | grep -v DEBUG &
wait
"$PY" "$HERE/03_generate_samples.py" hard_negative --primary-count 250 --extra-count 100 --seed 11 --shards 4 --threads 8 2>&1 | grep -v DEBUG &
"$PY" "$HERE/03_generate_samples.py" hard_negative --primary-count 250 --extra-count 100 --seed 12 --shards 4 --threads 8 2>&1 | grep -v DEBUG &
wait
"$PY" "$HERE/03_generate_samples.py" heldout 2>&1 | grep -v DEBUG
echo ALL_GENERATION_DONE
