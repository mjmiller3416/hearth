#!/usr/bin/env bash
# Augments every shard and writes the feature sets, six processes at a time.
#   KINDS     "positive hard_negative" (default) or just one of them
#   POS_REPS  augmented copies per positive training clip (default 6)
#   NEG_REPS  augmented copies per hard-negative training clip (default 4)
set -euo pipefail
WORK="${WORK:-$HOME/hearth-wake-training}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$WORK/venv-mww/bin/python"
KINDS="${KINDS:-positive hard_negative}"
POS_REPS="${POS_REPS:-6}"
NEG_REPS="${NEG_REPS:-4}"
export CUDA_VISIBLE_DEVICES="-1" TF_CPP_MIN_LOG_LEVEL=2 OMP_NUM_THREADS=1 TF_NUM_INTRAOP_THREADS=1 TF_NUM_INTEROP_THREADS=1
mkdir -p "$WORK/logs/features"
{
  for kind in $KINDS; do
    if [ "$kind" = positive ]; then
      for shard in 0 1 2 3 4 5 6 7; do echo "positive $shard $POS_REPS"; done
    else
      for shard in 0 1 2 3; do echo "hard_negative $shard $NEG_REPS"; done
    fi
  done
} | xargs -P 6 -L 1 bash -c '
  "'"$PY"'" "'"$HERE"'/04_make_features.py" "$0" --shard "$1" --reps "$2" \
    > "'"$WORK"'/logs/features/$0_$1.log" 2>&1 && echo "done $0 $1" || echo "FAILED $0 $1"'
echo "FEATURES_RUN_DONE $KINDS"
