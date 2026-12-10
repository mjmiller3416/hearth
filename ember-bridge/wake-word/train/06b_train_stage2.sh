#!/usr/bin/env bash
# Second training stage: continues the first stage's BEST checkpoint with
# clean speech added to the negatives (training_parameters_stage2.yaml).
#
#   bash 06b_train_stage2.sh             # continue, convert, test
#   TRAIN=0 bash 06b_train_stage2.sh     # only convert + test the best weights
#
# microWakeWord restores the newest checkpoint in <train_dir>/restore. After a
# finished run that is the LAST step, not the best one, so this copies the
# checkpoint that was written together with best_weights.weights.h5 (same
# moment, so the closest modification time) into the new folder first.
set -euo pipefail
WORK="${WORK:-$HOME/hearth-wake-training}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WAKE_ID="${WAKE_ID:-penelope}"
STAGE1="$WORK/models/$WAKE_ID"
STAGE2="$WORK/models/${WAKE_ID}_stage2"

if [ "${TRAIN:-1}" = 1 ] && [ ! -d "$STAGE2/restore" ]; then
  BEST=$(python3 - "$STAGE1" <<'PY'
import os, sys
stage1 = sys.argv[1]
best_time = os.path.getmtime(os.path.join(stage1, "best_weights.weights.h5"))
indexes = [f for f in os.listdir(os.path.join(stage1, "restore")) if f.endswith(".index")]
closest = min(indexes, key=lambda f: abs(os.path.getmtime(os.path.join(stage1, "restore", f)) - best_time))
print(closest[: -len(".index")])
PY
)
  mkdir -p "$STAGE2/restore"
  cp "$STAGE1/restore/$BEST".* "$STAGE2/restore/"
  printf 'model_checkpoint_path: "%s"\nall_model_checkpoint_paths: "%s"\n' "$BEST" "$BEST" > "$STAGE2/restore/checkpoint"
  echo "stage 2 starts from stage 1 checkpoint $BEST"
fi

CONFIG="$HERE/training_parameters_stage2.yaml" exec bash "$HERE/06_train.sh"
